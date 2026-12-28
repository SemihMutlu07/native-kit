//! What ordinary pages do: change their own content, wait for load, use common properties.
use super::*;

fn page_with(html: &str) -> EngineState {
    let mut e = EngineState::new();
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual"}),
    );
    let setup = format!("document.body.innerHTML = {}", json!(html));
    let r = e.call("preview_evaluate", &json!({"expression":setup}));
    assert!(r["error"].is_null(), "{r}");
    e
}

/// Run each step as its own turn and return the last value.
fn turns(e: &mut EngineState, steps: &[&str]) -> Value {
    let mut last = Value::Null;
    for step in steps {
        let code = format!("(() => {{ {step} }})()");
        let r = e.call("preview_evaluate", &json!({"expression":code}));
        assert!(r["error"].is_null(), "{step}: {r}");
        last = r["value"].clone();
    }
    last
}

/// A local site in a temporary folder. The folder goes when this does.
struct Site(std::path::PathBuf, EngineState);

impl Site {
    fn open(name: &str, files: &[(&str, &str)]) -> (Self, Value) {
        let root = std::env::temp_dir().join(format!("dormer-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        for (file, text) in files {
            std::fs::write(root.join(file), text).unwrap();
        }
        let mut e = EngineState::new();
        let opened = e.call(
            "preview_open",
            &json!({"url":"kit://app/index.html","root":root,"clock":"manual"}),
        );
        (Self(root, e), opened)
    }
}

impl Drop for Site {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn step(e: &mut EngineState, ms: f64) -> Value {
    e.call("clock_step", &json!({"mode":"manual","deltaMs":ms}))
}

const WIDTHS: &str =
    "return [...document.getElementById('c').children].map(n => n.getBoundingClientRect().width)";

#[test]
fn markup_set_by_a_script_survives_other_changes_in_the_same_turn() {
    let list = "const l = document.getElementById('l') || document.createElement('ul'); l.id = 'l'; l.innerHTML = '<li>one</li><li>two</li>'; const li = document.createElement('li'); li.textContent = 'three';";
    let read = "return document.getElementById('l').textContent";
    for (change, text) in [
        ("l.appendChild(li)", "onetwothree"),
        ("l.insertBefore(li, l.firstChild)", "threeonetwo"),
        ("l.prepend(li)", "threeonetwo"),
        ("l.append('x')", "onetwox"),
        ("l.removeChild(l.firstChild)", "two"),
        ("l.lastChild.remove()", "one"),
        ("l.firstChild.textContent = 'uno'", "unotwo"),
        ("l.children[1].setAttribute('class', 'x')", "onetwo"),
        ("l.replaceChildren(li)", "three"),
        ("l.textContent = ''; l.appendChild(li)", "three"),
        ("l.innerHTML += '<li>3</li>'", "onetwo3"),
    ] {
        // Reads in the same turn see the markup, then the commit keeps it.
        let seen = format!("{list} const seen = [l.textContent, l.children.length, l.firstChild.localName]; {change}; return [seen, l.textContent]");
        let mut e = page_with("<ul id=l></ul>");
        assert_eq!(
            turns(&mut e, &[&seen]),
            json!([["onetwo", 2, "li"], text]),
            "{change}"
        );
        assert_eq!(turns(&mut e, &[read]), text, "{change}");
        // The same on a list that is not in the page yet.
        let mut e = page_with("<p></p>");
        let detached = format!("{list} {change}; document.body.appendChild(l)");
        assert_eq!(turns(&mut e, &[&detached, read]), text, "detached {change}");
    }
}

#[test]
fn a_reattached_element_never_writes_to_another_element() {
    let mut e = page_with("<div id=p><i>A</i><b>B</b></div><div id=q></div>");
    let html = turns(
        &mut e,
        &[
            "globalThis.K = document.getElementById('p').children[0]; K.remove()",
            "const n = document.createElement('i'); n.textContent = 'NEW'; document.getElementById('p').appendChild(n)",
            "document.getElementById('q').appendChild(K); K.textContent = 'K2'; K.setAttribute('data-k', '1'); K.style.color = 'red'",
            "return document.body.innerHTML",
        ],
    );
    assert_eq!(
        html,
        r#"<div id="p"><b>B</b><i>NEW</i></div><div id="q"><i data-k="1" style="color:red">K2</i></div>"#
    );
    // A removed element has no place on the page until it is back.
    let mut e = page_with("<div id=p><i id=k>A</i></div>");
    let detached = turns(
        &mut e,
        &[
            "globalThis.K = document.getElementById('k'); K.remove()",
            "const b = K.getBoundingClientRect(); K.textContent = 'gone'; return [b.width, b.height, document.body.textContent]",
        ],
    );
    assert_eq!(detached, json!([0, 0, ""]));
}

/// The engine's tree below `id`, written the way `SHAPE` writes the script's.
fn shape(dom: &DomArena, id: NodeId, out: &mut String) {
    let mut text = String::new();
    for &child in dom.nodes[id].children.iter().chain([&usize::MAX]) {
        let run = match dom.nodes.get(child).map(|n| &n.kind) {
            Some(NodeKind::Text(t)) => {
                text.push_str(t);
                continue;
            }
            _ => std::mem::take(&mut text),
        };
        if !run.is_empty() {
            out.push_str(&json!(run).to_string());
        }
        let Some(tag) = dom.tag_name(child) else {
            continue;
        };
        out.push_str(&format!("<{tag} {}>", json!(dom.attrs(child))));
        shape(dom, child, out);
        out.push_str(&format!("</{tag}>"));
    }
}

const SHAPE: &str = "globalThis.shape = node => { let out = '', text = ''; for (const child of [...node.childNodes, null]) { if (child?.nodeType === 3) { text += child.data; continue; } if (text) out += JSON.stringify(text); text = ''; if (!child) break; const attrs = {}; for (const name of child.getAttributeNames().sort()) attrs[name] = child.getAttribute(name); out += '<' + child.localName + ' ' + JSON.stringify(attrs) + '>' + shape(child) + '</' + child.localName + '>'; } return out; }";

// Every element the script ever made stays in `pool`, so later turns reuse removed ones.
const CHANGE: &str = "const root = document.getElementById('root'), before = shape(root);
  const rand = n => Math.floor(Math.random() * n), pick = list => list[rand(list.length)];
  for (let i = 1 + rand(6); i--;) {
    const node = pick(pool), target = pick([root, ...pool]), n = rand(1000);
    switch (rand(14)) {
      case 0: case 1: { const el = document.createElement(pick(['div','p','span','b','i'])); if (rand(2)) el.id = 'n' + n; if (rand(2)) el.textContent = 't' + n; pool.push(el); target.appendChild(el); break; }
      case 2: case 3: if (!node.contains(target)) target.insertBefore(node, pick([null, ...target.childNodes])); break;
      case 4: node.remove(); break;
      case 5: node.textContent = rand(3) ? 't' + n : ''; break;
      case 6: if (rand(3)) node.setAttribute('data-n', n); else node.removeAttribute('data-n'); break;
      case 7: node.innerHTML = '<u>h' + n + '</u>' + (rand(2) ? 'x' : '<s></s>'); if (rand(2)) pool.push(node.firstChild); break;
      case 8: node.append('a' + n, 'b'); break;
      case 10: node.className = 'item' + n; node.id = 'n' + n; break;
      case 11: if (node.parentNode) node.replaceWith(node); break;
      case 12: if (!node.contains(target)) target.replaceChildren(node,node); break;
      case 13: node.style.setProperty('--Size', n+'px'); break;
      case 9: node.style.width = n + 'px'; if (rand(2)) node.style.height = '2px'; break;
    }
  }
  return [before, shape(root)];";

#[test]
fn random_page_changes_leave_the_script_and_engine_trees_equal() {
    for seed in 0..4 {
        let mut e = page_with("<main id=root><p>first</p><div><i>a</i><b>b</b></div></main>");
        let start = format!("{SHAPE}; for (let i = {seed} * 7; i--;) Math.random(); globalThis.pool = [...document.getElementById('root').children]");
        turns(&mut e, &[&start]);
        let engine = |e: &EngineState| {
            let dom = &e.tabs["default"].dom;
            let mut out = String::new();
            shape(dom, dom.find_first_tag("main").unwrap(), &mut out);
            out
        };
        for turn in 0..80 {
            let committed = engine(&e);
            let seen = turns(&mut e, &[CHANGE]);
            let at = format!("seed {seed} turn {turn}");
            assert_eq!(seen[0], committed, "{at}: the script's copy after a commit");
            assert_eq!(seen[1], engine(&e), "{at}: the engine after the change");
        }
        let fork = e.call("tab_fork", &json!({"newTabId":"fork"}));
        assert!(fork["error"].is_null(), "seed {seed}: {fork}");
    }
}

#[test]
fn transitions_follow_elements_when_siblings_are_added() {
    let page = "<style>#c div{height:10px;transition:width 1s linear}</style><div id=c><div id=a style=\"width:100px\">a</div><div id=b style=\"width:300px\"><i>b</i></div></div>";
    let new =
        "const n = document.createElement('div'); n.style.width = '50px'; n.textContent = 'n';";
    let c = "const c = document.getElementById('c');";
    // A new box takes its own size at once and moves nothing else.
    for (add, widths) in [
        ("c.prepend(n)", json!([50, 100, 300])),
        ("c.insertBefore(n, c.children[1])", json!([100, 50, 300])),
        ("c.appendChild(n)", json!([100, 300, 50])),
        ("c.children[0].remove(); c.appendChild(n)", json!([300, 50])),
        ("c.textContent = ''; c.appendChild(n)", json!([50])),
    ] {
        let mut e = page_with(page);
        assert_eq!(
            turns(&mut e, &[&format!("{c}{new}{add}"), WIDTHS]),
            widths,
            "{add}"
        );
    }
    // A running transition carries on through added, removed and reordered siblings.
    for change in [
        "c.appendChild(n)",
        "c.prepend(n)",
        "c.children[1].remove()",
        "c.appendChild(c.children[0])",
        "document.body.appendChild(c.children[1])",
    ] {
        let mut e = page_with(page);
        turns(
            &mut e,
            &["document.getElementById('a').style.width = '300px'"],
        );
        step(&mut e, 500.0);
        let width = "return document.getElementById('a').getBoundingClientRect().width";
        assert_eq!(turns(&mut e, &[width]), 200, "{change}");
        turns(&mut e, &[&format!("{c}{new}{change}")]);
        step(&mut e, 100.0);
        assert_eq!(turns(&mut e, &[width]), 220, "{change}");
        let fork = e.call("tab_fork", &json!({"newTabId":"fork"}));
        assert!(fork["error"].is_null(), "{change}: {fork}");
    }
}

#[test]
fn a_zero_delay_timer_loop_advances_like_a_browser() {
    for start in [
        "globalThis.n = 0; const f = () => { n++; setTimeout(f, 0); }; f()",
        "globalThis.n = 0; (async () => { for (;;) { n++; await new Promise(r => setTimeout(r, 0)); } })()",
        "globalThis.n = 0; setInterval(() => n++, 0)",
    ] {
        let mut e = page_with("<p></p>");
        turns(&mut e, &[start]);
        let stepped = step(&mut e, 16.0);
        assert!(stepped["error"].is_null(), "{start}: {stepped}");
        // Five quick turns, then one every 4 ms.
        let n = turns(&mut e, &["return n"]).as_u64().unwrap();
        assert!((7..=10).contains(&n), "{start}: ran {n} times");
        assert!(step(&mut e, 1000.0)["error"].is_null(), "{start}");
        let fork = e.call("tab_fork", &json!({"newTabId":"fork"}));
        assert!(fork["error"].is_null(), "{start}: {fork}");
    }
}

#[test]
fn timers_pass_their_extra_arguments() {
    let mut e = page_with("<p></p>");
    turns(&mut e, &["globalThis.got = []; setTimeout((a, b) => got.push(a, b), 0, 1, 2); const id = setInterval(x => { got.push(x); clearInterval(id); }, 5, 'i'); setTimeout('got.push(\"code\")', 1)"]);
    step(&mut e, 16.0);
    assert_eq!(turns(&mut e, &["return got"]), json!([1, 2, "code", "i"]));
}

#[test]
fn classic_scripts_run_in_sloppy_mode_and_modules_stay_strict() {
    let (mut site, opened) = Site::open(
        "sloppy",
        &[(
            "index.html",
            "<body><script>counter = 1; function f() { return this === window; } var loose = f();</script><p>hi</p>",
        )],
    );
    assert!(opened["error"].is_null(), "{opened}");
    assert_eq!(
        turns(&mut site.1, &["return [counter, loose, window.counter]"]),
        json!([1, true, 1])
    );
    let (_site, strict) = Site::open(
        "directive",
        &[("index.html", "<script>'use strict'; counter = 1</script>")],
    );
    assert!(
        strict["error"]
            .as_str()
            .is_some_and(|e| e.contains("counter")),
        "{strict}"
    );
    let (_site, opened) = Site::open(
        "strict",
        &[(
            "index.html",
            "<body><script type=module>counter = 1</script>",
        )],
    );
    assert!(
        opened["error"]
            .as_str()
            .is_some_and(|e| e.contains("counter")),
        "{opened}"
    );
}

#[test]
fn pages_receive_dom_content_loaded_and_load() {
    let (mut site, opened) = Site::open(
        "load",
        &[(
            "index.html",
            "<body onload=\"seen.push('body')\"><script>var seen = [document.readyState];
              document.addEventListener('DOMContentLoaded', e => seen.push('dcl ' + document.readyState + ' ' + (e.target === document)));
              window.addEventListener('DOMContentLoaded', () => seen.push('dcl window'));
              window.addEventListener('load', () => { seen.push('load ' + document.readyState); document.body.appendChild(document.createElement('i')); });
              document.addEventListener('load', () => seen.push('never'));</script><p>x</p>
              <script type=module>seen.push('module')</script>",
        )],
    );
    assert!(opened["error"].is_null(), "{opened}");
    let e = &mut site.1;
    assert_eq!(
        turns(
            e,
            &["return [seen, document.readyState, document.getElementsByTagName('i').length]"]
        ),
        json!([
            [
                "loading",
                "module",
                "dcl interactive true",
                "dcl window",
                "load complete",
                "body"
            ],
            "complete",
            1
        ])
    );
    let fork = e.call("tab_fork", &json!({"newTabId":"fork"}));
    assert!(fork["error"].is_null(), "{fork}");
    // A page without scripts is complete too.
    let mut e = page_with("<p></p>");
    assert_eq!(turns(&mut e, &["return document.readyState"]), "complete");
}

#[test]
fn common_element_properties_reach_the_page() {
    let mut e = page_with("<div id=a></div><div id=b></div><button id=c>go</button><div id=d>d</div><img id=i><textarea id=t>hello</textarea><input id=n value=v><select id=s><option value=1>one<option selected>two</select><input id=k type=checkbox>");
    let set = "const el = id => document.getElementById(id);
      el('a').style.cssText = 'width:50px; height:7px';
      el('b').style = 'width:70px';
      el('c').disabled = true; el('d').hidden = true; el('i').alt = 'pic'; el('k').checked = true;
      el('n').placeholder = 'name'; el('n').type = 'email';
      return [el('a').getAttribute('style'), el('a').style.cssText, el('a').style.height, el('b').getAttribute('style'), el('b').style.width,
        el('c').disabled, el('c').getAttribute('disabled'), el('d').hidden, el('i').alt, el('t').value, el('n').value, el('s').value, el('k').checked, el('n').type]";
    assert_eq!(
        turns(&mut e, &[set]),
        json!([
            "width:50px; height:7px",
            "width:50px; height:7px",
            "7px",
            "width:70px",
            "70px",
            true,
            "",
            true,
            "pic",
            "hello",
            "v",
            "two",
            true,
            "email"
        ])
    );
    let read = "const box = id => document.getElementById(id).getBoundingClientRect();
      return [box('a').width, box('a').height, box('b').width, box('d').height, document.getElementById('n').getAttribute('placeholder')]";
    assert_eq!(turns(&mut e, &[read]), json!([50, 7, 70, 0, "name"]));
    let dom = &e.tabs["default"].dom;
    assert_eq!(
        dom.attr(dom.find_first_tag("button").unwrap(), "disabled"),
        Some("")
    );
    let back = "const el = id => document.getElementById(id); el('c').disabled = false; el('d').hidden = false; el('t').value = 'typed';
      return [el('c').hasAttribute('disabled'), el('d').hasAttribute('hidden'), el('t').value]";
    assert_eq!(turns(&mut e, &[back]), json!([false, false, "typed"]));
}

#[test]
fn an_image_shows_its_new_source() {
    let (mut site, _) = Site::open("img", &[]);
    image::RgbaImage::new(2, 1)
        .save(site.0.join("a.png"))
        .unwrap();
    image::RgbaImage::new(1, 2)
        .save(site.0.join("b.png"))
        .unwrap();
    std::fs::write(site.0.join("index.html"), "<body><img id=i src=a.png>").unwrap();
    let root = site.0.clone();
    let e = &mut site.1;
    let opened = e.call(
        "preview_open",
        &json!({"url":"kit://app/index.html","root":root,"clock":"manual"}),
    );
    assert!(opened["error"].is_null(), "{opened}");
    let size = "const b = document.getElementById('i').getBoundingClientRect(); return [b.width, b.height]";
    assert_eq!(turns(e, &[size]), json!([2, 1]));
    let swap = "const i = document.getElementById('i'); i.src = 'b.png'; return [i.getAttribute('src'), i.src]";
    assert_eq!(turns(e, &[swap]), json!(["b.png", "kit://app/b.png"]));
    assert_eq!(turns(e, &[size]), json!([1, 2]));
}

#[test]
fn removing_or_repointing_a_stylesheet_link_changes_the_page() {
    let files = [
        (
            "index.html",
            "<link id=k rel=stylesheet href=a.css><body><p id=w>x</p>",
        ),
        ("a.css", "#w{width:77px}"),
        ("b.css", "#w{width:99px}"),
    ];
    let width = "return document.getElementById('w').getBoundingClientRect().width";
    for (change, expected) in [
        ("document.getElementById('k').remove()", 1008),
        ("document.getElementById('k').href = 'b.css'", 99),
        ("document.getElementById('k').setAttribute('rel', 'none')", 1008),
        ("const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = 'b.css'; document.head.appendChild(l)", 99),
        ("document.head.appendChild(document.createElement('meta'))", 77),
    ] {
        let (mut site, opened) = Site::open("link", &files);
        assert!(opened["error"].is_null(), "{opened}");
        let e = &mut site.1;
        assert_eq!(turns(e, &[width]), 77);
        assert_eq!(turns(e, &[change, width]), expected, "{change}");
        // A fork replays the change without reading the disk again.
        let fork = e.call("tab_fork", &json!({"newTabId":"fork"}));
        assert!(fork["error"].is_null(), "{change}: {fork}");
    }
    // A sheet that is not there names itself.
    let (mut site, _) = Site::open("link-missing", &files);
    let missing = site.1.call(
        "preview_evaluate",
        &json!({"expression":"document.getElementById('k').href = 'none.css'"}),
    );
    assert!(
        missing["error"]
            .as_str()
            .is_some_and(|e| e.contains("none.css")),
        "{missing}"
    );
}

#[test]
fn a_title_set_with_a_head_change_is_kept() {
    for change in [
        "document.title = 'New'; document.head.appendChild(document.createElement('meta'))",
        "document.head.appendChild(document.createElement('meta')); document.title = 'New'",
        "document.title = 'New'",
        "document.querySelector('title').textContent = 'New'",
    ] {
        let (mut site, _) = Site::open("title", &[("index.html", "<title>Old</title><body>")]);
        let e = &mut site.1;
        assert_eq!(
            turns(e, &[&format!("{change}; return document.title")]),
            "New",
            "{change}"
        );
        assert_eq!(turns(e, &["return document.title"]), "New", "{change}");
        assert_eq!(
            e.call("preview_status", &json!({}))["title"],
            "New",
            "{change}"
        );
    }
    // A page without a title element gets one.
    let mut e = page_with("<p></p>");
    turns(&mut e, &["document.title = 'Made'"]);
    assert_eq!(e.call("preview_status", &json!({}))["title"], "Made");
}

#[test]
fn descendant_selectors_try_every_ancestor() {
    for depth in 1..=8 {
        let nested = format!(
            "{}<p id=p>t</p>{}",
            "<div>".repeat(depth),
            "</div>".repeat(depth)
        );
        let mut e = page_with(&format!("<style>.x > div p{{width:55px}} .x > div > div + section i{{width:9px;display:block}}</style><div class=x><div>{nested}<section><b><i id=i>i</i></b></section></div></div>"));
        let read = "const w = id => document.getElementById(id).getBoundingClientRect().width;
          return [document.querySelectorAll('.x > div p').length, document.querySelector('.x > div > div + section i')?.id, w('p'), w('i')]";
        let changed = format!("document.body.appendChild(document.createElement('u')); {read}");
        for script in [read, &changed, read] {
            assert_eq!(
                turns(&mut e, &[script]),
                json!([1, "i", 55, 9]),
                "depth {depth}"
            );
        }
    }
}

#[test]
#[cfg(target_os = "macos")]
fn a_font_split_by_script_loads_its_latin_file() {
    let fonts = "/System/Library/Fonts/Supplemental";
    let (mut site, _) = Site::open("fonts", &[]);
    std::fs::copy(
        format!("{fonts}/Courier New.ttf"),
        site.0.join("cyrillic.ttf"),
    )
    .unwrap();
    std::fs::copy(format!("{fonts}/Arial.ttf"), site.0.join("latin.ttf")).unwrap();
    // The order a font host serves: other scripts first, Latin last.
    let css = "@font-face{font-family:'Split';src:url(cyrillic.ttf);unicode-range:U+0301,U+0400-045F,U+0490-0491,U+2116}
      @font-face{font-family:'Split';src:url(latin-ext.ttf);unicode-range:U+0100-02BA,U+02BD-02C5,U+1E00-1E9F}
      @font-face{font-family:'Split';src:url(latin.ttf);unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+2000-206F}
      p{font-family:Split}";
    std::fs::write(
        site.0.join("index.html"),
        "<link rel=stylesheet href=fonts.css><p>text</p>",
    )
    .unwrap();
    let latin = std::fs::read(site.0.join("latin.ttf")).unwrap();
    let mut rules: Vec<_> = css.lines().collect();
    for _ in 0..3 {
        std::fs::write(site.0.join("fonts.css"), rules.join("\n")).unwrap();
        let opened = site.1.call(
            "preview_open",
            &json!({"url":"kit://app/index.html","root":site.0,"clock":"manual"}),
        );
        assert!(opened["error"].is_null(), "{opened}");
        let font = &site.1.tabs["default"].dom.fonts["split"];
        assert!(
            font.bytes[..] == latin[..],
            "loaded {} bytes",
            font.bytes.len()
        );
        site.1.call("preview_close", &json!({}));
        rules[..3].rotate_left(1);
    }
}

#[test]
fn scripts_can_use_everyday_dom_helpers() {
    let mut e = page_with(
        "<ul id=l><li class=a>one</li><li class=b>two <b>x</b></li></ul><p id=p>para</p>",
    );
    let build = "const l = document.getElementById('l'), [a, b] = l.children;
      const card = document.createElement('li'); card.innerHTML = '<span class=t></span><i>!</i>';
      card.querySelector('.t').textContent = 'three';
      const seen = [card.querySelectorAll('span, i').length, card.querySelector('li > i').matches('i'), card.querySelector('b')];
      const parts = document.createDocumentFragment(); parts.append(card, card.cloneNode(true)); l.appendChild(parts);
      a.insertAdjacentHTML('afterend', '<li class=n>new</li>'); a.insertAdjacentHTML('beforeend', '<u>u</u>');
      b.after('tail'); b.before(document.createElement('hr')); l.lastChild.replaceWith('end');
      return [seen, l.querySelectorAll('li').length, a.nextElementSibling.className, b.previousElementSibling.localName,
        l.firstElementChild === a, l.lastElementChild.textContent, l.childElementCount, parts.childNodes.length,
        b.querySelector('b').closest('ul') === l, b.closest('.b') === b, a.closest('p'), b.matches('ul > .b'),
        l.getElementsByClassName('n').length, document.getElementsByClassName('t').length, l.contains(card)]";
    assert_eq!(
        turns(&mut e, &[build]),
        json!([
            [2, true, null],
            4,
            "n",
            "hr",
            true,
            "three!",
            5,
            0,
            true,
            true,
            null,
            true,
            1,
            1,
            true
        ])
    );
    let read = "const l = document.getElementById('l'); return [l.textContent, l.querySelector('.n + hr + .b b').textContent, l.children.length]";
    assert_eq!(
        turns(&mut e, &[read]),
        json!(["oneunewtwo xtailthree!end", "x", 5])
    );
}

#[test]
fn text_a_script_puts_straight_into_a_table_row_is_laid_out() {
    let mut e = page_with(
        "<table style=\"border-collapse:collapse\"><tr id=r><td style=\"border:1px solid\">a</td>\
         <td style=\"border:1px solid\">b</td></tr></table>",
    );
    let loose =
        "const r = document.getElementById('r'); r.append('loose'); r.prepend('first'); return 1";
    let read = "return document.getElementById('r').childNodes.length";
    assert_eq!(turns(&mut e, &[loose, read]), json!(4));
}

#[test]
fn textarea_typing_appends_and_replays() {
    for mask in 0..8 {
        let mut e = page_with("<textarea id=q>start</textarea>");
        let mut expected = String::from("start");
        for (i, text) in [" café", "\n東京", "<b>&"].iter().enumerate() {
            let clear = mask & (1 << i) != 0;
            if clear {
                expected.clear();
            }
            expected.push_str(text);
            let action = json!({"action":"type","locator":"#q","text":text,"clear":clear});
            assert_eq!(e.call("preview_act", &action)["value"], true);
        }
        assert_eq!(
            e.call("tab_fork", &json!({"newTabId":"copy"}))["forkedFrom"],
            "default"
        );
        for tab in ["default", "copy"] {
            let r = e.call(
                "preview_evaluate",
                &json!({"expression":"document.querySelector('#q').value","tabId":tab}),
            );
            assert_eq!(r["value"], expected, "{mask}: {tab}");
        }
    }
}

#[test]
fn idle_tab_frame_survives_history_eviction() {
    let mut e = page_with("<p>Still here</p>");
    let old = e.call("scene_query", &json!({}))["sceneId"].clone();
    e.call(
        "preview_open",
        &json!({"tabId":"idle","url":"about:blank","clock":"manual"}),
    );
    let id = e.call("scene_query", &json!({"tabId":"idle"}))["sceneId"].clone();
    for _ in 0..=MAX_SCENES {
        assert!(step(&mut e, 1.)["error"].is_null());
        assert!(e.scenes.len() <= MAX_SCENES);
        assert!(e.frame(id.as_str().unwrap()).is_some());
    }
    let diff = json!({"fromSceneId":id,"toSceneId":id});
    assert_eq!(e.call("scene_diff", &diff)["changed"], false);
    assert!(e.call("scene_render", &json!({"sceneId":old}))["error"].is_string());
    e.call("preview_close", &json!({"tabId":"idle"}));
    assert!(e.call("scene_diff", &diff)["error"].is_string());
}

#[test]
fn body_load_without_script_and_frame_cancellation() {
    let (mut site, opened) = Site::open(
        "body-load",
        &[("index.html", r#"<body onload="document.title='ready'">"#)],
    );
    assert!(opened["error"].is_null(), "{opened}");
    let e = &mut site.1;
    assert_eq!(turns(e, &["return document.title"]), "ready");
    turns(
        e,
        &["requestAnimationFrame(() => {
        cancelAnimationFrame(other);
        requestAnimationFrame(() => document.title = 'next');
    });
    const other = requestAnimationFrame(() => document.title = 'cancelled')"],
    );
    step(e, 16.);
    assert_eq!(turns(e, &["return document.title"]), "ready");
    step(e, 16.);
    assert_eq!(turns(e, &["return document.title"]), "next");
}

#[test]
fn custom_properties_keep_their_case_across_turns() {
    let mut e = page_with("<div id=q style='--a:12px;width:var(--A,10px);height:var(--a)'></div>");
    let size =
        "const r=document.querySelector('#q').getBoundingClientRect(); return [r.width,r.height]";
    assert_eq!(
        turns(
            &mut e,
            &[
                "document.querySelector('#q').style.setProperty('--A','47px')",
                size
            ]
        ),
        json!([47, 12])
    );
    assert_eq!(
        turns(
            &mut e,
            &[
                "document.querySelector('#q').style.removeProperty('--A')",
                size
            ]
        ),
        json!([10, 12])
    );
}

#[test]
fn password_values_stay_out_of_snapshots_and_queries() {
    for kind in ["PASSWORD", "Password", "password"] {
        let mut e = page_with(&format!("<input type={kind} value='private-text'>"));
        for secret in ["private-text", "new-secret-東京", "longer-secret-1234"] {
            let write = format!("document.querySelector('input').value={}", json!(secret));
            assert_eq!(
                turns(
                    &mut e,
                    &[&write, "return document.querySelector('input').value"]
                ),
                secret
            );
            for tool in ["preview_snapshot", "scene_query"] {
                assert!(
                    !e.call(tool, &json!({})).to_string().contains(secret),
                    "{tool}: {kind}"
                );
            }
        }
    }
}

#[test]
fn split_clock_steps_preserve_timer_order_on_replay() {
    for seed in 0..12 {
        let mut e = page_with("<p></p>");
        let mut due = vec![];
        for i in 0..8 {
            due.push(((seed + i * i) % 5, i));
        }
        let delays: Vec<_> = due.iter().map(|(d, _)| *d as f64 / 8.).collect();
        turns(
            &mut e,
            &[&format!(
                "globalThis.fired = [];
            const timers = {}.map((d,i)=>setTimeout(n=>fired.push(n),d,i));
            clearTimeout(timers[{}]);",
                json!(delays),
                seed % 8
            )],
        );
        assert_eq!(
            e.call("tab_fork", &json!({"newTabId":"split"}))["forkedFrom"],
            "default"
        );
        let cut = (seed % 9) as f64 / 8.;
        for delta in [cut, 1. - cut] {
            let r = e.call(
                "clock_step",
                &json!({"tabId":"split","mode":"manual","deltaMs":delta}),
            );
            assert!(r["error"].is_null(), "{seed}: {r}");
        }
        assert_eq!(step(&mut e, 1.)["timersFired"], 7);
        due.sort();
        let order: Vec<_> = due
            .into_iter()
            .map(|(_, i)| i)
            .filter(|i| *i != seed % 8)
            .collect();
        for tab in ["default", "split"] {
            let r = e.call(
                "preview_evaluate",
                &json!({"tabId":tab,"expression":"fired"}),
            );
            assert_eq!(r["value"], json!(order), "{seed}: {tab}");
        }
    }
}

#[test]
fn each_equal_deadline_timer_gets_a_microtask_checkpoint() {
    for time in [0., 0.125, 1., 25.] {
        let mut e = page_with("<p></p>");
        turns(
            &mut e,
            &[&format!(
                "globalThis.log=[];
            setTimeout(()=>Promise.resolve().then(()=>log.push('microtask')),{time});
            setTimeout(()=>log.push('second'),{time});"
            )],
        );
        assert_eq!(step(&mut e, time)["timersFired"], 2);
        assert_eq!(
            turns(&mut e, &["return log"]),
            json!(["microtask", "second"])
        );
    }
}

fn node(e: &mut EngineState, selector: &str) -> Value {
    e.call("scene_query", &json!({"selector":selector}))["nodes"][0].clone()
}

#[test]
fn scrolling_a_target_into_view_moves_each_scroller_then_the_page() {
    let mut e = page_with(
        "<div style='height:2000px'></div>\
         <div id=list style='height:100px;overflow:auto'><div style='height:600px'></div>\
         <button id=go onclick=\"this.textContent='Done'\">Go</button></div>",
    );
    let click = json!({"action":"click","locator":"#go"});
    let show = json!({"action":"scroll","locator":"#go"});
    let hidden = e.call("scene_query", &json!({}))["contentHash"].clone();
    let shown = e.call("preview_act", &show);
    assert_eq!(shown["scrolled"], 2, "{shown}");
    assert_eq!(e.call("preview_act", &click)["value"], true);
    assert_eq!(node(&mut e, "#go")["name"], "Done");

    // Each scroll is its own step, and the list names itself.
    let log = e.call("scene_timeline", &json!({}));
    let last = log["lastStep"].as_u64().unwrap();
    let steps = log["entries"].as_array().unwrap();
    let kinds: Vec<_> = steps[steps.len() - 3..]
        .iter()
        .map(|s| &s["kind"])
        .collect();
    assert_eq!(kinds, ["scroll", "scroll", "click"], "{log}");
    assert_eq!(steps[steps.len() - 3]["target"], "#list", "{log}");
    assert!(steps[steps.len() - 2]["target"].is_null(), "{log}");

    // Nothing is left to scroll, so nothing is recorded.
    assert_eq!(e.call("preview_act", &show)["scrolled"], 0);
    assert_eq!(e.call("scene_timeline", &json!({}))["lastStep"], last);

    // History rebuilds the same scroll state, and a fork inherits it.
    let before = e.call("scene_seek", &json!({"step": last - 3}));
    assert!(before["error"].is_null(), "{before}");
    assert_eq!(e.call("scene_query", &json!({}))["contentHash"], hidden);
    let box_at = |e: &mut EngineState, tab: &str| {
        e.call("scene_query", &json!({"tabId":tab,"selector":"#go"}))["nodes"][0]["box"].clone()
    };
    assert!(e.call("scene_seek", &json!({"step": last}))["error"].is_null());
    let end = box_at(&mut e, "default");
    assert!(e.call("tab_fork", &json!({"newTabId":"copy"}))["error"].is_null());
    assert_eq!(box_at(&mut e, "copy"), end);
    assert_eq!(
        e.call(
            "preview_act",
            &json!({"tabId":"copy","action":"scroll","locator":"#go"})
        )["scrolled"],
        0
    );
}

#[test]
fn scrolling_into_view_leaves_what_cannot_scroll() {
    for (markup, scrolled, reason) in [
        // Hidden overflow still scrolls for a script, as scrollIntoView does.
        ("<div style='height:100px;overflow:hidden'><div style='height:600px'></div><button id=go>Go</button></div>", 1, ""),
        // Clip overflow never scrolls.
        ("<div style='height:100px;overflow:clip'><div style='height:600px'></div><button id=go>Go</button></div>", 0, "Clipped target"),
        // A fixed box does not move with the page, so the page stays put.
        ("<div style='height:3000px'></div><button id=go style='position:fixed;top:5000px'>Go</button>", 0, "Clipped target"),
        // Nothing lies before the page origin.
        ("<button id=go style='position:absolute;left:-500px'>Go</button>", 0, "Clipped target"),
        // In view already.
        ("<button id=go>Go</button>", 0, ""),
    ] {
        let mut e = page_with(markup);
        let shown = e.call("preview_act", &json!({"action":"scroll","locator":"#go"}));
        assert_eq!(shown["scrolled"], scrolled, "{markup}: {shown}");
        let click = e.call("preview_act", &json!({"action":"click","locator":"#go"}));
        if reason.is_empty() {
            assert_eq!(click["value"], true, "{markup}: {click}");
        } else {
            assert_eq!(click["error"], reason, "{markup}: {click}");
        }
    }
    // A page cannot make one call lay it out without bound.
    let deep = "<div style='height:50px;overflow:auto'><div style='height:90px'></div>".repeat(40);
    let mut e = page_with(&format!(
        "{deep}<button id=go>Go</button>{}",
        "</div>".repeat(40)
    ));
    let shown = e.call("preview_act", &json!({"action":"scroll","locator":"#go"}));
    // The 32 innermost boxes, then the page.
    assert_eq!(shown["scrolled"], 33, "{shown}");
    let click = e.call("preview_act", &json!({"action":"click","locator":"#go"}));
    assert_eq!(click["error"], "Clipped target");
    for locator in [
        "scene-node=",
        "scene-node=#nope",
        "aria-ref=\u{0}",
        "#go, body",
        ":not(",
        "",
    ] {
        let odd = e.call("preview_act", &json!({"action":"scroll","locator":locator}));
        assert!(
            odd["error"].is_string() || odd["scrolled"].is_u64(),
            "{locator}: {odd}"
        );
    }
    let mut e = page_with("<p>None</p>");
    let missing = e.call("preview_act", &json!({"action":"scroll","locator":"#go"}));
    assert_eq!(missing["error"], "Missing or stale target");
    // A distance still scrolls the page, with or without a locator.
    let mut e = page_with("<div style='height:3000px'></div><button id=go>Go</button>");
    let moved = e.call(
        "preview_act",
        &json!({"action":"scroll","locator":"#go","deltaY":40}),
    );
    assert_eq!(moved["value"], true, "{moved}");
    assert!(moved["scrolled"].is_null());
}

fn keys(e: &mut EngineState, tab: &str) -> Vec<String> {
    let frame = e.call("scene_query", &json!({"tabId":tab,"maxNodes":5000}));
    let nodes = frame["nodes"].as_array().unwrap().iter();
    nodes
        .map(|n| n["nodeKey"].as_str().unwrap().to_owned())
        .collect()
}

fn key(e: &mut EngineState, selector: &str) -> String {
    node(e, selector)["nodeKey"].as_str().unwrap().to_owned()
}

/// Click by reference and return what the page says was hit.
fn hit(e: &mut EngineState, key: &str) -> Value {
    turns(e, &["window.hit = null"]);
    let locator = format!("scene-node={key}");
    let acted = e.call("preview_act", &json!({"action":"click","locator":locator}));
    let seen = turns(e, &["return window.hit"]);
    assert_eq!(acted["error"].is_null(), !seen.is_null(), "{key}: {acted}");
    seen
}

const HITS: &str =
    "document.body.addEventListener('click', e => window.hit = e.target.textContent)";

#[test]
fn a_replaced_node_takes_its_key_with_it() {
    let new = "const n = document.createElement('button'); n.id = 'b'; n.textContent = 'New';";
    for (markup, old, change) in [
        (
            "<button id=b>Old</button>",
            "#b",
            "document.getElementById('b').replaceWith(n)",
        ),
        (
            "<button id=b>Old</button>",
            "#b",
            "document.body.innerHTML = '<button id=b>New</button>'",
        ),
        (
            "<button>Old</button>",
            "html[0]>body[0]>button[0]",
            "n.id = ''; document.body.firstChild.replaceWith(n)",
        ),
    ] {
        let mut e = page_with(markup);
        turns(&mut e, &[HITS]);
        assert_eq!(key(&mut e, "button"), old);
        assert_eq!(hit(&mut e, old), "Old");
        turns(&mut e, &[&format!("{new} {change}")]);
        let fresh = key(&mut e, "button");
        assert!(fresh.starts_with(&format!("{old}~")), "{fresh}");
        assert_eq!(hit(&mut e, old), Value::Null, "{change}");
        assert_eq!(hit(&mut e, &fresh), "New", "{change}");
        // A CSS locator means whatever matches now.
        assert!(
            e.call("preview_act", &json!({"action":"click","locator":"button"}))["error"].is_null()
        );
        // The second node is gone too, and its key is not handed on either.
        turns(
            &mut e,
            &["document.body.innerHTML = '<button id=b>Third</button>'"],
        );
        assert!(![old, &fresh].contains(&key(&mut e, "button").as_str()));
    }
}

#[test]
fn a_key_stays_with_its_node_until_it_leaves() {
    let changes = [
        "document.body.prepend(document.createElement('button'))",
        "document.body.prepend(document.body.children[2])",
        "K.id = 'renamed'",
        "K.removeAttribute('id')",
        "const s = document.createElement('section'); document.body.append(s); s.append(K)",
        "K.remove(); document.body.append(K)",
        "document.body.replaceChildren(K)",
    ];
    for id in ["", "id=k"] {
        let mut e = page_with(&format!(
            "<button>One</button><button {id}>Two</button><button>Three</button>"
        ));
        turns(&mut e, &[HITS, "globalThis.K = document.body.children[1]"]);
        let held = keys(&mut e, "default")[2].clone();
        for change in changes {
            turns(&mut e, &[change]);
            assert_eq!(hit(&mut e, &held), "Two", "{id}: {change}");
        }
        // Out for a whole turn. The engine dropped the node, so the element comes back as a new one.
        turns(&mut e, &["K.remove()"]);
        assert_eq!(hit(&mut e, &held), Value::Null);
        turns(&mut e, &["document.body.append(K)"]);
        assert_eq!(hit(&mut e, &held), Value::Null);
        assert_eq!(
            e.call("preview_act", &json!({"action":"click","locator":"button"}))["value"],
            true
        );
    }
}

#[test]
fn a_page_cannot_forge_a_key() {
    let mut e = page_with("");
    let long = "x".repeat(2000);
    let mut names: Vec<String> = [
        "b",
        "b~2",
        "~5",
        "a\"b",
        "p>q",
        "a',\"nodeKey\":\"#b",
        "é\u{1}",
    ]
    .map(String::from)
    .to_vec();
    names.push(long);
    names.extend((0..12).map(|n| format!("b~{n}")));
    let build = format!(
        "document.body.replaceChildren(...{}.map((id, i) => {{
            const n = document.createElement('button'); n.id = id; n.textContent = i; return n; }}))",
        json!(names)
    );
    let mut seen = std::collections::HashSet::new();
    turns(&mut e, &[HITS]);
    for round in 0..3 {
        turns(&mut e, &[&build]);
        let now: Vec<_> = keys(&mut e, "default").split_off(1);
        assert_eq!(now.len(), names.len());
        for key in &now {
            assert!(
                key.len() < 1100 && seen.insert(key.clone()),
                "{round}: {key}"
            );
        }
        for i in [0, 1, 2, 3, 4, 5, 6, 7, 19] {
            assert_eq!(hit(&mut e, &now[i]), i.to_string(), "{}", now[i]);
        }
    }
    let first = names.iter().take(7).map(|name| format!("#{name}"));
    assert!(first.into_iter().all(|key| seen.contains(&key)));
}

