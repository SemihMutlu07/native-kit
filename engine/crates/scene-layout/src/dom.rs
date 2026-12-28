use html5ever::tendril::{StrTendril, TendrilSink};
use html5ever::tree_builder::{ElementFlags, NodeOrText, QuirksMode, TreeSink};
use html5ever::{
    parse_document, parse_fragment, Attribute, LocalName, Namespace, ParseOpts, QualName,
};
use std::borrow::Cow;
use std::cell::{Ref, RefCell};
use std::collections::{BTreeMap, HashSet};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, OnceLock};

pub type NodeId = usize;
const MAX_DOM_NODES: usize = 8192;
const MAX_DOM_DEPTH: usize = 48;
/// Readable keys remembered per document. Past this a key is its serial alone.
const MAX_ISSUED_KEYS: usize = 16_384;

#[derive(Debug, Clone)]
pub enum NodeKind {
    Document,
    Element {
        tag: String,
        attrs: BTreeMap<String, String>,
        template_contents: Option<NodeId>,
    },
    Text(String),
    Comment(String),
}

#[derive(Debug, Clone)]
pub struct DomNode {
    pub id: NodeId,
    pub parent: Option<NodeId>,
    pub children: Vec<NodeId>,
    pub kind: NodeKind,
    /// Unlike the ID, never given to another node in this document.
    serial: u64,
    /// Set once by `issue_keys`. Empty until then, and again when the node is freed.
    key: String,
}

#[derive(Debug, Clone)]
pub struct DomArena {
    pub images: BTreeMap<String, Arc<scene_ir::ImageData>>,
    pub fonts: BTreeMap<String, Arc<scene_ir::FontData>>,
    pub nodes: Vec<DomNode>,
    pub doc_id: NodeId,
    pub quirks_mode: bool,
    vacant: Vec<NodeId>,
    keys: OnceLock<DocumentKeys>,
    serial: u64,
    /// Hashes of the keys issued so far. A false match only costs a key its short form.
    issued: HashSet<u64>,
}

#[derive(Debug, Clone, Default)]
struct DocumentKeys {
    /// Elements that have no key yet, with the readable form each would like.
    unissued: Vec<(NodeId, String)>,
    type_positions: Vec<u32>,
    ids: BTreeMap<String, NodeId>,
    labels: BTreeMap<String, Vec<NodeId>>,
    /// Checked radio buttons by group, in document order.
    radios: BTreeMap<(String, Option<NodeId>), Vec<NodeId>>,
}

impl Default for DomArena {
    fn default() -> Self {
        Self::new()
    }
}

impl DomArena {
    pub fn new() -> Self {
        Self {
            nodes: vec![DomNode {
                id: 0,
                parent: None,
                children: Vec::new(),
                kind: NodeKind::Document,
                serial: 0,
                key: String::new(),
            }],
            doc_id: 0,
            quirks_mode: false,
            images: BTreeMap::new(),
            fonts: BTreeMap::new(),
            vacant: Vec::new(),
            keys: OnceLock::new(),
            serial: 0,
            issued: HashSet::new(),
        }
    }

    pub fn parse_html(html: &str) -> Self {
        Self::try_parse_html(html).unwrap_or_default()
    }

