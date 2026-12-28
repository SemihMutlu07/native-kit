//! Small observations for incremental clients. Node keys survive arena reindexing.
use super::{err, EngineState, SceneFrame, SceneNode};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

// The renderer emits a node immediately before its first visible child.
pub(super) fn has_children(frame: &SceneFrame, id: usize) -> bool {
    frame
        .nodes
        .get(id + 1)
        .is_some_and(|child| child.parent == id as isize)
}

fn ancestors(frame: &SceneFrame, id: usize) -> impl Iterator<Item = usize> + '_ {
    let parent = move |id: &usize| usize::try_from(frame.nodes[*id].parent).ok();
    std::iter::successors(parent(&id), parent)
}

/// The widest part of the page that holds this node and no more nodes that read like it than
/// its parent does. Rows of a list read alike, and this is the row: what tells the button of
/// one from the button of the next. A node that reads like no other has none.
fn surroundings(frame: &SceneFrame, id: usize) -> Option<usize> {
    let target = &frame.nodes[id];
    let mut alike = HashMap::new();
    for (other, node) in frame.nodes.iter().enumerate() {
        if node.tag == target.tag && node.role == target.role && node.name == target.name {
            for at in ancestors(frame, other) {
                *alike.entry(at).or_insert(0) += 1;
            }
        }
    }
    let mut path = ancestors(frame, id).peekable();
    let near = alike[path.peek()?];
    let mut holder = None;
    for at in path {
        if alike[&at] != near {
            return holder;
        }
        holder = Some(at);
    }
    None
}

pub(super) fn row(frame: &SceneFrame, n: &SceneNode) -> Value {
    let r = n.box_rect;
    // Text gathered from descendants is already in their own rows.
    let gathered = has_children(frame, n.id) && n.text.is_none() && !n.labelled;
    let name = if gathered && !n.interactive {
        ""
    } else {
        &n.name
    };
    let mut row = json!({"nodeKey":n.node_key,"tag":n.tag,"role":n.role,"name":name,
        "box":[r.x,r.y,r.w,r.h],"interactive":n.interactive,"disabled":n.disabled});
    if !n.state.is_empty() {
        row["state"] = n.state.clone().into();
    }
    row
}

pub(super) fn rows(frame: &SceneFrame) -> Vec<Value> {
    frame.nodes.iter().map(|n| row(frame, n)).collect()
}

pub(super) fn delta(previous: &[Value], current: &[Value], limit: usize) -> Value {
    let mut older: HashMap<_, _> = previous
        .iter()
        .map(|v| (v["nodeKey"].as_str().unwrap(), v))
        .collect();
    let (mut added, mut changed, mut removed) = (vec![], vec![], vec![]);
    let mut total = 0;
    for now in current {
        let key = now["nodeKey"].as_str().unwrap();
        match older.remove(key) {
            None => {
                total += 1;
                if total <= limit {
                    added.push(now);
                }
            }
            Some(old) if old != now => {
                total += 1;
                if total <= limit {
                    let mut patch = json!({"nodeKey":key});
                    for (field, value) in now.as_object().unwrap() {
                        if value != &old[field] {
                            patch[field] = value.clone();
                        }
                    }
                    // An absent field reads as unchanged, so say when no state is left.
                    if now.get("state").is_none() && old.get("state").is_some() {
                        patch["state"] = json!({});
                    }
                    changed.push(patch);
                }
            }
            _ => {}
        }
    }
    for node in previous {
        let key = node["nodeKey"].as_str().unwrap();
        if older.contains_key(key) {
            total += 1;
            if total <= limit {
                removed.push(key);
            }
        }
    }
    json!({"added":added,"changed":changed,"removed":removed,"truncated":total>limit})
}

impl EngineState {
    /// A page can put another item in a node it keeps. Before acting on a reference, check that
    /// the node still reads as it did in the observation the caller chose it from. The box may
    /// move. The whole name counts, even where a compact row leaves it to the children.
    pub(super) fn check_target(
        &self,
        now: &SceneFrame,
        seen: &str,
        key: &str,
    ) -> Result<(), Value> {
        let stale = |message| Err(err("stale_target", message));
        // A load or a close drops its tab's frames, so this one is from the same document.
        let Some(old) = self.frame(seen).filter(|f| f.tab_id == now.tab_id) else {
            return stale("Observation has expired or belongs to another document");
        };
        let place = |frame: &SceneFrame| frame.nodes.iter().position(|n| n.node_key == key);
        let Some(seen_at) = place(old) else {
            return stale("Target was not in that observation");
        };
        let Some(now_at) = place(now) else {
            return stale("Missing or stale target");
        };
        let (before, after) = (&old.nodes[seen_at], &now.nodes[now_at]);
        let same = before.tag == after.tag
            && before.role == after.role
            && before.name == after.name
            && before.interactive == after.interactive
            && before.disabled == after.disabled
            && before.state == after.state;
        if !same {
            return stale("Target has changed since that observation");
        }
        // A list that hands a row to another item leaves its button reading as before.
        let kept = surroundings(old, seen_at).is_none_or(|holder| {
            let holder = &old.nodes[holder];
            ancestors(now, now_at).any(|at| {
                now.nodes[at].node_key == holder.node_key && now.nodes[at].name == holder.name
            })
        });
        if kept {
            Ok(())
        } else {
            stale("Target's surroundings have changed since that observation")
        }
    }

    pub(super) fn observation(
        &self,
        frame: &SceneFrame,
        args: &Value,
        scope: Option<&HashSet<usize>>,
        limit: usize,
    ) -> Value {
        let mut result = if let Some(id) = args.get("sinceSceneId").and_then(Value::as_str) {
            let Some(old) = self.frame(id).filter(|f| f.tab_id == frame.tab_id) else {
                return err(
                    "unknown_scene",
                    "Previous frame is missing or belongs to another tab",
                );
            };
            let mut patch = delta(&rows(old), &rows(frame), limit);
            patch["fromSceneId"] = json!(id);
            patch["contentChanged"] = json!(old.content_hash != frame.content_hash);
            patch
        } else {
            let held = |n: &&SceneNode| scope.is_none_or(|scope| scope.contains(&n.id));
            let shown = frame.nodes.iter().filter(held);
            let mut nodes: Vec<_> = shown.map(|n| row(frame, n)).collect();
            let truncated = nodes.len() > limit;
            nodes.truncate(limit);
            json!({"nodes":nodes,"truncated":truncated})
        };
        result["tabId"] = json!(frame.tab_id);
        result["sceneId"] = json!(frame.scene_id);
        result["capability"] = json!(frame.capability);
        result["viewport"] = json!(frame.viewport);
        result
    }
}