#[test]
fn replay_reissues_the_same_keys() {
    let mut e = page_with("<button id=b>A</button><div id=list style='height:50px;overflow:auto'><p style='height:400px'></p><button id=go>Go</button></div>");
    turns(
        &mut e,
        &[
            HITS,
            "const n = document.createElement('button'); n.id = 'b'; n.textContent = 'B'; document.getElementById('b').replaceWith(n)",
            "const l = document.getElementById('list'); l.outer = l.cloneNode(true); l.replaceWith(l.outer)",
            "document.body.prepend(document.createElement('button'))",
        ],
    );
    let state = |e: &mut EngineState, tab: &str| {
        let hash = e.call("scene_query", &json!({"tabId":tab}))["contentHash"].clone();
        (keys(e, tab), hash)
    };
    // Recorded steps that name reissued keys.
    let fresh = key(&mut e, "#b");
    assert_ne!(fresh, "#b");
    assert_eq!(hit(&mut e, &fresh), "B");
    let go = format!("aria-ref={}", key(&mut e, "#go"));
    let shown = e.call("preview_act", &json!({"action":"scroll","locator":go}));
    assert_eq!(shown["scrolled"], 1, "{shown}");
    let tip = state(&mut e, "default");
    let last = e.call("scene_timeline", &json!({}))["lastStep"]
        .as_u64()
        .unwrap();
    assert!(e.call("tab_fork", &json!({"newTabId":"copy"}))["error"].is_null());
    assert_eq!(state(&mut e, "copy"), tip);
    for step in 0..=last {
        assert!(e.call("scene_seek", &json!({"step":step}))["error"].is_null());
        let tab = format!("at{step}");
        let forked = e.call("tab_fork", &json!({"newTabId":tab,"step":step}));
        assert!(forked["error"].is_null(), "{forked}");
        assert_eq!(state(&mut e, "default"), state(&mut e, &tab), "{step}");
        e.call("preview_close", &json!({"tabId":tab}));
    }
    assert_eq!(state(&mut e, "default"), tip);
    // New nodes after the fork get the same keys on both sides, and never an old one.
    for tab in ["default", "copy"] {
        let add =
            json!({"tabId":tab,"expression":"document.body.innerHTML = '<button id=b>C</button>'"});
        assert!(e.call("preview_evaluate", &add)["error"].is_null());
    }
    assert_eq!(state(&mut e, "default"), state(&mut e, "copy"));
    assert!(!tip.0.contains(&key(&mut e, "#b")));
}