    pub fn try_parse_html(html: &str) -> Result<Self, &'static str> {
        let sink = ArenaSink {
            arena: RefCell::new(Self::new()),
            names: RefCell::new(BTreeMap::new()),
        };
        let mut dom = Self::parse_bounded(parse_document(sink, ParseOpts::default()), html)?;
        dom.issue_keys();
        Ok(dom)
    }

    fn parse_bounded(
        mut parser: html5ever::Parser<ArenaSink>,
        mut html: &str,
    ) -> Result<Self, &'static str> {
        if html.len() > 8 * 1024 * 1024 {
            return Err("HTML source exceeds scene budget");
        }
        // Stop html5ever before its open-element stack can grow with a deep document.
        let mut checked_nodes = 0;
        while html.len() > 1024 {
            let (part, rest) = html.split_at(html.floor_char_boundary(1024));
            parser.process(part.into());
            let dom = parser.tokenizer.sink.sink.arena.borrow();
            if dom.nodes.len() != checked_nodes {
                dom.check_tree(dom.doc_id, 0)?;
                checked_nodes = dom.nodes.len();
            }
            html = rest;
        }
        let dom = parser.one(html);
        dom.check_tree(dom.doc_id, 0)?;
        Ok(dom)
    }

    // Check before recursive text collection, subtree import, or Taffy layout.
    fn check_tree(&self, root: NodeId, depth: usize) -> Result<usize, &'static str> {
        if self.nodes.len() - self.vacant.len() > MAX_DOM_NODES {
            return Err("DOM node limit exceeded");
        }
        let mut stack = vec![(root, depth)];
        let mut count = 0;
        while let Some((id, depth)) = stack.pop() {
            count += 1;
            if depth > MAX_DOM_DEPTH || count > MAX_DOM_NODES {
                return Err("DOM depth or node limit exceeded");
            }
            stack.extend(self.nodes[id].children.iter().map(|&c| (c, depth + 1)));
            if let NodeKind::Element {
                template_contents: Some(template),
                ..
            } = self.nodes[id].kind
            {
                stack.push((template, depth + 1));
            }
        }
        Ok(count)
    }

    pub fn parse_fragment_html(html: &str, context_tag: &str) -> Result<Self, &'static str> {
        let sink = ArenaSink {
            arena: RefCell::new(Self::new()),
            names: RefCell::new(BTreeMap::new()),
        };
        let qn = QualName::new(
            None,
            Namespace::from("http://www.w3.org/1999/xhtml"),
            LocalName::from(context_tag),
        );
        Self::parse_bounded(
            parse_fragment(sink, ParseOpts::default(), qn, Vec::new(), false),
            html,
        )
    }

    fn allocate(&mut self, kind: NodeKind) -> NodeId {
        self.serial += 1;
        if let Some(id) = self.vacant.pop() {
            self.nodes[id].kind = kind;
            self.nodes[id].serial = self.serial;
            return id;
        }
        let id = self.nodes.len();
        self.nodes.push(DomNode {
            id,
            parent: None,
            children: Vec::new(),
            kind,
            serial: self.serial,
            key: String::new(),
        });
        id
    }

    pub fn create_element(&mut self, tag: &str, attrs: BTreeMap<String, String>) -> NodeId {
        self.allocate(NodeKind::Element {
            tag: tag.to_ascii_lowercase(),
            attrs,
            template_contents: None,
        })
    }

    pub fn create_text(&mut self, text: &str) -> NodeId {
        self.allocate(NodeKind::Text(text.to_string()))
    }

    pub fn append_child(&mut self, parent: NodeId, child: NodeId) {
        if child == self.doc_id
            || parent >= self.nodes.len()
            || child >= self.nodes.len()
            || parent == child
        {
            return;
        }
        if !self.nodes[child].children.is_empty() {
            let mut ancestor = self.nodes[parent].parent;
            while let Some(id) = ancestor {
                if id == child {
                    return;
                }
                ancestor = self.nodes[id].parent;
            }
        }
        self.remove_from_parent(child);
        self.nodes[child].parent = Some(parent);
        self.nodes[parent].children.push(child);
    }

    pub fn remove_from_parent(&mut self, target: NodeId) {
        self.keys.take();
        if let Some(parent) = self.nodes.get_mut(target).and_then(|n| n.parent.take()) {
            if let Some(pnode) = self.nodes.get_mut(parent) {
                pnode.children.retain(|&c| c != target);
            }
        }
    }

    fn clear_children(&mut self, parent: NodeId) {
        let removed = self.detach_children(parent);
        self.free(removed);
    }

    /// Take a node's children off it without freeing them, so they can be put back elsewhere.
    pub fn detach_children(&mut self, parent: NodeId) -> Vec<NodeId> {
        self.keys.take();
        let removed = std::mem::take(&mut self.nodes[parent].children);
        for &id in &removed {
            self.nodes[id].parent = None;
        }
        removed
    }

    /// Free a detached node and everything below it. Its ID can then be given to a new node.
    pub fn discard(&mut self, id: NodeId) {
        let node = &self.nodes[id];
        if node.parent.is_none() && !matches!(node.kind, NodeKind::Document) {
            self.free(vec![id]);
        }
    }

    fn free(&mut self, mut removed: Vec<NodeId>) {
        while let Some(id) = removed.pop() {
            let node = &mut self.nodes[id];
            removed.extend(std::mem::take(&mut node.children));
            if let NodeKind::Element {
                template_contents: Some(n),
                ..
            } = &node.kind
            {
                removed.push(*n);
            }
            node.kind = NodeKind::Document;
            node.parent = None;
            node.key = String::new();
            self.vacant.push(id);
        }
    }

    pub fn replace_children_from_html(
        &mut self,
        parent: NodeId,
        html: &str,
    ) -> Result<(), &'static str> {
        let tag = self.tag_name(parent).ok_or("Invalid fragment parent")?;
        let frag = Self::parse_fragment_html(html, tag)?;
        let root = frag.find_first_tag("html").ok_or("Invalid HTML fragment")?;
        self.replace_children(parent, &frag, root)
    }

    /// Replace a node's children with copies of those under `root` in another arena.
    pub fn replace_children(
        &mut self,
        parent: NodeId,
        frag: &Self,
        root: NodeId,
    ) -> Result<(), &'static str> {
        let mut depth = 0;
        let mut ancestor = parent;
        while let Some(p) = self.nodes[ancestor].parent {
            depth += 1;
            ancestor = p;
        }
        let added = frag.check_tree(root, depth)?;
        let removed = self.check_tree(parent, depth)?;
        if self.nodes.len() - self.vacant.len() - removed + added > MAX_DOM_NODES {
            return Err("DOM node limit exceeded");
        }
        self.clear_children(parent);
        for &child in &frag.nodes[root].children {
            self.import_subtree(frag, child, parent);
        }
        Ok(())
    }

    /// Build from rows in document order: parent row, tag and attributes. Row N is node N + 1.
    pub fn from_rows(rows: Vec<(Option<usize>, String, BTreeMap<String, String>)>) -> Self {
        let mut dom = Self::new();
        for (parent, tag, attrs) in rows {
            let id = dom.create_element(&tag, attrs);
            dom.append_child(parent.map_or(dom.doc_id, |row| row + 1), id);
        }
        dom
    }

    pub fn import_subtree(&mut self, src: &DomArena, src_id: NodeId, dst_parent: NodeId) {
        let n = &src.nodes[src_id];
        let new_id = match &n.kind {
            NodeKind::Element { tag, attrs, .. } => self.create_element(tag, attrs.clone()),
            NodeKind::Text(t) => self.create_text(t),
            NodeKind::Comment(c) => self.allocate(NodeKind::Comment(c.clone())),
            NodeKind::Document => return,
        };
        self.append_child(dst_parent, new_id);
        for &c in &n.children {
            self.import_subtree(src, c, new_id);
        }
    }

    /// The whole document is within the node and depth limits.
    pub fn check(&self) -> Result<(), &'static str> {
        self.check_tree(self.doc_id, 0).map(drop)
    }

    pub fn set_attrs(&mut self, id: NodeId, new: BTreeMap<String, String>) {
        if let NodeKind::Element { attrs, .. } = &mut self.nodes[id].kind {
            if *attrs != new {
                *attrs = new;
                self.keys.take();
            }
        }
    }

    pub fn tag_name(&self, id: NodeId) -> Option<&str> {
        match &self.nodes.get(id)?.kind {
            NodeKind::Element { tag, .. } => Some(tag.as_str()),
            _ => None,
        }
    }

    pub fn attrs(&self, id: NodeId) -> Option<&BTreeMap<String, String>> {
        match &self.nodes.get(id)?.kind {
            NodeKind::Element { attrs, .. } => Some(attrs),
            _ => None,
        }
    }

    pub fn attr(&self, id: NodeId, key: &str) -> Option<&str> {
        self.attrs(id)?
            .get(&key.to_ascii_lowercase())
            .map(|s| s.as_str())
    }

    pub fn set_attr(&mut self, id: NodeId, key: &str, value: &str) {
        if is_indexed(key) {
            self.keys.take();
        }
        if let Some(NodeKind::Element { attrs, .. }) = self.nodes.get_mut(id).map(|n| &mut n.kind) {
            attrs.insert(key.to_ascii_lowercase(), value.to_string());
        }
    }

    pub fn remove_attr(&mut self, id: NodeId, key: &str) {
        if is_indexed(key) {
            self.keys.take();
        }
        if let Some(NodeKind::Element { attrs, .. }) = self.nodes.get_mut(id).map(|n| &mut n.kind) {
            attrs.remove(&key.to_ascii_lowercase());
        }
    }

    pub fn set_style_prop(&mut self, id: NodeId, prop: &str, value: &str) {
        let mut property = prop.trim().to_owned();
        if !property.starts_with("--") {
            property.make_ascii_lowercase();
        }
        let mut style = String::new();
        for decl in crate::css::parse_declarations(self.attr(id, "style").unwrap_or("")) {
            if decl.property == property {
                continue;
            }
            style.push_str(&decl.property);
            style.push(':');
            style.push_str(&decl.value);
            if decl.important {
                style.push_str(" !important");
            }
            style.push(';');
        }
        if !value.trim().is_empty() {
            style.push_str(&property);
            style.push(':');
            style.push_str(value.trim());
        }
        self.set_attr(id, "style", &style);
    }

    pub fn set_text_content(&mut self, id: NodeId, text: &str) {
        match &mut self.nodes[id].kind {
            NodeKind::Text(t) => *t = text.to_string(),
            NodeKind::Element { .. } => {
                self.clear_children(id);
                if !text.is_empty() {
                    let tid = self.create_text(text);
                    self.append_child(id, tid);
                }
            }
            _ => {}
        }
    }

    pub fn text_content(&self, id: NodeId) -> String {
        let mut out = String::new();
        self.collect_text(id, &mut out, false);
        out
    }

    pub fn visible_text(&self, id: NodeId) -> String {
        let mut out = String::new();
        self.collect_text(id, &mut out, true);
        out.split_whitespace().collect::<Vec<_>>().join(" ")
    }

    fn collect_text(&self, id: NodeId, out: &mut String, skip_non_visual: bool) {
        match &self.nodes[id].kind {
            NodeKind::Text(t) => out.push_str(t),
            NodeKind::Element { tag, attrs, .. } => {
                if skip_non_visual
                    && (attrs.contains_key("hidden")
                        || matches!(
                            tag.as_str(),
                            "script" | "style" | "head" | "title" | "meta" | "link" | "template"
                                // What a text area holds is its value, not text of the page.
                                | "textarea"
                        ))
                {
                    return;
                }
                if tag == "br" {
                    out.push('\n');
                    return;
                }
                for &c in &self.nodes[id].children {
                    self.collect_text(c, out, skip_non_visual);
                }
                if skip_non_visual
                    && matches!(
                        tag.as_str(),
                        "div"
                            | "p"
                            | "h1"
                            | "h2"
                            | "h3"
                            | "h4"
                            | "h5"
                            | "h6"
                            | "li"
                            | "article"
                            | "section"
                            | "button"
                    )
                {
                    out.push(' ');
                }
            }
            _ => {
                for &c in &self.nodes[id].children {
                    self.collect_text(c, out, skip_non_visual);
                }
            }
        }
    }

    pub fn find_first_tag(&self, target: &str) -> Option<NodeId> {
        let mut stack = vec![self.doc_id];
        while let Some(id) = stack.pop() {
            if self.tag_name(id) == Some(target) {
                return Some(id);
            }
            for &c in self.nodes[id].children.iter().rev() {
                stack.push(c);
            }
        }
        None
    }

    pub fn collect_tags(&self, target: &str) -> Vec<NodeId> {
        let mut out = Vec::new();
        let mut stack = vec![self.doc_id];
        while let Some(id) = stack.pop() {
            if self.tag_name(id) == Some(target) {
                out.push(id);
            }
            for &c in self.nodes[id].children.iter().rev() {
                stack.push(c);
            }
        }
        out
    }

    pub fn title(&self) -> String {
        self.find_first_tag("title")
            .map(|id| self.text_content(id).trim().to_string())
            .unwrap_or_default()
    }

    pub fn stylesheets(&self) -> Vec<(String, String)> {
        self.collect_tags("style")
            .into_iter()
            .enumerate()
            .map(|(i, id)| (format!("inline-style#{i}"), self.text_content(id)))
            .collect()
    }

    pub fn scripts(&self) -> Vec<(Option<String>, String)> {
        self.collect_tags("script")
            .into_iter()
            .map(|id| {
                (
                    self.attr(id, "src").map(|s| s.to_string()),
                    self.text_content(id),
                )
            })
            .collect()
    }

    fn keys(&self) -> &DocumentKeys {
        self.keys.get_or_init(|| self.index())
    }

    fn index(&self) -> DocumentKeys {
        let mut keys = DocumentKeys {
            type_positions: vec![0; self.nodes.len()],
            ..Default::default()
        };
        let mut checked = Vec::new();
        self.collect_keys(self.doc_id, "", &mut keys, &mut checked);
        // A form can come after the button that names it, so this waits for every ID.
        for id in checked {
            if let Some(group) = self.radio_group(id, &keys.ids) {
                keys.radios.entry(group).or_default().push(id);
            }
        }
        keys
    }

    /// Give each element in the document that has no key one of its own, in document order.
    /// It keeps that key until it is freed, and no later node gets it, so a reference to a
    /// node that left cannot reach its replacement. Run this after every commit: a replay
    /// repeats the commits, and so the keys.
    pub fn issue_keys(&mut self) {
        let mut keys = self.index();
        for (id, base) in std::mem::take(&mut keys.unissued) {
            let serial = self.nodes[id].serial;
            // A page can write an ID that looks like a reissued key. It cannot write the last
            // form: every readable key starts with `#` or a tag name and `[`.
            self.nodes[id].key = if self.claim(&base) {
                base
            } else {
                let reissued = format!("{base}~{serial}");
                if self.claim(&reissued) {
                    reissued
                } else {
                    format!("~{serial}")
                }
            };
        }
        self.keys = OnceLock::from(keys);
    }

    /// Carry on from the document this one replaces in its tab. Without that the same page
    /// loaded again would issue the same keys, and a reference to the old document would
    /// reach an unrelated node in the new one.
    pub fn follow(&mut self, earlier: &DomArena) {
        for node in &mut self.nodes {
            node.serial += earlier.serial;
            node.key.clear();
        }
        self.serial += earlier.serial;
        self.issued = earlier.issued.clone();
        self.issue_keys();
    }

    fn claim(&mut self, key: &str) -> bool {
        let mut hasher = DefaultHasher::new();
        key.hash(&mut hasher);
        self.issued.len() < MAX_ISSUED_KEYS && self.issued.insert(hasher.finish())
    }

    /// The key a node holds now, or nothing if it was never issued one.
    pub fn node_key(&self, id: NodeId) -> String {
        self.nodes
            .get(id)
            .map(|n| n.key.clone())
            .unwrap_or_default()
    }

    pub(crate) fn type_position(&self, id: NodeId) -> u32 {
        let Some(parent) = self.nodes[id].parent else {
            return 1;
        };
        let rank = self.keys().type_positions[id];
        if rank != 0 {
            return rank;
        }
        // A detached subtree is outside the document's key index.
        let tag = self.tag_name(id);
        1 + self.nodes[parent]
            .children
            .iter()
            .take_while(|&&c| c != id)
            .filter(|&&c| self.tag_name(c) == tag)
            .count() as u32
    }

    pub(crate) fn accessible_label(&self, id: NodeId) -> Option<String> {
        if let Some(refs) = self.attr(id, "aria-labelledby") {
            let words = refs
                .split_ascii_whitespace()
                .take(32)
                .filter_map(|key| self.keys().ids.get(key))
                .map(|&i| self.visible_text(i))
                .collect::<Vec<_>>()
                .join(" ");
            if !words.trim().is_empty() {
                return Some(words);
            }
        }
        if let Some(label) = self.attr(id, "aria-label").filter(|s| !s.trim().is_empty()) {
            return Some(label.into());
        }
        if self.tag_name(id) == Some("img") {
            return self.attr(id, "alt").map(str::to_owned);
        }
        if matches!(
            self.tag_name(id),
            Some("input" | "button" | "textarea" | "select")
        ) {
            if let Some(labels) = self
                .attr(id, "id")
                .and_then(|key| self.keys().labels.get(key))
            {
                return Some(
                    labels
                        .iter()
                        .map(|&i| self.visible_text(i))
                        .collect::<Vec<_>>()
                        .join(" "),
                );
            }
            let mut parent = self.nodes[id].parent;
            while let Some(p) = parent {
                if self.tag_name(p) == Some("label") && self.attr(p, "for").is_none() {
                    return Some(self.visible_text(p));
                }
                parent = self.nodes[p].parent;
            }
        }
        None
    }

    fn collect_keys(
        &self,
        parent: NodeId,
        prefix: &str,
        keys: &mut DocumentKeys,
        checked: &mut Vec<NodeId>,
    ) {
        let mut siblings = BTreeMap::new();
        for &id in &self.nodes[parent].children {
            let Some(tag) = self.tag_name(id) else {
                continue;
            };
            let index = siblings.entry(tag).or_insert(0);
            let path = if prefix.len() + tag.len() > 1024 {
                format!("node[{}]", self.nodes[id].serial)
            } else {
                let separator = if prefix.is_empty() { "" } else { ">" };
                format!("{prefix}{separator}{tag}[{index}]")
            };
            *index += 1;
            keys.type_positions[id] = *index;
            // Only the first occurrence owns an HTML id. Keep later elements addressable.
            let base = match self.attr(id, "id") {
                Some(key)
                    if !key.is_empty() && key.len() <= 1024 && !keys.ids.contains_key(key) =>
                {
                    keys.ids.insert(key.into(), id);
                    format!("#{key}")
                }
                _ => path.clone(),
            };
            if self.nodes[id].key.is_empty() {
                keys.unissued.push((id, base));
            }
            if tag == "label" {
                if let Some(target) = self.attr(id, "for") {
                    keys.labels.entry(target.into()).or_default().push(id);
                }
            }
            if self.is_input(id, "radio") && self.attr(id, "checked").is_some() {
                checked.push(id);
            }
            self.collect_keys(id, &path, keys, checked);
        }
    }

    /// The group a radio button is in, if it has a name: that name and the form it belongs to.
    fn radio_group(
        &self,
        id: NodeId,
        ids: &BTreeMap<String, NodeId>,
    ) -> Option<(String, Option<NodeId>)> {
        let name = self.attr(id, "name").filter(|name| !name.is_empty())?;
        let is_form = |n: &NodeId| self.tag_name(*n) == Some("form");
        let form = match self.attr(id, "form") {
            Some(form) => ids.get(form).copied().filter(is_form),
            None => std::iter::successors(Some(id), |&n| self.nodes[n].parent).find(is_form),
        };
        Some((name.to_owned(), form))
    }

    /// The checked radio buttons in the group of this one.
    fn checked_in_group(&self, id: NodeId) -> &[NodeId] {
        let keys = self.keys();
        let group = self.radio_group(id, &keys.ids);
        group
            .and_then(|group| keys.radios.get(&group))
            .map_or(&[], Vec::as_slice)
    }

    /// Another radio button of the group is checked too. A browser would keep only one.
    pub(crate) fn shares_choice(&self, id: NodeId) -> bool {
        self.is_input(id, "radio")
            && self.attr(id, "checked").is_some()
            && self.checked_in_group(id).len() > 1
    }

    /// The nodes that a click here checks, and those it unchecks. Nothing for any other element,
    /// or for a radio button that is the choice already.
    pub fn choice(&self, id: NodeId) -> Option<(Vec<NodeId>, Vec<NodeId>)> {
        let checked = self.attr(id, "checked").is_some();
        if self.is_input(id, "checkbox") {
            let (none, this) = (vec![], vec![id]);
            return Some(if checked { (none, this) } else { (this, none) });
        }
        if !self.is_input(id, "radio") {
            return None;
        }
        let on = if checked { vec![] } else { vec![id] };
        let mut off = self.checked_in_group(id).to_vec();
        off.retain(|&other| other != id);
        (!on.is_empty() || !off.is_empty()).then_some((on, off))
    }

    /// The label that a click here activates: the nearest one, unless the click is on a control
    /// or a link inside it.
    pub fn clicked_label(&self, id: NodeId) -> Option<NodeId> {
        std::iter::successors(Some(id), |&n| self.nodes[n].parent)
            .take_while(|&n| match self.tag_name(n) {
                Some("button" | "select" | "textarea" | "summary") => false,
                Some("a") => self.attr(n, "href").is_none(),
                Some("input") => self.is_input(n, "hidden"),
                _ => true,
            })
            .find(|&n| self.tag_name(n) == Some("label"))
    }

    /// The control a label is for. Another label is never one, so labels cannot form a chain.
    pub fn labelled_control(&self, label: NodeId) -> Option<NodeId> {
        let control = |id: &NodeId| match self.tag_name(*id) {
            Some("button" | "meter" | "output" | "progress" | "select" | "textarea") => true,
            Some("input") => !self.is_input(*id, "hidden"),
            _ => false,
        };
        if let Some(target) = self.attr(label, "for") {
            return self.keys().ids.get(target).copied().filter(control);
        }
        let mut stack = vec![label];
        while let Some(id) = stack.pop() {
            if control(&id) {
                return Some(id);
            }
            stack.extend(self.nodes[id].children.iter().rev());
        }
        None
    }

    /// This element turns itself and everything in it off.
    pub(crate) fn turns_off(&self, id: NodeId) -> bool {
        self.attr(id, "inert").is_some()
            || self.attr(id, "disabled").is_some()
            || self
                .attr(id, "aria-disabled")
                .is_some_and(|v| v.eq_ignore_ascii_case("true"))
    }

    /// As the style of a rendered node says it, for one that may not be rendered.
    pub fn is_disabled(&self, id: NodeId) -> bool {
        std::iter::successors(Some(id), |&n| self.nodes[n].parent).any(|n| self.turns_off(n))
    }

    fn is_input(&self, id: NodeId, kind: &str) -> bool {
        self.tag_name(id) == Some("input")
            && self
                .attr(id, "type")
                .is_some_and(|t| t.eq_ignore_ascii_case(kind))
    }

    pub(crate) fn is_password(&self, id: NodeId) -> bool {
        self.is_input(id, "password")
    }

    pub fn serialize_html(&self, id: NodeId) -> String {
        let mut out = String::new();
        self.write_html(id, &mut out);
        out
    }

    fn write_html(&self, id: NodeId, out: &mut String) {
        match &self.nodes[id].kind {
            NodeKind::Document => {
                for &c in &self.nodes[id].children {
                    self.write_html(c, out);
                }
            }
            NodeKind::Element { tag, attrs, .. } => {
                out.push('<');
                out.push_str(tag);
                for (k, v) in attrs {
                    if k == "value" && self.is_password(id) {
                        continue;
                    }
                    out.push(' ');
                    out.push_str(k);
                    out.push_str("=\"");
                    for ch in v.chars() {
                        match ch {
                            '"' => out.push_str("&quot;"),
                            '&' => out.push_str("&amp;"),
                            '<' => out.push_str("&lt;"),
                            _ => out.push(ch),
                        }
                    }
                    out.push('"');
                }
                out.push('>');
                if matches!(
                    tag.as_str(),
                    "br" | "img" | "input" | "meta" | "link" | "hr"
                ) {
                    return;
                }
                for &c in &self.nodes[id].children {
                    self.write_html(c, out);
                }
                out.push_str("</");
                out.push_str(tag);
                out.push('>');
            }
            NodeKind::Text(t) => {
                let parent = self.nodes[id]
                    .parent
                    .and_then(|parent| self.tag_name(parent));
                if matches!(parent, Some("script" | "style")) {
                    out.push_str(t);
                } else {
                    for ch in t.chars() {
                        match ch {
                            '&' => out.push_str("&amp;"),
                            '<' => out.push_str("&lt;"),
                            '>' => out.push_str("&gt;"),
                            _ => out.push(ch),
                        }
                    }
                }
            }
            NodeKind::Comment(c) => {
                out.push_str("<!--");
                out.push_str(c);
                out.push_str("-->");
            }
        }
    }
}

