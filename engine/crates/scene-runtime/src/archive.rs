//! Export only geometric deltas and a closed vocabulary. Replaying the HTML
//! never loads the source site, its scripts, assets, text or control values.
use super::{err, ClockMode, SceneTab};
use serde_json::{json, Value};
use std::{collections::BTreeMap, fs::OpenOptions, io::Write, path::Path};

const VIEWER: &str = include_str!("recording.html");
const MAX_BYTES: usize = 8 * 1024 * 1024;

impl SceneTab {
    pub(super) fn export(&self, args: &Value) -> Result<Value, Value> {
        let path = Path::new(args["output"].as_str().unwrap_or_default());
        if !path.is_absolute() || path.extension().is_none_or(|e| e != "html") {
            return Err(err(
                "invalid_arguments",
                "Use a new absolute .html filename",
            ));
        }
        if self.timeline.cursor >= 2048 {
            return Err(err(
                "invalid_arguments",
                "Export up to 2048 steps. Seek to an earlier step first",
            ));
        }
        let mut bytes = vec![b'['];
        let mut last = BTreeMap::<String, (usize, Value)>::new();
        let mut next_id = 0usize;
        self.visit_frames(|tab, entry| {
            if tab.clock_mode != ClockMode::Manual {
                return Err(err(
                    "unsupported_operation",
                    "Export requires a manual timeline",
                ));
            }
            let frame = &tab.latest_frame;
            let mut current = BTreeMap::new();
            let mut set = vec![];
            let mut target = entry["target"]
                .as_str()
                .and_then(|key| last.get(key))
                .map(|r| r.0);
            let mut offscreen = 0;
            for n in frame.nodes.iter() {
                if n.interactive
                    && n.box_rect.area() > 0.0
                    && (n.box_rect.x < -0.5 || n.box_rect.x + n.box_rect.w > frame.viewport.width + 0.5)
                {
                    offscreen += 1;
                }
                let Some(r) = n.box_rect.intersection(&n.clip) else {
                    continue;
                };
                if current.len() >= 2048 {
                    return Err(err("operation_failed", "Export exceeds 2048 visible nodes"));
                }
                let role = match n.role.as_str() {
                    _ if super::observe::has_children(frame, n.id) => "",
                    "button" | "link" | "textbox" | "checkbox" | "radio" | "slider"
                    | "combobox" | "heading" | "navigation" | "img" => n.role.as_str(),
                    _ if n.text.is_some() => "text",
                    _ => "",
                };
                let old = last.remove(&n.node_key);
                let id = old.as_ref().map(|r| r.0).unwrap_or_else(|| {
                    next_id += 1;
                    next_id
                });
                if entry["target"] == n.node_key {
                    target = Some(id);
                }
                let row = json!([id, r.x, r.y, r.w, r.h, role, n.interactive]);
                if old.is_none_or(|r| r.1 != row) {
                    set.push(row.clone());
                }
                current.insert(n.node_key.clone(), (id, row));
            }
            let gone: Vec<_> = last.values().map(|r| r.0).collect();
            let point = json!({"kind":entry["kind"],"target":target,"time":tab.clock_ms,
                "size":[tab.viewport.width,tab.viewport.height],"set":set,"gone":gone,"offscreen":offscreen});
            if bytes.len() > 1 {
                bytes.push(b',');
            }
            serde_json::to_writer(&mut bytes, &point)
                .map_err(|e| err("operation_failed", &e.to_string()))?;
            if bytes.len() > MAX_BYTES {
                return Err(err("operation_failed", "Recording exceeds 8 MiB"));
            }
            last = current;
            Ok(())
        })?;
        bytes.push(b']');
        let data =
            String::from_utf8(bytes).map_err(|_| err("operation_failed", "Invalid recording"))?;
        let html = VIEWER.replace("__DORMER_RECORDING__", &data.replace('<', "\\u003c"));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        options
            .open(path)
            .and_then(|mut file| file.write_all(html.as_bytes()))
            .map_err(|e| err("operation_failed", &e.to_string()))?;
        Ok(
            json!({"output":path,"steps":self.timeline.cursor+1,"bytes":html.len(),"geometryOnly":true}),
        )
    }
}