fn row(frame: &Value, field: &str, key: &str) -> Value {
    let rows = frame[field].as_array().unwrap();
    let found = rows.iter().find(|n| n["nodeKey"] == key).cloned();
    found.unwrap_or(Value::Null)
}

#[test]
fn compact_rows_keep_a_name_the_page_wrote() {
    let mut e = page_with(
        "<nav id=nav aria-label=Primary><a href='#x'>Home</a></nav>\
         <section id=section aria-labelledby=title><h2 id=title><b>Team</b></h2></section>\
         <label for=save>Keep it</label><button id=save disabled><i>Save</i></button>\
         <ul id=list aria-label=' '><li>One</li></ul><div id=plain><p>Text</p></div>",
    );
    let frame = e.call("scene_query", &json!({"compact":true}));
    for (key, name) in [
        ("#nav", "Primary"),
        ("#section", "Team"),
        ("#save", "Keep it"),
        // Gathered from descendants, whose own rows carry it.
        ("#list", ""),
        ("#plain", ""),
    ] {
        assert_eq!(row(&frame, "nodes", key)["name"], name, "{key}");
    }
}

#[test]
fn rows_state_only_what_the_page_says() {
    for (markup, state) in [
        ("<button id=t>x</button>", json!(null)),
        ("<button id=t aria-expanded=false>x</button>", json!({"expanded":false})),
        ("<button id=t aria-expanded=TRUE>x</button>", json!({"expanded":true})),
        ("<button id=t aria-expanded=mixed aria-pressed=undefined>x</button>", json!(null)),
        ("<button id=t aria-pressed=mixed>x</button>", json!({"pressed":"mixed"})),
        ("<div id=t role=tab aria-selected=true>x</div>", json!({"selected":true})),
        ("<div id=t role=checkbox aria-checked=mixed>x</div>", json!({"checked":"mixed"})),
        ("<input id=t type=checkbox>", json!({"checked":false})),
        ("<input id=t type=Radio checked>", json!({"checked":true})),
        ("<input id=t type=checkbox checked aria-checked=mixed>", json!({"checked":"mixed"})),
        ("<input id=t>", json!({"filled":false})),
        ("<input id=t type=email value='a@b'>", json!({"filled":true})),
        ("<input id=t type=password value=private>", json!({"filled":true})),
        ("<input id=t placeholder=Name value=''>", json!({"filled":false})),
        ("<input id=t type=submit value=Go>", json!(null)),
        ("<input id=t type=range value=5>", json!(null)),
        ("<input id=t type=file>", json!(null)),
        ("<textarea id=t></textarea>", json!({"filled":false})),
        ("<textarea id=t>private</textarea>", json!({"filled":true})),
        ("<select id=t><option value=''>Pick</option><option>private</option></select>", json!({"filled":false})),
        ("<select id=t><option value=''>Pick</option><optgroup><option selected>private</option></optgroup></select>", json!({"filled":true})),
        // Marked twice, so which one a browser would keep is not known here.
        (
            "<input type=radio name=r checked><input id=t type=radio name=r checked>",
            json!(null),
        ),
        (
            "<input type=radio name=r checked><input id=t type=radio name=r>",
            json!({"checked":false}),
        ),
        (
            "<select id=t><option value='' selected>Pick</option><option selected>private</option></select>",
            json!(null),
        ),
        // A list box has no single value.
        ("<select id=t multiple><option>private</option></select>", json!(null)),
    ] {
        let mut e = page_with(markup);
        let compact = e.call("scene_query", &json!({"compact":true}));
        let full = node(&mut e, "#t");
        for seen in [row(&compact, "nodes", "#t"), full] {
            assert_eq!(seen["nodeKey"], "#t", "{markup}");
            assert_eq!(seen["state"], state, "{markup}: {seen}");
            assert_eq!(seen.get("state").is_some(), !state.is_null(), "{markup}");
        }
    }
}

