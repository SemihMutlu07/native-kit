//! A step is a committed operation. Several steps can share one visible frame.
use super::{err, ClockMode, EngineState, ReplayEntry, SceneTab, MAX_REPLAY_BYTES};
use serde_json::{json, Value};
use std::sync::Arc;
use std::time::{Duration, Instant};

const MAX_STEPS: usize = 16_384;

struct Point {
    operation: Option<ReplayEntry>,
    frame_seq: u64,
    clock_ms: f64,
    mode: ClockMode,
    hash: Arc<str>,
    url: Arc<str>,
    bytes: usize,
}

impl Point {
    fn matches(&self, tab: &SceneTab) -> bool {
        self.hash.as_ref() == tab.latest_frame.content_hash
            && self.url.as_ref() == tab.visible_url
            && self.frame_seq == tab.frame_seq
            && self.clock_ms == tab.clock_ms
            && self.mode == tab.clock_mode
    }

    fn summary(&self, step: usize) -> Value {
        // Expressions, form values, page text and URLs are private to the VM.
        let kind = match &self.operation {
            None => "load",
            Some(ReplayEntry::Tick(..)) => "clock",
            Some(ReplayEntry::Scroll(..) | ReplayEntry::ScrollNode(..)) => "scroll",
            Some(ReplayEntry::Resize(..)) => "resize",
            Some(ReplayEntry::Eval(_)) => "evaluate",
            Some(ReplayEntry::Style(_)) => "css",
            Some(ReplayEntry::Event(_, event, _)) => match *event {
                "input" => "type",
                "mousemove" => "hover",
                "dblclick" => "double_click",
                "contextmenu" => "right_click",
                "keydown" => "press_key",
                _ => event,
            },
        };
        let mut out =
            json!({"step":step, "kind":kind, "clockMs":self.clock_ms, "frameSeq":self.frame_seq});
        match &self.operation {
            Some(ReplayEntry::Event(key, ..)) => {
                out["target"] = json!(key.chars().take(160).collect::<String>())
            }
            Some(ReplayEntry::Resize(vp)) => out["viewport"] = json!(vp),
            Some(ReplayEntry::Scroll(x, y)) => out["scroll"] = json!({"x":x,"y":y}),
            Some(ReplayEntry::ScrollNode(key, x, y)) => {
                out["target"] = json!(key.chars().take(160).collect::<String>());
                out["scroll"] = json!({"x":x,"y":y});
            }
            _ => {}
        }
        out
    }
}

#[derive(Default)]
pub(super) struct Timeline {
    /// One per loaded document and tab. A seek keeps it. A load or a fork makes a new one.
    pub(super) id: String,
    points: Vec<Arc<Point>>,
    pub(super) cursor: usize,
    pub(super) stopped: Option<&'static str>,
}

impl Timeline {
    pub(super) fn current(&self) -> Option<usize> {
        self.stopped.is_none().then_some(self.cursor)
    }

    pub(super) fn last(&self) -> usize {
        self.points.len().saturating_sub(1)
    }

    pub(super) fn at_tip(&self) -> bool {
        self.cursor == self.last()
    }

    fn range(&self, args: &Value) -> Result<usize, Value> {
        if args.get("timelineId").is_some_and(|id| id != &self.id) {
            return Err(err("stale_timeline", "The document has changed"));
        }
        args["step"]
            .as_u64()
            .filter(|s| *s <= self.last() as u64)
            .map(|s| s as usize)
            .ok_or_else(|| err("invalid_arguments", "Step outside the current timeline"))
    }
}

impl SceneTab {
    pub(super) fn save_step(&mut self, operation: Option<ReplayEntry>) {
        let timeline = &mut self.timeline;
        if timeline.stopped.is_some() {
            return;
        }
        if self.js.as_ref().is_some_and(|js| js.uses_os_random()) {
            timeline.stopped = Some("System randomness cannot be replayed");
            return;
        }
        let previous = timeline.points.last();
        let mut bytes = previous.map_or(0, |p| p.bytes);
        bytes += match &operation {
            Some(ReplayEntry::Eval(code)) => code.len(),
            Some(ReplayEntry::Style(css)) => css.len(),
            Some(ReplayEntry::Event(key, _, detail)) => key.len() + detail.to_string().len(),
            Some(ReplayEntry::ScrollNode(key, ..)) => key.len(),
            _ => 0,
        };
        let url = match previous.filter(|p| p.url.as_ref() == self.visible_url) {
            Some(p) => p.url.clone(),
            None => {
                bytes += self.visible_url.len();
                Arc::from(self.visible_url.as_str())
            }
        };
        if bytes > MAX_REPLAY_BYTES || timeline.points.len() > MAX_STEPS {
            timeline.stopped = Some("Replay budget exhausted");
            return;
        }
        let hash = previous
            .filter(|p| p.hash.as_ref() == self.latest_frame.content_hash)
            .map(|p| p.hash.clone())
            .unwrap_or_else(|| Arc::from(self.latest_frame.content_hash.as_str()));
        timeline.cursor = timeline.points.len();
        timeline.points.push(Arc::new(Point {
            operation,
            frame_seq: self.frame_seq,
            clock_ms: self.clock_ms,
            mode: self.clock_mode,
            hash,
            url,
            bytes,
        }));
    }