/// Attributes the document index reads.
fn is_indexed(attr: &str) -> bool {
    ["id", "for", "form", "name", "type", "checked"]
        .iter()
        .any(|name| attr.eq_ignore_ascii_case(name))
}

struct ArenaSink {
    arena: RefCell<DomArena>,
    names: RefCell<BTreeMap<NodeId, QualName>>,
}

impl TreeSink for ArenaSink {
    type Handle = NodeId;
    type Output = DomArena;
    type ElemName<'a>
        = Ref<'a, QualName>
    where
        Self: 'a;

    fn finish(self) -> Self::Output {
        self.arena.into_inner()
    }

    fn parse_error(&self, _msg: Cow<'static, str>) {}

    fn get_document(&self) -> Self::Handle {
        0
    }

    fn elem_name<'a>(&'a self, target: &'a Self::Handle) -> Self::ElemName<'a> {
        Ref::map(self.names.borrow(), |names| &names[target])
    }

    fn create_element(
        &self,
        name: QualName,
        attrs: Vec<Attribute>,
        flags: ElementFlags,
    ) -> Self::Handle {
        let mut attr_map = BTreeMap::new();
        for a in attrs {
            attr_map.insert(
                a.name.local.to_string().to_ascii_lowercase(),
                a.value.to_string(),
            );
        }
        let mut arena = self.arena.borrow_mut();
        let template_contents = if flags.template {
            Some(arena.allocate(NodeKind::Document))
        } else {
            None
        };
        let id = arena.allocate(NodeKind::Element {
            tag: name.local.to_string().to_ascii_lowercase(),
            attrs: attr_map,
            template_contents,
        });
        drop(arena);
        self.names.borrow_mut().insert(id, name);
        id
    }

    fn create_comment(&self, text: StrTendril) -> Self::Handle {
        self.arena
            .borrow_mut()
            .allocate(NodeKind::Comment(text.to_string()))
    }

    fn create_pi(&self, _target: StrTendril, data: StrTendril) -> Self::Handle {
        self.create_comment(data)
    }

    fn append(&self, parent: &Self::Handle, child: NodeOrText<Self::Handle>) {
        let mut arena = self.arena.borrow_mut();
        match child {
            NodeOrText::AppendNode(id) => arena.append_child(*parent, id),
            NodeOrText::AppendText(text) => {
                if let Some(&last) = arena.nodes[*parent].children.last() {
                    if let NodeKind::Text(existing) = &mut arena.nodes[last].kind {
                        existing.push_str(&text);
                        return;
                    }
                }
                let id = arena.create_text(&text);
                arena.append_child(*parent, id);
            }
        }
    }

    fn append_based_on_parent_node(
        &self,
        element: &Self::Handle,
        prev_element: &Self::Handle,
        child: NodeOrText<Self::Handle>,
    ) {
        let has_parent = self.arena.borrow().nodes[*element].parent.is_some();
        if has_parent {
            self.append_before_sibling(element, child);
        } else {
            self.append(prev_element, child);
        }
    }

    fn append_doctype_to_document(
        &self,
        _name: StrTendril,
        _public_id: StrTendril,
        _system_id: StrTendril,
    ) {
    }

    fn get_template_contents(&self, target: &Self::Handle) -> Self::Handle {
        match &self.arena.borrow().nodes[*target].kind {
            NodeKind::Element {
                template_contents: Some(id),
                ..
            } => *id,
            _ => panic!("not a template"),
        }
    }

    fn same_node(&self, x: &Self::Handle, y: &Self::Handle) -> bool {
        x == y
    }

    fn set_quirks_mode(&self, mode: QuirksMode) {
        self.arena.borrow_mut().quirks_mode = matches!(mode, QuirksMode::Quirks);
    }

    fn append_before_sibling(&self, sibling: &Self::Handle, new_node: NodeOrText<Self::Handle>) {
        let mut arena = self.arena.borrow_mut();
        let Some(parent) = arena.nodes[*sibling].parent else {
            return;
        };
        let pos = arena.nodes[parent]
            .children
            .iter()
            .position(|&c| c == *sibling)
            .unwrap_or(0);
        match new_node {
            NodeOrText::AppendNode(id) => {
                arena.remove_from_parent(id);
                let pos = arena.nodes[parent]
                    .children
                    .iter()
                    .position(|&c| c == *sibling)
                    .unwrap_or(0);
                arena.nodes[id].parent = Some(parent);
                arena.nodes[parent].children.insert(pos, id);
            }
            NodeOrText::AppendText(text) => {
                if pos > 0 {
                    let prev = arena.nodes[parent].children[pos - 1];
                    if let NodeKind::Text(existing) = &mut arena.nodes[prev].kind {
                        existing.push_str(&text);
                        return;
                    }
                }
                let id = arena.create_text(&text);
                arena.nodes[id].parent = Some(parent);
                arena.nodes[parent].children.insert(pos, id);
            }
        }
    }

    fn add_attrs_if_missing(&self, target: &Self::Handle, attrs: Vec<Attribute>) {
        let mut arena = self.arena.borrow_mut();
        if let NodeKind::Element { attrs: map, .. } = &mut arena.nodes[*target].kind {
            for a in attrs {
                map.entry(a.name.local.to_string().to_ascii_lowercase())
                    .or_insert_with(|| a.value.to_string());
            }
        }
    }

    fn remove_from_parent(&self, target: &Self::Handle) {
        self.arena.borrow_mut().remove_from_parent(*target);
    }

    fn reparent_children(&self, node: &Self::Handle, new_parent: &Self::Handle) {
        let mut arena = self.arena.borrow_mut();
        let children: Vec<NodeId> = arena.nodes[*node].children.drain(..).collect();
        for c in children {
            arena.nodes[c].parent = Some(*new_parent);
            arena.nodes[*new_parent].children.push(c);
        }
    }
}