#[test]
fn a_state_change_reaches_the_patch_without_moving_anything() {
    for (markup, change, state) in [
        ("<button id=t aria-expanded=false>x</button>", "t.setAttribute('aria-expanded', 'true')", json!({"expanded":true})),
        ("<button id=t>x</button>", "t.setAttribute('aria-pressed', 'mixed')", json!({"pressed":"mixed"})),
        ("<div id=t aria-selected=true>x</div>", "t.setAttribute('aria-selected', 'false')", json!({"selected":false})),
        ("<input id=t type=checkbox>", "t.checked = true", json!({"checked":true})),
        ("<input id=t type=radio checked>", "t.checked = false", json!({"checked":false})),
        ("<input id=t placeholder=a>", "t.value = 'a'", json!({"filled":true})),
        ("<textarea id=t aria-label=Note style='height:40px'>a</textarea>", "t.value = ''", json!({"filled":false})),
        ("<select id=t style='width:90px'><option value=''>a</option><option value=2>a</option></select>", "t.value = '2'", json!({"filled":true})),
        // One key goes and the other stays: the patch carries the whole new state.
        ("<button id=t aria-expanded=true aria-pressed=true>x</button>", "t.removeAttribute('aria-pressed')", json!({"expanded":true})),
        // Nothing is left to state. An absent field would read as unchanged.
        ("<button id=t aria-expanded=true>x</button>", "t.removeAttribute('aria-expanded')", json!({})),
    ] {
        let mut e = page_with(markup);
        let before = e.call("scene_query", &json!({"compact":true}));
        let run = format!("const t = document.getElementById('t'); {change}");
        turns(&mut e, &[&run]);
        let patch = e.call("scene_query", &json!({"sinceSceneId":before["sceneId"]}));
        let changed = row(&patch, "changed", "#t");
        assert_eq!(changed["state"], state, "{change}: {patch}");
        assert!(changed["box"].is_null() && changed["name"].is_null(), "{change}: {patch}");
        assert_eq!(patch["contentChanged"], true, "{change}");
        let same = e.call("scene_query", &json!({"sinceSceneId":patch["sceneId"]}));
        assert_eq!(same["changed"], json!([]));
    }
}

#[test]
fn typing_fills_a_field() {
    let mut e = page_with("<input id=t type=password>");
    let typed = json!({"action":"type","locator":"#t","text":"private"});
    assert_eq!(node(&mut e, "#t")["state"], json!({"filled":false}));
    assert_eq!(e.call("preview_act", &typed)["value"], true);
    assert_eq!(node(&mut e, "#t")["state"], json!({"filled":true}));
}