    pub(super) fn steps(&self, args: &Value) -> Result<Value, Value> {
        let t = &self.timeline;
        let offset = args.get("offset").map_or(Some(0), Value::as_u64);
        let limit = args.get("limit").map_or(Some(50), Value::as_u64);
        let (Some(offset), Some(limit @ 1..=200)) = (offset, limit) else {
            return Err(err(
                "invalid_arguments",
                "Expected a nonnegative offset and a limit of 1 to 200",
            ));
        };
        let entries: Vec<_> = t
            .points
            .iter()
            .enumerate()
            .skip(offset as usize)
            .take(limit as usize)
            .map(|(n, p)| p.summary(n))
            .collect();
        Ok(
            json!({"tabId": self.tab_id, "timelineId":t.id, "step":t.current(),
            "lastStep":t.last(),"entries":entries,"hasMore":offset.saturating_add(limit)<t.points.len() as u64,
            "canSeek":t.stopped.is_none() && self.clock_mode == ClockMode::Manual,
            "unavailableReason":t.stopped,"reloadRequired":self.needs_reload}),
        )
    }

    pub(super) fn requested_step(&self, args: &Value) -> Result<usize, Value> {
        let step = self.timeline.range(args)?;
        if self.clock_mode != ClockMode::Manual
            || self
                .timeline
                .points
                .get(step)
                .is_some_and(|p| p.mode != ClockMode::Manual)
        {
            return Err(err(
                "unsupported_operation",
                "Time travel requires a manual Scene clock",
            ));
        }
        Ok(step)
    }

    pub(super) fn replay(&self, id: &str, sid: &str, at: Option<usize>) -> Result<Self, Value> {
        self.replay_with(id, sid, at, |_, _| Ok(()))
    }

    pub(super) fn visit_frames(
        &self,
        mut visit: impl FnMut(&Self, Value) -> Result<(), Value>,
    ) -> Result<(), Value> {
        self.replay_with(&self.tab_id, "export", None, |i, tab| {
            visit(tab, self.timeline.points[i].summary(i))
        })?;
        Ok(())
    }

    fn replay_with(
        &self,
        id: &str,
        sid: &str,
        at: Option<usize>,
        mut visit: impl FnMut(usize, &Self) -> Result<(), Value>,
    ) -> Result<Self, Value> {
        let t = &self.timeline;
        if let Some(reason) = t.stopped {
            return Err(err("replay_failed", reason));
        }
        if at.is_none() && self.needs_reload {
            return Err(err(
                "replay_failed",
                "Seek to a committed step or reload after a failed operation",
            ));
        }
        let step = at.unwrap_or(t.cursor);
        let deadline = Instant::now() + Duration::from_secs(3);
        let mut snapshot = self.assets.borrow().clone();
        snapshot.replaying = true;
        let failed = |message: String| {
            if Instant::now() >= deadline {
                err("timeout", "Replay budget exceeded")
            } else {
                err("replay_failed", &message)
            }
        };
        let mut fork = Self::new(
            id,
            &self.url,
            self.local_root.clone(),
            self.start.clone(),
            snapshot,
            sid,
        )
        .map_err(failed)?;
        for (i, point) in t.points[..=step].iter().enumerate() {
            if let Some(op) = &point.operation {
                let before = fork.latest_frame.clone();
                fork.apply(op, sid, Some(deadline)).map_err(failed)?;
                if before.frame_seq != fork.frame_seq {
                    fork.prev_frame = Some(before);
                }
            }
            if Instant::now() >= deadline {
                return Err(err("timeout", "Replay budget exceeded"));
            }
            if !point.matches(&fork) || fork.js.as_ref().is_some_and(|js| js.uses_os_random()) {
                return Err(err(
                    "replay_failed",
                    &format!("Replay diverged at step {i}"),
                ));
            }
            visit(i, &fork)?;
        }
        fork.assets.borrow_mut().replaying = false;
        fork.history = self.history.clone();
        fork.history_idx = self.history_idx;
        if self.local_root.is_some() && step != t.cursor {
            if let Some(nav) = self
                .network
                .iter()
                .rev()
                .find(|e| e["type"] == "navigation")
            {
                if fork.network.len() < 200 {
                    fork.network.insert(0, nav.clone());
                }
            }
        }
        if step == t.cursor && !self.needs_reload {
            fork.network = self.network.clone();
            fork.console = self.console.clone();
            if !Arc::ptr_eq(&fork.dom, &self.dom) {
                fork.dom = Arc::clone(&self.dom);
                fork.seed_js().map_err(failed)?;
            }
        }
        fork.timeline.points = t.points[..=step].to_vec();
        fork.timeline.cursor = step;
        fork.forked_from = Some(self.tab_id.clone());
        fork.last_live_tick = std::time::Instant::now();
        Ok(fork)
    }
}

impl EngineState {
    pub(super) fn seek(&mut self, id: &str, args: &Value) -> Value {
        let sid = self.next_scene_id();
        let Some(tab) = self.tabs.get_mut(id) else {
            return err("unknown_tab", "Unknown tab");
        };
        let step = match tab.requested_step(args) {
            Ok(s) => s,
            Err(e) => return e,
        };
        // Commit only a fully verified VM. Keep the complete future available.
        let mut restored = match tab.replay(id, &sid, Some(step)) {
            Ok(t) => t,
            Err(e) => return e,
        };
        restored.timeline = std::mem::take(&mut tab.timeline);
        restored.timeline.cursor = step;
        restored.forked_from = tab.forked_from.take();
        restored.events = std::mem::take(&mut tab.events);
        *tab = restored;
        let mut status = tab.status();
        status["sceneId"] = json!(sid);
        let frame = tab.latest_frame.clone();
        self.remember_scene(frame);
        status
    }
}
