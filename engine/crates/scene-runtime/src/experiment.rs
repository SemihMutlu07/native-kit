//! Compare CSS edits from the same immutable input, with at most two layouts in flight.
use super::{err, ClockMode, DomArena, SceneTab};
use scene_ir::{audit_frame, diff_frames, SceneFrame};
use scene_layout::{build_scene_with_transitions, css::parse_stylesheet, LayoutInput};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::time::{Duration, Instant};

pub(super) fn add_style(dom: &mut DomArena, css: &str) -> Result<(), String> {
    if css.len() > 16384 || parse_stylesheet("trial", css, 0).rules.is_empty() {
        return Err("Expected CSS rules up to 16 KiB".into());
    }
    let root = dom.find_first_tag("body").ok_or("Missing document body")?;
    let style = dom.create_element("style".into(), BTreeMap::new());
    dom.append_child(root, style);
    dom.set_text_content(style, css);
    dom.check().map_err(String::from)
}

fn controls(frame: &SceneFrame) -> BTreeSet<&str> {
    frame
        .nodes
        .iter()
        .filter(|n| n.interactive && n.pointer_events && !n.disabled && n.box_rect.area() > 0.0)
        .map(|n| n.node_key.as_str())
        .collect()
}

impl SceneTab {
    pub(super) fn experiment(&self, args: &Value) -> Result<Value, Value> {
        if self.needs_reload || self.clock_mode != ClockMode::Manual {
            return Err(err(
                "unsupported_operation",
                "Experiments require a healthy manual Scene tab",
            ));
        }
        let variants = args["variants"]
            .as_array()
            .filter(|v| (1..=32).contains(&v.len()))
            .ok_or_else(|| err("invalid_arguments", "Provide 1 to 32 CSS variants"))?;
        let css: Vec<_> = variants
            .iter()
            .map(|v| {
                v.as_str()
                    .filter(|s| !s.trim().is_empty() && s.len() <= 16384)
                    .ok_or_else(|| {
                        err(
                            "invalid_arguments",
                            "Expected CSS text up to 16 KiB per variant",
                        )
                    })
            })
            .collect::<Result<_, _>>()?;
        let checks = args["checks"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let baseline = &self.latest_frame;
        let audit = |f: &SceneFrame| audit_frame(f, Some(baseline), &checks, 45.0, 4.5, 24.0);
        let original = audit(baseline);
        let keys = |a: &scene_ir::AuditReport| {
            a.issues
                .iter()
                .map(|i| (i.check.clone(), i.node_key.clone()))
                .collect::<BTreeSet<_>>()
        };
        let existing = keys(&original);
        let active = controls(baseline);
        let start = Instant::now();
        let (dom, sheets, transitions, x, y) = (
            &self.dom,
            &self.sheets,
            &self.transitions,
            self.scroll_x,
            self.scroll_y,
        );
        let run = |index: usize| -> Result<Value, Value> {
            if start.elapsed() > Duration::from_secs(3) {
                return Err(err("timeout", "Experiment budget exceeded"));
            }
            let mut trial = (**dom).clone();
            add_style(&mut trial, css[index]).map_err(|s| err("invalid_arguments", &s))?;
            let frame = build_scene_with_transitions(
                LayoutInput {
                    dom: &trial,
                    extra_css: sheets,
                    tab_id: &baseline.tab_id,
                    scene_id: "trial",
                    viewport: baseline.viewport,
                    frame_seq: baseline.frame_seq + 1,
                    clock_mode: ClockMode::Manual,
                    clock_ms: baseline.clock_ms,
                    scroll_x: x,
                    scroll_y: y,
                },
                &mut transitions.clone(),
            );
            let report = audit(&frame);
            let lost = active.difference(&controls(&frame)).count();
            let added = keys(&report).difference(&existing).count();
            let diff = diff_frames(baseline, &frame, None);
            Ok(
                json!({"index":index, "issues":report.issues.len(), "newIssues":added,
                "lostControls":lost, "truncated":report.truncated, "changed":diff.changed,
                "moved":diff.moved.len(),"resized":diff.resized.len(),"contentHash":frame.content_hash}),
            )
        };
        let evaluate = |from: usize, to: usize| (from..to).map(&run).collect::<Result<Vec<_>, _>>();
        let mid = css.len() / 2;
        let results = if mid == 0 {
            evaluate(0, css.len())?
        } else {
            std::thread::scope(|scope| -> Result<_, Value> {
                let thread = std::thread::Builder::new()
                    .stack_size(4 * 1024 * 1024)
                    .spawn_scoped(scope, || evaluate(mid, css.len()))
                    .map_err(|e| err("operation_failed", &e.to_string()))?;
                let mut first = evaluate(0, mid)?;
                first.extend(
                    thread
                        .join()
                        .map_err(|_| err("operation_failed", "Layout trial failed"))??,
                );
                Ok(first)
            })?
        };
        let best = results
            .iter()
            .enumerate()
            .filter(|(_, r)| {
                !original.truncated
                    && !r["truncated"].as_bool().unwrap_or(true)
                    && r["lostControls"] == 0
                    && r["newIssues"] == 0
                    && r["issues"].as_u64().unwrap_or(u64::MAX) < original.issues.len() as u64
            })
            .min_by_key(|(_, r)| r["issues"].as_u64())
            .map(|(i, _)| i);
        Ok(
            json!({"tabId":self.tab_id,"sceneId":baseline.scene_id, "baseline":{"issues":original.issues.len(),
            "truncated":original.truncated,"skippedChecks":original.skipped_checks}, "bestIndex":best,"results":results}),
        )
    }
}