#[test]
fn a_document_id_lasts_as_long_as_the_document() {
    let (mut site, _) = Site::open("document", &[("index.html", "<button id=b>Go</button>")]);
    let e = &mut site.1;
    let id = |e: &mut EngineState, args: Value| {
        let id = e.call("scene_query", &args)["documentId"].clone();
        assert!(id.as_str().is_some_and(|id| !id.is_empty()), "{args}");
        id
    };
    let first = id(e, json!({}));
    let old = e.call("scene_query", &json!({"compact":true}))["sceneId"].clone();
    turns(e, &["document.body.prepend('text')"]);
    assert_eq!(id(e, json!({"compact":true})), first);
    assert_eq!(id(e, json!({"sinceSceneId":old})), first);
    assert!(e.call("scene_seek", &json!({"step":0}))["error"].is_null());
    assert_eq!(id(e, json!({})), first);
    e.call("scene_seek", &json!({"step":1}));

    assert!(e.call("tab_fork", &json!({"newTabId":"copy"}))["error"].is_null());
    let mut seen = vec![first, id(e, json!({"tabId":"copy"}))];
    let stale = json!({"tabId":"copy","sinceSceneId":old});
    assert_eq!(e.call("scene_query", &stale)["code"], "unknown_scene");
    for (load, args) in [
        ("preview_reload", json!({})),
        (
            "preview_navigate",
            json!({"url":"kit://app/index.html?again"}),
        ),
        ("preview_back", json!({})),
    ] {
        let old = e.call("scene_query", &json!({}))["sceneId"].clone();
        let key = node(e, "#b")["nodeKey"].as_str().unwrap().to_owned();
        assert!(e.call(load, &args)["error"].is_null(), "{load}");
        let patch = e.call("scene_query", &json!({"sinceSceneId":old}));
        assert_eq!(patch["code"], "unknown_scene", "{load}");
        seen.push(id(e, json!({})));
        // The same page loaded again has the same button. The old reference must not reach it.
        let click = json!({"action":"click","locator":format!("scene-node={key}")});
        assert_eq!(
            e.call("preview_act", &click)["code"],
            "stale_target",
            "{load}"
        );
        assert_ne!(node(e, "#b")["nodeKey"], key, "{load}");
        // The locator a page author would write still finds it, and history rebuilds its key.
        let key = node(e, "#b")["nodeKey"].clone();
        assert_eq!(
            e.call("preview_act", &json!({"action":"click","locator":"#b"}))["value"],
            true
        );
        assert!(
            e.call("scene_seek", &json!({"step":0}))["error"].is_null(),
            "{load}"
        );
        assert_eq!(node(e, "#b")["nodeKey"], key, "{load}");
    }
    for (i, id) in seen.iter().enumerate() {
        assert!(!seen[..i].contains(id), "{seen:?}");
    }
}

#[test]
fn a_row_given_to_another_item_makes_its_button_stale() {
    let row = |n| {
        format!("<div><span id=s{n}>Item {n}</span><p><button id=b{n}>Delete</button><button id=c{n}>Delete</button></p></div>")
    };
    let mut e = page_with(&format!(
        "<h1 id=h>List</h1>{}{}<button id=only>Add</button>",
        row(1),
        row(2)
    ));
    let seen = e.call("scene_query", &json!({"compact":true}))["sceneId"].clone();
    let act = |e: &mut EngineState, id: &str| {
        e.call(
            "preview_act",
            &json!({"action":"click","locator":format!("scene-node=#{id}"),"sceneId":seen}),
        )
    };
    let set = |e: &mut EngineState, id: &str, text: &str| {
        turns(
            e,
            &[&format!(
                "document.getElementById('{id}').textContent = '{text}'"
            )],
        );
    };
    // Text outside the row, and in the other row, leaves the reference good.
    set(&mut e, "h", "Lists");
    set(&mut e, "s2", "Item 8");
    assert_eq!(act(&mut e, "b1")["value"], true);
    // Nothing else reads like Add, so only its own row is compared.
    assert_eq!(act(&mut e, "only")["value"], true);
    set(&mut e, "s1", "Item 9");
    let stale = act(&mut e, "b1");
    assert_eq!(stale["code"], "stale_target", "{stale}");
    assert_eq!(
        stale["error"],
        "Target's surroundings have changed since that observation"
    );
    // The two buttons of a row read alike. What they share is the row, and it has changed.
    assert_eq!(act(&mut e, "c1")["code"], "stale_target");
    assert_eq!(act(&mut e, "b2")["code"], "stale_target");
    set(&mut e, "s1", "Item 1");
    set(&mut e, "s2", "Item 2");
    assert_eq!(act(&mut e, "c1")["value"], true);
}

#[test]
fn an_action_can_name_the_observation_it_came_from() {
    let mut e = page_with(
        "<ul><li id=item><button id=b aria-pressed=false>Archive A</button></li></ul><p>Text</p>",
    );
    turns(&mut e, &[HITS]);
    let act = |e: &mut EngineState, args: Value| {
        turns(e, &["window.hit = null"]);
        let mut call = json!({"action":"click","locator":"scene-node=#b"});
        call.as_object_mut()
            .unwrap()
            .extend(args.as_object().unwrap().clone());
        let before = e.call("scene_timeline", &json!({}))["lastStep"].clone();
        let r = e.call("preview_act", &call);
        let after = e.call("scene_timeline", &json!({}))["lastStep"].clone();
        let hit = turns(e, &["return window.hit"]);
        assert_eq!(r["error"].is_null(), !hit.is_null(), "{args}: {r}");
        assert_eq!(r["error"].is_null(), before != after, "{args}: {r}");
        r
    };
    let seen = e.call("scene_query", &json!({"compact":true}))["sceneId"].clone();
    // Moving the target, or changing something else, does not matter.
    turns(
        &mut e,
        &["document.body.prepend('Above', document.createElement('hr'))"],
    );
    for locator in ["scene-node=#b", "aria-ref=#b"] {
        let r = act(&mut e, json!({"sceneId":seen,"locator":locator}));
        assert_eq!(r["value"], true, "{r}");
    }
    // Anything the caller chose the target by does, and undoing it makes the reference good.
    for (change, undo) in [
        ("b.textContent = 'Archive B'", "b.textContent = 'Archive A'"),
        (
            "b.setAttribute('aria-pressed', 'true')",
            "b.setAttribute('aria-pressed', 'false')",
        ),
        ("b.setAttribute('role', 'tab')", "b.removeAttribute('role')"),
        ("b.disabled = true", "b.disabled = false"),
        ("b.hidden = true", "b.hidden = false"),
    ] {
        let run = |code| format!("const b = document.getElementById('b'); {code}");
        turns(&mut e, &[&run(change)]);
        let r = act(&mut e, json!({"sceneId":seen}));
        assert_eq!(r["code"], "stale_target", "{change}: {r}");
        turns(&mut e, &[&run(undo)]);
        assert_eq!(
            act(&mut e, json!({"sceneId":seen}))["value"],
            true,
            "{undo}"
        );
    }
    // The compact row of a plain container has no name, but the item in it has changed.
    let item = json!({"sceneId":seen,"locator":"scene-node=#item"});
    assert_eq!(act(&mut e, item.clone())["value"], true);
    turns(
        &mut e,
        &["document.getElementById('b').textContent = 'Archive C'"],
    );
    assert_eq!(act(&mut e, item)["code"], "stale_target");
    assert_eq!(act(&mut e, json!({}))["value"], true);

    // The key was not in that observation, or is not on the page.
    turns(&mut e, &["const n = document.createElement('button'); n.id = 'new'; n.textContent = 'New'; document.body.append(n)"]);
    let new = json!({"sceneId":seen,"locator":"scene-node=#new"});
    assert_eq!(act(&mut e, new)["code"], "stale_target");
    for locator in [
        "scene-node=#gone",
        "aria-ref=#gone",
        "scene-node=",
        "aria-ref=e1-2",
    ] {
        let r = act(&mut e, json!({"locator":locator}));
        assert_eq!(r["error"], "Missing or stale target", "{locator}");
        assert_eq!(r["code"], "stale_target", "{locator}");
        assert_eq!(
            act(&mut e, json!({"locator":locator,"sceneId":seen}))["code"],
            "stale_target"
        );
        let show = json!({"locator":locator,"action":"scroll"});
        assert_eq!(e.call("preview_act", &show)["code"], "stale_target");
    }
    // A selector that matches nothing is not a stale reference.
    assert_eq!(
        act(&mut e, json!({"locator":"#gone"}))["code"],
        "operation_failed"
    );

    // Unknown, or from another tab.
    assert_eq!(
        act(&mut e, json!({"sceneId":"sc_999999"}))["code"],
        "stale_target"
    );
    assert!(e.call("tab_fork", &json!({"newTabId":"copy"}))["error"].is_null());
    let other = e.call("scene_query", &json!({"tabId":"copy"}))["sceneId"].clone();
    assert_eq!(
        act(&mut e, json!({"sceneId":other}))["code"],
        "stale_target"
    );
    let now = e.call("scene_query", &json!({}))["sceneId"].clone();
    let copy = json!({"action":"click","locator":"scene-node=#b","tabId":"copy","sceneId":now});
    assert_eq!(e.call("preview_act", &copy)["code"], "stale_target");

    // Only a reference can go stale.
    for args in [
        json!({"locator":"#b"}),
        json!({"locator":"button"}),
        json!({"locator":null,"x":20,"y":20}),
        json!({"locator":null,"action":"scroll","deltaY":5}),
        json!({"sceneId":7}),
    ] {
        let mut call = json!({"sceneId":now});
        call.as_object_mut()
            .unwrap()
            .extend(args.as_object().unwrap().clone());
        assert_eq!(act(&mut e, call)["code"], "invalid_arguments", "{args}");
    }
    // Every action is checked, not only a click.
    turns(
        &mut e,
        &["document.getElementById('b').textContent = 'Archive D'"],
    );
    for action in ["hover", "double_click", "right_click", "type", "scroll"] {
        let call = json!({"action":action,"text":"x","locator":"scene-node=#b","sceneId":seen});
        assert_eq!(act(&mut e, call)["code"], "stale_target", "{action}");
    }

    // A reload ends every reference to the old document.
    e.call("preview_reload", &json!({}));
    let r = e.call(
        "preview_act",
        &json!({"action":"click","locator":"scene-node=#b","sceneId":now}),
    );
    assert_eq!(r["code"], "stale_target");
}

#[test]
fn an_observation_expires_and_a_live_clock_still_runs_first() {
    let mut e = page_with("<button id=b>Go</button>");
    let click = |seen: &Value| json!({"action":"click","locator":"scene-node=#b","sceneId":seen});
    let seen = e.call("scene_query", &json!({}))["sceneId"].clone();
    for _ in 0..=MAX_SCENES {
        step(&mut e, 1.);
    }
    assert_eq!(e.call("preview_act", &click(&seen))["code"], "stale_target");

    // What the page does before the click counts, as it does without a sceneId.
    let mut e = EngineState::new();
    e.call("preview_open", &json!({"url":"about:blank","clock":"live"}));
    turns(
        &mut e,
        &["document.body.innerHTML = '<button id=b>A</button>'"],
    );
    let seen = e.call("scene_query", &json!({}));
    let later = "setTimeout(() => document.getElementById('b').textContent = 'B', 20)";
    turns(&mut e, &[later]);
    std::thread::sleep(Duration::from_millis(40));
    assert_eq!(
        e.call("preview_act", &click(&seen["sceneId"]))["code"],
        "stale_target"
    );
}

fn act(e: &mut EngineState, args: Value) -> Value {
    e.call("preview_act", &args)
}

fn last_step(e: &mut EngineState) -> u64 {
    let status = e.call("preview_status", &json!({}));
    status["lastStep"].as_u64().unwrap()
}

#[test]
fn an_answer_names_its_target_as_the_row_does() {
    let mut e = page_with(
        "<button id=b>Go</button><input id=p type=password aria-label=Secret value=hunter2>\
         <button id=long></button><div id=d><p>Text</p></div>",
    );
    turns(
        &mut e,
        &["document.getElementById('long').textContent = 'x'.repeat(5000)"],
    );
    for (selector, args) in [
        ("#b", json!({"action":"click"})),
        ("#b", json!({"action":"hover"})),
        ("#b", json!({"action":"scroll"})),
        ("#p", json!({"action":"type","text":"more"})),
        ("#long", json!({"action":"click"})),
        ("#d", json!({"action":"click"})),
    ] {
        let rows = e.call("scene_query", &json!({"compact":true}));
        let row = row(&rows, "nodes", selector);
        let mut call = args.clone();
        call["locator"] = json!(selector);
        let r = act(&mut e, call);
        assert_eq!(r["value"], true, "{r}");
        assert_eq!(r["dispatch"], "scene", "{r}");
        assert_eq!(r["outcome"], "dispatched", "{r}");
        let target = r["target"].as_object().unwrap();
        assert_eq!(target.len(), 4, "{r}");
        for (field, value) in target {
            assert_eq!(value, &row[field], "{selector} {field}");
        }
        assert!(target["name"].as_str().unwrap().len() <= 256);
        assert!(!r.to_string().contains("hunter2"));
    }
    // A page scroll acts on no node.
    let r = act(&mut e, json!({"action":"scroll","deltaY":5}));
    assert_eq!(
        r,
        json!({"value":true,"dispatch":"scene","outcome":"dispatched"})
    );
}

