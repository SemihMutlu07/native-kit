//! Inspect exact animation samples on a private recording, never the inspected tab.
use super::{err, matches_selector, parse_selector_list, EngineState, Rect};
use serde_json::{json, Value};
use std::time::{Duration, Instant};

impl EngineState {
    pub(super) fn motion(&self, id: &str, args: &Value) -> Result<Value, Value> {
        let selector = args["selector"].as_str().unwrap_or_default();
        let selectors = parse_selector_list(selector);
        let count = args.get("frameCount").map_or(Some(60), Value::as_u64);
        let fps = args.get("fps").map_or(Some(60), Value::as_u64);
        let threshold = args.get("jumpPx").map_or(Some(48.0), Value::as_f64);
        let (Some(count @ 1..=600), Some(fps @ 1..=120), Some(jump)) = (count, fps, threshold)
        else {
            return Err(err(
                "invalid_arguments",
                "Choose 1 to 600 samples and 1 to 120 fps",
            ));
        };
        if selectors.0.is_empty() || !(0.0..=4096.0).contains(&jump) {
            return Err(err(
                "invalid_arguments",
                "Expected a selector and jumpPx in 0..4096",
            ));
        }
        let start = Instant::now();
        let mut recording = self
            .recording(id, fps as u32)
            .map_err(|e| err("replay_failed", &e))?;
        let (mut samples, mut events) = (Vec::new(), Vec::new());
        let mut previous: Option<Rect> = None;
        let mut direction = [0i8; 4];
        let mut found = false;
        let mut truncated = false;
        let mut prior_problems = std::collections::BTreeSet::new();
        for index in 0..count {
            if start.elapsed() > Duration::from_secs(3) {
                return Err(err("timeout", "Motion budget exceeded"));
            }
            recording.next_frame().map_err(|e| err("javascript", &e))?;
            let tab = &recording.tab;
            let frame = &tab.latest_frame;
            let mut targets = frame.nodes.iter().filter(|n| {
                tab.by_key.get(&n.node_key).is_some_and(|&node| {
                    selectors
                        .0
                        .iter()
                        .any(|s| matches_selector(&tab.dom, node, s))
                })
            });
            let target = targets.next();
            if targets.next().is_some() {
                return Err(err(
                    "invalid_arguments",
                    "Use a selector matching a single element",
                ));
            }
            let mut event = |kind: &str, detail: Value| {
                if events.len() < 512 {
                    events.push(
                        json!({"kind":kind,"frame":index,"clockMs":tab.clock_ms,"detail":detail}),
                    );
                } else {
                    truncated = true;
                }
            };
            let rect = target.map(|n| n.box_rect);
            samples.push(json!({"clockMs":tab.clock_ms,"box":rect}));
            if let (Some(a), Some(b)) = (previous, rect) {
                for ((axis, amount), sign) in [
                    ("x", b.x - a.x),
                    ("y", b.y - a.y),
                    ("width", b.w - a.w),
                    ("height", b.h - a.h),
                ]
                .into_iter()
                .zip(&mut direction)
                {
                    if amount.abs() as f64 > jump {
                        event("jump", json!({"axis":axis,"pixels":amount}));
                    }
                    if amount.abs() > 0.01 {
                        let next = if amount > 0.0 { 1 } else { -1 };
                        if *sign != 0 && *sign != next {
                            event("reversal", json!({"axis":axis}));
                        }
                        *sign = next;
                    }
                }
            } else if index > 0 && previous.is_some() != rect.is_some() {
                event(
                    if rect.is_some() {
                        "appeared"
                    } else {
                        "removed"
                    },
                    Value::Null,
                );
                direction = [0; 4];
            }
            previous = rect;
            let mut problems = std::collections::BTreeSet::new();
            if let Some(node) = target {
                found = true;
                let audit = scene_ir::audit_motion(frame, node.id);
                for issue in audit.issues {
                    let other = issue.other_id.map(|k| frame.nodes[k].node_key.clone());
                    let problem = (issue.check, other);
                    if !prior_problems.contains(&problem) {
                        event(&problem.0, json!({"other":problem.1}));
                    }
                    problems.insert(problem);
                }
                truncated |= audit.truncated;
            }
            prior_problems = problems;
        }
        if !found {
            return Err(err(
                "operation_failed",
                "No visible match in the sampled frames",
            ));
        }
        Ok(
            json!({"tabId":id,"selector":selector,"fps":fps,"samples":samples,"events":events,"truncated":truncated}),
        )
    }
}
