//! Compare CSS edits from the same immutable input, with at most two layouts in flight.
use super::{err, ClockMode, SceneTab};
use scene_ir::{audit_frame, diff_frames, SceneFrame};
use scene_layout::{build_scene_with_overrides, css::parse_stylesheet, LayoutInput};
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::time::{Duration, Instant};

pub(super) fn valid_style(css: &str) -> bool {
    css.len() <= 16384 && !parse_stylesheet("trial", css, 0).rules.is_empty()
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
                v.as_str().filter(|s| valid_style(s)).ok_or_else(|| {
                    err(
                        "invalid_arguments",
                        "Expected CSS rules up to 16 KiB per variant",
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
        let keys = |a: &scene_ir::AuditReport, frame: &SceneFrame| {
            a.issues
                .iter()
                .map(|i| {
                    (
                        i.check.clone(),
                        i.node_key.clone(),
                        i.other_id.map(|n| frame.nodes[n].node_key.clone()),
                    )
                })
                .collect::<BTreeSet<_>>()
        };
        let existing = keys(&original, baseline);
        let active = controls(baseline);
        let start = Instant::now();
        let (dom, sheets, overrides, transitions, x, y, scrolls) = (
            &self.dom,
            &self.sheets,
            &self.overrides,
            &self.transitions,
            self.scroll_x,
            self.scroll_y,
            &self.scrolls,
        );
        let run = |index: usize| -> Result<Value, Value> {
            if start.elapsed() > Duration::from_secs(3) {
                return Err(err("timeout", "Experiment budget exceeded"));
            }
            let mut trial = overrides.clone();
            trial.push(css[index].into());
            let (frame, ignored) = build_scene_with_overrides(
                LayoutInput {
                    dom,
                    extra_css: sheets,
                    tab_id: &baseline.tab_id,
                    scene_id: "trial",
                    viewport: baseline.viewport,
                    frame_seq: baseline.frame_seq + 1,
                    clock_mode: ClockMode::Manual,
                    clock_ms: baseline.clock_ms,
                    scroll_x: x,
                    scroll_y: y,
                    scrolls,
                },
                &mut transitions.clone(),
                &trial,
            );
            let report = audit(&frame);
            let lost = active.difference(&controls(&frame)).count();
            let added = keys(&report, &frame).difference(&existing).count();
            let diff = diff_frames(baseline, &frame, None);
            Ok(
                json!({"index":index, "issues":report.issues.len(), "newIssues":added,
                "lostControls":lost, "ignoredProperties":ignored, "truncated":report.truncated, "changed":diff.changed,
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
                    && original.skipped_checks.is_empty()
                    && r["ignoredProperties"].as_array().is_some_and(Vec::is_empty)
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