#[test]
fn a_refusal_says_nothing_was_sent() {
    let mut e = page_with(
        "<button id=b>Go</button><button id=off disabled>Off</button><input id=ro readonly>\
         <button id=under>Under</button><div style='position:fixed;left:0;top:0;width:900px;height:200px'></div>\
         <button id=out style='position:absolute;left:-500px'>Out</button>\
         <button id=low style='position:absolute;top:300px'>Low</button>",
    );
    turns(&mut e, &[HITS, "window.hit = null"]);
    let before = last_step(&mut e);
    for (args, code) in [
        (
            json!({"action":"click","locator":"#off"}),
            "operation_failed",
        ),
        (
            json!({"action":"click","locator":"#gone"}),
            "operation_failed",
        ),
        (
            json!({"action":"click","locator":"scene-node=#gone"}),
            "stale_target",
        ),
        (
            json!({"action":"click","locator":"#under"}),
            "occluded_target",
        ),
        (
            json!({"action":"click","locator":"#out"}),
            "operation_failed",
        ),
        (
            json!({"action":"press_key","locator":"#low"}),
            "unsupported_operation",
        ),
        (
            json!({"action":"click","locator":"#low","native":true}),
            "unsupported_operation",
        ),
        (
            json!({"action":"type","locator":"#low","text":"x"}),
            "operation_failed",
        ),
        (
            json!({"action":"click","locator":"#low","sceneId":"s"}),
            "invalid_arguments",
        ),
        (
            json!({"action":"click","locator":"#low","tabId":"none"}),
            "unknown_tab",
        ),
        (
            json!({"action":"click","locator":"#low","tabId":""}),
            "invalid_arguments",
        ),
        (
            json!({"action":"click","locator":"#low","expect":{"condition":"smell"}}),
            "invalid_arguments",
        ),
        (
            json!({"action":"scroll","deltaY":1e300}),
            "invalid_arguments",
        ),
    ] {
        let r = act(&mut e, args.clone());
        assert!(r["error"].is_string(), "{args}: {r}");
        assert_eq!(r["code"], code, "{args}: {r}");
        assert_eq!(r["outcome"], "rejected", "{args}: {r}");
    }
    assert_eq!(last_step(&mut e), before);
    assert_eq!(turns(&mut e, &["return window.hit"]), Value::Null);
    // History before the last step is read only, so nothing is sent there either.
    e.call("scene_seek", &json!({"step":0}));
    e.call("scene_seek", &json!({"step":1}));
    let r = act(&mut e, json!({"action":"click","locator":"#low"}));
    assert_eq!(r["code"], "history_read_only", "{r}");
    assert_eq!(r["outcome"], "rejected", "{r}");
}

#[test]
fn an_expected_result_is_verified_without_a_second_click() {
    let page = "<button id=b>Go</button><p id=s></p>";
    let count = "window.n = 0; document.getElementById('b').onclick = () => { n++;";
    let now = format!("{count} document.getElementById('s').textContent = 'Saved' }}");
    let late = format!(
        "{count} setTimeout(() => document.getElementById('s').textContent = 'Saved', 60) }}"
    );
    let click = |value: &str| {
        json!({"action":"click","locator":"#b",
            "expect":{"condition":"text","value":value,"timeoutMs":300}})
    };
    for clock in ["manual", "live"] {
        for (script, value, outcome) in [
            (&now, "Saved", "verified"),
            (&now, "Never", "timeout"),
            // Manual time does not move by itself.
            (
                &late,
                "Saved",
                if clock == "live" {
                    "verified"
                } else {
                    "timeout"
                },
            ),
        ] {
            let mut e = EngineState::new();
            e.call("preview_open", &json!({"url":"about:blank","clock":clock}));
            turns(
                &mut e,
                &[
                    &format!("document.body.innerHTML = {}", json!(page)),
                    script,
                ],
            );
            let r = act(&mut e, click(value));
            assert_eq!(r["outcome"], outcome, "{clock} {value}: {r}");
            if outcome == "verified" {
                assert_eq!(r["value"], true, "{r}");
                assert_eq!(r["target"]["nodeKey"], "#b", "{r}");
            } else {
                assert_eq!(r["code"], "timeout", "{r}");
                assert!(r["value"].is_null(), "{r}");
                assert_eq!(
                    r["error"].as_str().unwrap().contains("clock_step"),
                    clock == "manual"
                );
            }
            assert_eq!(turns(&mut e, &["return n"]), 1, "{clock} {value}");
        }
    }
}

/// The state after the last step, with what a script reads, is the same when history rebuilds it
/// and in a fork.
fn assert_replays(e: &mut EngineState, read: &str) {
    let state = |e: &mut EngineState, tab: &str| {
        let code = json!({"tabId":tab,"expression":read});
        let r = e.call("preview_evaluate", &code);
        assert!(r["error"].is_null(), "{r}");
        let frame = e.call("scene_query", &json!({"tabId":tab,"maxNodes":5000}));
        (
            r["value"].clone(),
            frame["contentHash"].clone(),
            frame["nodes"].clone(),
        )
    };
    let start = |e: &mut EngineState| {
        let r = e.call("scene_seek", &json!({"step":0}));
        assert!(r["error"].is_null(), "{r}");
        e.call("scene_query", &json!({}))["contentHash"].clone()
    };
    let end = state(e, "default");
    let last = last_step(e);
    let first = start(e);
    let r = e.call("scene_seek", &json!({"step":last}));
    assert!(r["error"].is_null(), "{r}");
    assert_eq!(state(e, "default"), end);
    assert_eq!(start(e), first);
    let r = e.call("tab_fork", &json!({"newTabId":"replayed","step":last}));
    assert!(r["error"].is_null(), "{r}");
    assert_eq!(state(e, "replayed"), end);
    e.call("preview_close", &json!({"tabId":"replayed"}));
    // The read above added a step after `last`.
    e.call("scene_seek", &json!({"step":last + 1}));
}

fn kinds(e: &mut EngineState, from: u64) -> Vec<String> {
    let log = e.call("scene_timeline", &json!({"offset":from + 1,"limit":200}));
    let steps = log["entries"].as_array().unwrap().iter();
    steps
        .map(|s| s["kind"].as_str().unwrap().to_owned())
        .collect()
}

#[test]
fn an_action_scrolls_its_target_into_view_first() {
    let page = "<div style='height:2000px'></div>\
         <div id=list style='height:100px;overflow:auto'><div style='height:600px'></div>\
         <button id=go>Go</button><input id=t></div>";
    for (args, kind) in [
        (json!({"action":"click","locator":"#go"}), "click"),
        (
            json!({"action":"hover","locator":"scene-node=#go"}),
            "hover",
        ),
        (json!({"action":"type","locator":"#t","text":"x"}), "type"),
    ] {
        let mut e = page_with(page);
        turns(
            &mut e,
            &["window.n = 0; for (const t of ['click', 'mousemove', 'input']) document.addEventListener(t, () => n++)"],
        );
        let before = last_step(&mut e);
        let r = act(&mut e, args);
        assert_eq!(r["value"], true, "{r}");
        assert_eq!(r["scrolled"], 2, "{r}");
        assert_eq!(kinds(&mut e, before), ["scroll", "scroll", kind]);
        assert_replays(&mut e, "n");
        assert_eq!(turns(&mut e, &["return n"]), 1);
    }
    // In view now, so the same click scrolls nothing and does not say it did.
    let mut e = page_with(page);
    let click = json!({"action":"click","locator":"#go"});
    act(&mut e, click.clone());
    let r = act(&mut e, click);
    assert_eq!(r["value"], true, "{r}");
    assert!(r["scrolled"].is_null(), "{r}");
}

#[test]
fn only_an_action_that_could_run_scrolls() {
    let low = "<div style='height:2000px'></div><button id=off disabled>Off</button><button id=go>Go</button>";
    for args in [
        json!({"action":"click","locator":"#off"}),
        json!({"action":"press_key","locator":"#go"}),
        json!({"action":"type","locator":"#go","text":"x"}),
        json!({"action":"click","x":20,"y":2010}),
    ] {
        let mut e = page_with(low);
        let before = last_step(&mut e);
        let r = act(&mut e, args.clone());
        assert_eq!(r["outcome"], "rejected", "{args}: {r}");
        assert!(r["scrolled"].is_null(), "{args}: {r}");
        assert_eq!(last_step(&mut e), before, "{args}");
    }
    // The page moved before these were refused, so the answer does not say nothing happened.
    for (page, code) in [
        ("<div style='height:2000px'></div><div style='height:50px;overflow:clip'><div style='height:90px'></div><button id=go>Go</button></div>", "operation_failed"),
        ("<div style='height:2000px'></div><button id=go>Go</button><div style='position:fixed;left:0;top:0;width:2000px;height:2000px'></div>", "occluded_target"),
    ] {
        let mut e = page_with(page);
        turns(&mut e, &[HITS, "window.hit = null"]);
        let r = act(&mut e, json!({"action":"click","locator":"#go"}));
        assert_eq!(r["code"], code, "{r}");
        assert_eq!(r["outcome"], "failed", "{r}");
        assert_eq!(r["scrolled"], 1, "{r}");
        assert_eq!(turns(&mut e, &["return window.hit"]), Value::Null);
    }
}

/// Every event of these kinds, in order, with where focus was at the time.
const EVENTS: &str = "window.log = []; for (const type of ['click', 'input', 'change', 'blur', 'focusout', 'focus', 'focusin']) \
    document.addEventListener(type, e => { if (e.target.id) log.push(type + ':' + e.target.id + '@' + (document.activeElement.id || 'body')) }, true)";

#[test]
fn a_click_and_typing_move_focus_in_a_browsers_order() {
    let mut e =
        page_with("<input id=a><input id=b><button id=c><i id=in>Go</i></button><p id=p>Text</p>");
    turns(&mut e, &[EVENTS]);
    assert_eq!(
        turns(&mut e, &["return document.activeElement === document.body"]),
        true
    );
    for (args, seen) in [
        (
            json!({"action":"click","locator":"#a"}),
            json!(["focus:a@a", "focusin:a@a", "click:a@a"]),
        ),
        // Focus stays, so nothing tells of it.
        (
            json!({"action":"click","locator":"#a"}),
            json!(["click:a@a"]),
        ),
        (json!({"action":"hover","locator":"#b"}), json!([])),
        (
            json!({"action":"type","locator":"#b","text":"x"}),
            json!([
                "blur:a@body",
                "focusout:a@body",
                "focus:b@b",
                "focusin:b@b",
                "input:b@b",
                "change:b@b"
            ]),
        ),
        // The control around the target takes focus.
        (
            json!({"action":"click","locator":"#in"}),
            json!([
                "blur:b@body",
                "focusout:b@body",
                "focus:c@c",
                "focusin:c@c",
                "click:in@c"
            ]),
        ),
        (
            json!({"action":"click","locator":"#p"}),
            json!(["blur:c@body", "focusout:c@body", "click:p@body"]),
        ),
        (
            json!({"action":"click","locator":"#p"}),
            json!(["click:p@body"]),
        ),
    ] {
        turns(&mut e, &["log.length = 0"]);
        let r = act(&mut e, args.clone());
        assert_eq!(r["value"], true, "{r}");
        assert_eq!(turns(&mut e, &["return log"]), seen, "{args}");
    }
    act(&mut e, json!({"action":"click","locator":"#b"}));
    assert_replays(&mut e, "[document.activeElement.id, log]");
    // An element that leaves takes focus with it, and gets none back by returning.
    let gone = "const b = document.getElementById('b'); b.remove(); const at = document.activeElement.localName;
        document.body.append(b); return [at, document.activeElement.localName]";
    assert_eq!(turns(&mut e, &[gone]), json!(["body", "body"]));
}

#[test]
fn a_page_can_redirect_focus_and_hears_where_it_goes() {
    let mut e = page_with("<input id=a><input id=b><input id=c value=old>");
    turns(
        &mut e,
        &[
            EVENTS,
            "const el = id => document.getElementById(id);
             el('a').addEventListener('blur', e => { log.push('to ' + e.relatedTarget?.id); el('c').focus() }, {once:true});
             el('c').addEventListener('focus', e => { log.push('from ' + e.relatedTarget?.id); e.target.value = '' })",
        ],
    );
    act(&mut e, json!({"action":"click","locator":"#a"}));
    turns(&mut e, &["log.length = 0"]);
    act(&mut e, json!({"action":"click","locator":"#b"}));
    assert_eq!(
        turns(&mut e, &["return log"]),
        json!([
            "blur:a@body",
            "to b",
            "focus:c@c",
            "from undefined",
            "focusin:c@c",
            "focusout:a@c",
            "click:b@c"
        ])
    );
    // Typing adds to what the field holds once focus is there.
    turns(&mut e, &["document.getElementById('c').value = 'hint'"]);
    act(&mut e, json!({"action":"click","locator":"#a"}));
    act(&mut e, json!({"action":"type","locator":"#c","text":"new"}));
    assert_eq!(
        turns(&mut e, &["return document.getElementById('c').value"]),
        "new"
    );
    assert_replays(
        &mut e,
        "[document.activeElement.id, document.getElementById('c').value, log]",
    );
}

#[test]
fn a_radio_checked_by_script_takes_the_choice_from_its_group() {
    let mut e = page_with(
        "<input id=r1 type=radio name=g checked><input id=r2 type=RADIO name=g><input id=o type=radio name=other checked>\
         <input id=c type=checkbox name=g checked><form><input id=r3 type=radio name=g checked></form>",
    );
    let read = "return ['r1','r2','o','c','r3'].map(id => document.getElementById(id).checked)";
    turns(&mut e, &["document.getElementById('r2').checked = true"]);
    assert_eq!(
        turns(&mut e, &[read]),
        json!([false, true, true, true, true])
    );
    assert_eq!(node(&mut e, "#r1")["state"], json!({"checked":false}));
    assert_eq!(node(&mut e, "#r2")["state"], json!({"checked":true}));
    // Unchecking one gives the choice to no other.
    turns(&mut e, &["document.getElementById('r2').checked = false"]);
    assert_eq!(
        turns(&mut e, &[read]),
        json!([false, false, true, true, true])
    );
    // A page object named like a DOM member decides nothing.
    turns(
        &mut e,
        &["const r = document.getElementById('r1'); r.closest = () => null; r.checked = true"],
    );
    assert_eq!(
        turns(&mut e, &[read]),
        json!([true, false, true, true, true])
    );
}

#[test]
fn a_result_that_is_there_already_cannot_verify_an_action() {
    let mut e = page_with("<button id=b>Go</button><p>Saved</p>");
    turns(&mut e, &[HITS]);
    let url = e.call("preview_status", &json!({}))["url"].clone();
    for expect in [
        json!({"condition":"text","value":"Saved"}),
        json!({"condition":"selector","value":"#b"}),
        json!({"condition":"url","value":url}),
    ] {
        let r = e.call(
            "preview_act",
            &json!({"action":"click","locator":"#b","expect":expect}),
        );
        assert_eq!(
            (&r["code"], &r["outcome"]),
            (&json!("operation_failed"), &json!("rejected")),
            "{expect}: {r}"
        );
        assert_eq!(
            turns(&mut e, &["return window.hit ?? null"]),
            Value::Null,
            "{expect}"
        );
    }
    // A quiet network is how a page looks before most actions. It is waited for, not compared.
    let idle = json!({"action":"click","locator":"#b","expect":{"condition":"network_idle"}});
    assert_eq!(e.call("preview_act", &idle)["outcome"], "verified");
}

#[test]
fn a_target_that_focus_gave_to_another_item_is_not_clicked() {
    let page = "<input id=a><button id=b>Archive A</button>";
    let relabel = "document.getElementById('b').addEventListener('focus', e => { e.target.textContent = 'Archive B' })";
    let hit = |e: &mut EngineState| turns(e, &["return window.hit ?? null"]);
    let mut e = page_with(page);
    turns(&mut e, &[HITS, relabel]);
    let seen = e.call("scene_query", &json!({"compact":true}))["sceneId"].clone();
    let click = json!({"action":"click","locator":"scene-node=#b","sceneId":seen});
    // The caller named what it saw. Focus changed what the button says before the click was sent.
    let r = e.call("preview_act", &click);
    assert_eq!(
        (&r["code"], &r["outcome"]),
        (&json!("stale_target"), &json!("failed")),
        "{r}"
    );
    assert_eq!(r["error"], "Target has changed since that observation");
    assert_eq!(hit(&mut e), Value::Null);
    assert_replays(&mut e, "[document.activeElement.id, window.hit ?? null]");
    // Its state may change with focus, as when a menu button opens. That is still the target.
    let mut e = page_with("<button id=b aria-expanded=false>Menu</button>");
    turns(&mut e, &[HITS, "document.getElementById('b').addEventListener('focus', e => e.target.setAttribute('aria-expanded', 'true'))"]);
    let seen = e.call("scene_query", &json!({"compact":true}))["sceneId"].clone();
    let r = e.call(
        "preview_act",
        &json!({"action":"click","locator":"scene-node=#b","sceneId":seen}),
    );
    assert_eq!(r["outcome"], "dispatched", "{r}");
    // A locator alone names whatever is there when the click is sent.
    let mut e = page_with(page);
    turns(&mut e, &[HITS, relabel]);
    let r = e.call("preview_act", &json!({"action":"click","locator":"#b"}));
    assert_eq!(r["outcome"], "dispatched", "{r}");
    assert_eq!(hit(&mut e), "Archive B");
}

#[test]
fn a_target_lost_to_a_focus_handler_is_not_clicked() {
    let swap = "document.getElementById('b').replaceWith(Object.assign(document.createElement('button'), {id:'b', textContent:'Go'}))";
    for (on, change, code) in [
        ("focus:b", swap.to_owned(), "stale_target"),
        ("blur:a", swap.to_owned(), "stale_target"),
        (
            "focusout:a",
            "document.getElementById('b').remove()".into(),
            "stale_target",
        ),
        // A framework often renders in a microtask after the handler.
        (
            "focus:b",
            format!("Promise.resolve().then(() => {{ {swap} }})"),
            "stale_target",
        ),
        (
            "focus:b",
            "document.getElementById('b').disabled = true".into(),
            "operation_failed",
        ),
    ] {
        for args in [
            json!({"action":"click","locator":"#b"}),
            json!({"action":"click","locator":"scene-node=#b","expect":{"condition":"selector","value":"#done"}}),
        ] {
            let mut e = page_with("<input id=a><button id=b>Go</button>");
            act(&mut e, json!({"action":"click","locator":"#a"}));
            let (kind, id) = on.split_once(':').unwrap();
            let arm = format!(
                "document.getElementById('{id}').addEventListener('{kind}', () => {{ {change} }})"
            );
            turns(&mut e, &[HITS, &arm, "window.hit = null"]);
            let before = last_step(&mut e);
            let r = act(&mut e, args.clone());
            assert_eq!(r["code"], code, "{on} {change}: {r}");
            assert_eq!(r["outcome"], "failed", "{on} {change}: {r}");
            assert!(r["value"].is_null(), "{r}");
            assert_eq!(kinds(&mut e, before), ["click"]);
            assert_eq!(turns(&mut e, &["return window.hit"]), Value::Null);
            assert_replays(
                &mut e,
                "[document.activeElement.id, document.body.outerHTML]",
            );
        }
    }
    // A target that only moved is still the target.
    let mut e = page_with("<div id=d></div><button id=b>Go</button>");
    let arm = "document.getElementById('b').addEventListener('focusin', e => document.getElementById('d').append(e.target))";
    turns(&mut e, &[HITS, arm]);
    let r = act(&mut e, json!({"action":"click","locator":"#b"}));
    assert_eq!(r["outcome"], "dispatched", "{r}");
    assert_eq!(turns(&mut e, &["return window.hit"]), "Go");
}

/// Which of these are checked: as a script reads them, then as their rows say.
fn checks(e: &mut EngineState, ids: &[&str]) -> Vec<bool> {
    let mut found = Vec::new();
    for id in ids {
        let read = format!("return document.getElementById('{id}').checked");
        let on = turns(e, &[&read]).as_bool().unwrap();
        let row = node(e, &format!("#{id}"));
        assert_eq!(row["state"], json!({"checked":on}), "{id}");
        found.push(on);
    }
    found
}

/// Click, and return what the page heard besides focus.
fn heard(e: &mut EngineState, selector: &str) -> Value {
    turns(e, &["window.log = []"]);
    let r = act(e, json!({"action":"click","locator":selector}));
    assert_eq!(r["outcome"], "dispatched", "{selector}: {r}");
    turns(e, &["return log"])
}

const CHOICES: &str = "for (const type of ['click', 'input', 'change']) \
    document.addEventListener(type, e => { log.push(type + ':' + e.target.id + (e.target.checked ? '+' : '')) })";

#[test]
fn a_click_checks_a_checkbox_unless_the_page_prevents_it() {
    let mut e = page_with(
        "<input id=c type=checkbox><input id=odd type=checkbox><input id=no type=checkbox checked>\
         <input id=gone type=checkbox><fieldset disabled><input id=off type=checkbox></fieldset>",
    );
    turns(
        &mut e,
        &[
            CHOICES,
            "const el = id => document.getElementById(id);
             Object.defineProperty(el('odd'), 'checked', {get: () => false, set() {}});
             el('odd').preventDefault = () => { throw Error('not yours') };
             el('odd').dispatchEvent = () => false;
             el('no').addEventListener('click', e => { log.push('saw ' + e.target.checked); e.preventDefault() });
             el('gone').addEventListener('click', e => e.target.remove())",
        ],
    );
    // The page sees the new state while it hears the click, as in a browser.
    assert_eq!(
        heard(&mut e, "#c"),
        json!(["click:c+", "input:c+", "change:c+"])
    );
    assert_eq!(checks(&mut e, &["c"]), [true]);
    assert_eq!(
        heard(&mut e, "#c"),
        json!(["click:c", "input:c", "change:c"])
    );
    assert_eq!(checks(&mut e, &["c"]), [false]);
    // The page can fool its own script, not the engine.
    assert_eq!(
        heard(&mut e, "#odd"),
        json!(["click:odd", "input:odd", "change:odd"])
    );
    assert_eq!(node(&mut e, "#odd")["state"], json!({"checked":true}));
    assert_eq!(heard(&mut e, "#no"), json!(["saw false", "click:no"]));
    assert_eq!(checks(&mut e, &["no"]), [true]);
    // It left the page while it heard the click, so there is no change to tell of.
    assert_eq!(heard(&mut e, "#gone"), json!(["click:gone+"]));
    let r = act(&mut e, json!({"action":"click","locator":"#off"}));
    assert_eq!(r["outcome"], "rejected", "{r}");
    assert_eq!(checks(&mut e, &["off"]), [false]);
    heard(&mut e, "#c");
    assert_replays(
        &mut e,
        "[[...document.querySelectorAll('input')].map(n => n.checked), document.activeElement.id]",
    );
}

#[test]
fn a_click_moves_a_radio_choice_within_its_group() {
    let radio = |id: &str, more: &str| format!("<input type=radio id={id} {more}>");
    let page = [
        radio("a1", "name=g checked"),
        radio("a2", "name=g"),
        radio("other", "name=h checked"),
        radio("n1", "checked"),
        radio("n2", ""),
        "<form id=f>".into(),
        radio("f1", "name=g checked"),
        radio("f2", "name=g"),
        "</form><form>".into(),
        radio("k1", "name=g checked"),
        "</form>".into(),
        // Outside the form it belongs to.
        radio("f3", "name=g form=f"),
    ]
    .concat();
    let ids = ["a1", "a2", "other", "n1", "n2", "f1", "f2", "k1", "f3"];
    let mut e = page_with(&page);
    turns(&mut e, &[CHOICES, "window.log = []"]);
    let mut on = vec!["a1", "other", "n1", "f1", "k1"];
    for (click, off) in [
        ("a2", Some("a1")),
        ("a2", None),
        ("n2", None),
        ("f3", Some("f1")),
        ("f2", Some("f3")),
        ("a1", Some("a2")),
    ] {
        let was = on.contains(&click);
        let seen = heard(&mut e, &format!("#{click}"));
        if was {
            assert_eq!(seen, json!([format!("click:{click}+")]));
        } else {
            let all = ["click", "input", "change"].map(|t| format!("{t}:{click}+"));
            assert_eq!(seen, json!(all));
            on.push(click);
        }
        on.retain(|id| Some(*id) != off);
        let expected: Vec<_> = ids.iter().map(|id| on.contains(id)).collect();
        assert_eq!(checks(&mut e, &ids), expected, "{click}");
    }
    assert_replays(
        &mut e,
        "[[...document.querySelectorAll('input')].map(n => n.checked), document.activeElement.id]",
    );
}

#[test]
fn a_prevented_radio_click_gives_the_choice_back() {
    let mut e = page_with("<input type=radio name=g id=a checked><input type=radio name=g id=b>");
    turns(&mut e, &[CHOICES, "document.getElementById('b').addEventListener('click', e => { log.push(document.getElementById('a').checked); e.preventDefault() })"]);
    assert_eq!(heard(&mut e, "#b"), json!([false, "click:b+"]));
    assert_eq!(checks(&mut e, &["a", "b"]), [true, false]);
    assert_replays(&mut e, "document.getElementById('a').checked");
}

#[test]
fn a_large_group_gives_way_to_one_choice() {
    let many = "<input type=radio name=g checked hidden>".repeat(300);
    let mut e = page_with(&format!("<input type=radio name=g id=a>{many}"));
    for _ in 0..2 {
        let r = act(&mut e, json!({"action":"click","locator":"#a"}));
        assert_eq!(r["outcome"], "dispatched", "{r}");
        assert_eq!(checks(&mut e, &["a"]), [true]);
        let left = "return document.querySelectorAll('[checked]').length";
        assert_eq!(turns(&mut e, &[left]), 1);
    }
}

#[test]
fn a_click_on_a_label_clicks_its_control_once() {
    let mut e = page_with(
        "<label id=l for=c>Agree</label><input id=c type=checkbox>\
         <label id=w><b id=t>Wrapped</b> <input id=d type=checkbox> <a id=link href='#x'>Terms</a></label>\
         <label id=h>Hidden <input id=hc type=checkbox style='display:none'></label>\
         <label id=o for=off>Off</label><input id=off type=checkbox disabled>\
         <label id=n for=name>Name</label><input id=name>\
         <label id=no for=c>Prevented</label>\
         <label id=self for=self>Self</label><label id=two for=self>Two</label><label id=lost for=none>Lost</label>\
         <p id=near>Near</p>",
    );
    turns(
        &mut e,
        &[
            CHOICES,
            "document.getElementById('no').addEventListener('click', e => e.preventDefault());
             const make = (tag, id, ...inside) => { const n = document.createElement(tag); n.id = id; n.append(...inside); return n };
             const box = make('input', 'deep'); box.type = 'checkbox';
             document.body.append(make('label', 'outer', 'Outer ', make('label', 'inner', 'Inner '), box))",
        ],
    );
    let toggled = |label: &str, id: &str| {
        json!([
            format!("click:{label}"),
            format!("click:{id}+"),
            format!("input:{id}+"),
            format!("change:{id}+")
        ])
    };
    assert_eq!(heard(&mut e, "#l"), toggled("l", "c"));
    assert_eq!(checks(&mut e, &["c"]), [true]);
    // The click on the control passes the label on its way up, and is not followed again.
    assert_eq!(heard(&mut e, "#t"), toggled("t", "d"));
    assert_eq!(checks(&mut e, &["d"]), [true]);
    assert_eq!(
        heard(&mut e, "#d"),
        json!(["click:d", "input:d", "change:d"])
    );
    assert_eq!(heard(&mut e, "#h"), toggled("h", "hc"));
    assert_eq!(heard(&mut e, "#outer"), toggled("outer", "deep"));
    assert_eq!(heard(&mut e, "#n"), json!(["click:n", "click:name"]));
    let at = "return document.activeElement.id";
    assert_eq!(turns(&mut e, &[at]), "name");
    // A link in a label is its own target. The rest have no control to click, or may not.
    for id in ["link", "o", "no", "self", "two", "lost", "inner", "near"] {
        assert_eq!(
            heard(&mut e, &format!("#{id}")),
            json!([format!("click:{id}")])
        );
    }
    assert_eq!(
        checks(&mut e, &["c", "d", "off", "deep"]),
        [true, false, false, true]
    );
    heard(&mut e, "#l");
    assert_replays(
        &mut e,
        "[[...document.querySelectorAll('input')].map(n => n.checked), document.activeElement.id]",
    );
}

#[test]
fn a_negated_condition_holds_once_the_thing_has_gone() {
    let page = "<button id=b>Go</button><p id=s>Busy</p>";
    let clear =
        "document.getElementById('b').onclick = () => document.getElementById('s').remove()";
    for condition in [
        json!({"condition":"text","value":"Busy","not":true}),
        json!({"condition":"selector","value":"#s","not":true}),
    ] {
        let mut e = page_with(page);
        turns(&mut e, &[HITS, clear]);
        assert_eq!(e.call("preview_wait_for", &condition)["code"], "timeout");
        let click = json!({"action":"click","locator":"#b","expect":condition});
        let r = act(&mut e, click.clone());
        assert_eq!(r["outcome"], "verified", "{r}");
        assert_eq!(e.call("preview_wait_for", &condition)["value"], true);
        // It is gone already, so its absence would say nothing about another click.
        let step = last_step(&mut e);
        let r = act(&mut e, click);
        assert_eq!(
            (&r["code"], &r["outcome"]),
            (&json!("operation_failed"), &json!("rejected")),
            "{r}"
        );
        assert_eq!(last_step(&mut e), step);
    }
    let mut e = page_with(page);
    for (value, code) in [("about:", json!("timeout")), ("nowhere", Value::Null)] {
        let wait = json!({"condition":"url","value":value,"not":true});
        assert_eq!(e.call("preview_wait_for", &wait)["code"], code, "{value}");
    }
}

#[test]
fn a_condition_that_cannot_be_read_is_refused_and_nothing_is_sent() {
    let mut e = page_with("<button id=b>Go</button>");
    let step = last_step(&mut e);
    let long = "a".repeat(1 << 20);
    let deep = ":is(".repeat(500);
    let mut odd = vec![json!({"condition":"network_idle","not":true})];
    for value in ["a:hover", "#b, a:hover", "b[", " ", &long, &deep] {
        for not in [false, true] {
            odd.push(json!({"condition":"selector","value":value,"not":not}));
        }
    }
    for condition in odd {
        let wait = e.call("preview_wait_for", &condition);
        assert_eq!(wait["code"], "invalid_arguments", "{wait}");
        let r = act(
            &mut e,
            json!({"action":"click","locator":"#b","expect":condition}),
        );
        assert_eq!(
            (&r["code"], &r["outcome"]),
            (&json!("invalid_arguments"), &json!("rejected")),
            "{r}"
        );
        if condition["condition"] == "selector" {
            assert_eq!(wait["error"], "Unsupported selector");
            assert_eq!(r["error"], "Unsupported selector");
        }
    }
    assert_eq!(last_step(&mut e), step);
}

#[test]
fn a_role_and_a_name_find_one_row() {
    let mut e = page_with(
        "<h1>Save</h1><button id=a>Save as</button><button id=b> Save\n</button><button id=gone hidden>Save</button>\
         <input id=i placeholder=Email><button id=c>Twin</button><button id=d>Twin</button><button id=off disabled>Off</button>",
    );
    turns(&mut e, &[HITS]);
    let named = |role, name| json!({"action":"click","target":{"role":role,"name":name}});
    let r = act(&mut e, named("button", "Save"));
    assert_eq!(r["outcome"], "dispatched", "{r}");
    assert_eq!(r["target"]["nodeKey"], "#b");
    let mut typed = named("textbox", "Email");
    typed["action"] = json!("type");
    typed["text"] = json!("x");
    assert_eq!(act(&mut e, typed)["target"]["nodeKey"], "#i");
    turns(&mut e, &["window.hit = null"]);
    let step = last_step(&mut e);
    for (role, name, code) in [
        ("button", "Twin", "ambiguous_target"),
        ("button", "save", "operation_failed"),
        ("button", "Sav", "operation_failed"),
        ("link", "Save", "operation_failed"),
        ("button", "Off", "operation_failed"),
    ] {
        let r = act(&mut e, named(role, name));
        assert_eq!(
            (&r["code"], &r["outcome"]),
            (&json!(code), &json!("rejected")),
            "{role} {name}: {r}"
        );
    }
    assert_eq!(last_step(&mut e), step);
    assert_eq!(turns(&mut e, &["return window.hit"]), Value::Null);
}

#[test]
fn a_named_target_is_brought_into_view_and_can_be_covered() {
    let mut e = page_with("<div style='height:3000px'></div><button id=b>Low</button>");
    let low = json!({"action":"click","target":{"role":"button","name":"Low"}});
    let r = act(&mut e, low);
    assert_eq!(
        (&r["outcome"], &r["scrolled"]),
        (&json!("dispatched"), &json!(1)),
        "{r}"
    );
    let show = json!({"action":"scroll","target":{"role":"button","name":"Low"}});
    assert_eq!(act(&mut e, show)["target"]["nodeKey"], "#b");
    let mut e = page_with(
        "<button id=b>Under</button><div style='position:fixed;inset:0;background:#fff'></div>",
    );
    let under = json!({"action":"click","target":{"role":"button","name":"Under"}});
    assert_eq!(act(&mut e, under)["code"], "occluded_target");
}

#[test]
fn a_named_target_that_focus_renames_is_not_clicked() {
    let click = json!({"action":"click","target":{"role":"button","name":"Save"}});
    for (change, clicked) in [
        ("b.textContent = 'Delete'", false),
        ("b.textContent = 'Delete'; c.textContent = 'Save'", false),
        ("b.remove(); c.textContent = 'Save'", false),
        ("c.textContent = 'Save'", true),
    ] {
        let mut e = page_with("<button id=b>Save</button><button id=c>Other</button>");
        let listen = format!("const b = document.getElementById('b'), c = document.getElementById('c'); b.addEventListener('focus', () => {{ {change} }})");
        turns(&mut e, &[HITS, &listen]);
        let r = act(&mut e, click.clone());
        let hit = turns(&mut e, &["return window.hit ?? null"]);
        if clicked {
            assert_eq!(r["target"]["nodeKey"], "#b", "{r}");
            assert_eq!(hit, "Save");
        } else {
            assert_eq!(
                (&r["code"], &r["outcome"]),
                (&json!("stale_target"), &json!("failed")),
                "{change}: {r}"
            );
            assert_eq!(hit, Value::Null, "{change}");
        }
        assert_replays(&mut e, "[document.activeElement.id, window.hit ?? null]");
    }
}

#[test]
fn an_observation_can_hold_one_part_of_the_page() {
    let mut e = page_with(
        "<h1>Top</h1><ul id=u><li>One <button id=b>Go</button></li><li hidden>Two</li></ul><p class=n>A</p><p class=n>B</p>",
    );
    let whole = e.call("scene_query", &json!({"compact":true}));
    let query = |e: &mut EngineState, args: Value| e.call("scene_query", &args);
    let rows = whole["nodes"].as_array().unwrap();
    let at = rows.iter().position(|n| n["tag"] == "ul").unwrap();
    let want = &rows[at..at + 3];
    for within in ["#u", "scene-node=#u"] {
        let part = query(&mut e, json!({"compact":true,"within":within}));
        assert_eq!(part["nodes"], json!(want), "{within}");
        assert_eq!(part["truncated"], false);
        assert_eq!(part["sceneId"], whole["sceneId"]);
        let full = query(&mut e, json!({"within":within}));
        let nodes = full["nodes"].as_array().unwrap();
        assert_eq!(nodes.len(), 3);
        assert_eq!(nodes[0]["parent"], -1);
        assert_eq!(nodes[1]["parent"], nodes[0]["id"]);
        assert_eq!(nodes[2]["parent"], nodes[1]["id"]);
    }
    for compact in [true, false] {
        for (limit, cut) in [(2, true), (3, false)] {
            let args = json!({"compact":compact,"within":"#u","maxNodes":limit});
            assert_eq!(query(&mut e, args)["truncated"], cut, "{compact} {limit}");
        }
        for (limit, cut) in [(1, true), (500, false)] {
            let args = json!({"compact":compact,"maxNodes":limit});
            assert_eq!(query(&mut e, args)["truncated"], cut, "{compact} {limit}");
        }
    }
    // A part that is not shown has no rows.
    let hidden = query(&mut e, json!({"compact":true,"within":"li[hidden]"}));
    assert_eq!(
        (&hidden["nodes"], &hidden["truncated"]),
        (&json!([]), &json!(false))
    );
    let click = json!({"action":"click","locator":"scene-node=#b","sceneId":whole["sceneId"]});
    assert_eq!(act(&mut e, click)["value"], true);
    for (args, code) in [
        (json!({"within":"#none"}), "operation_failed"),
        (json!({"within":"scene-node=#none"}), "stale_target"),
        (json!({"within":".n"}), "ambiguous_target"),
        (json!({"within":"a:hover"}), "invalid_arguments"),
        (
            json!({"within":"#u","sinceSceneId":whole["sceneId"]}),
            "invalid_arguments",
        ),
    ] {
        let r = query(&mut e, args.clone());
        assert_eq!(r["code"], code, "{args}: {r}");
    }
}

#[test]
fn a_long_chain_of_steps_is_answered_at_once() {
    let mut e = page_with(&format!(
        "{}<b>x</b>{}",
        "<div>".repeat(40),
        "</div>".repeat(40)
    ));
    let start = Instant::now();
    for chain in [
        "i ".to_owned() + &"div ".repeat(14) + "b",
        ":is(".repeat(11) + "i" + &" div)".repeat(11) + " b",
    ] {
        let r = act(&mut e, json!({"action":"click","locator":chain}));
        assert_eq!(r["code"], "operation_failed", "{r}");
        let gone = json!({"condition":"selector","value":chain,"not":true});
        assert_eq!(e.call("preview_wait_for", &gone)["value"], true);
        let seen = e.call("scene_query", &json!({"selector":chain}));
        assert_eq!(seen["nodes"], json!([]), "{seen}");
        let part = e.call("scene_query", &json!({"within":chain}));
        assert_eq!(part["code"], "operation_failed", "{part}");
    }
    assert!(
        start.elapsed() < Duration::from_secs(2),
        "{:?}",
        start.elapsed()
    );
}

#[test]
fn half_a_surrogate_pair_is_shown_as_a_browser_shows_it() {
    let mut e = page_with("<p id=p></p>");
    let write = "const p = document.getElementById('p'); p.textContent = 'a\\ud83d'; p.title = '\\\\ud83d \\ude00 \\ud83d\\ude00'; console.log('\\udead'); return '\\ud83db'";
    assert_eq!(turns(&mut e, &[write]), "\u{fffd}b");
    assert_eq!(
        turns(
            &mut e,
            &["const p = document.getElementById('p'); return [p.textContent, p.title]"]
        ),
        json!(["a\u{fffd}", "\\ud83d \u{fffd} \u{1f600}"])
    );
    let r = e.call("scene_query", &json!({"selector":"#p"}));
    assert_eq!(r["nodes"][0]["name"], "a\u{fffd}", "{r}");
}
