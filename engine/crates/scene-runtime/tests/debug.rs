use scene_runtime::EngineState;
use serde_json::{json, Value};

fn call(e: &mut EngineState, name: &str, args: Value) -> Value {
    let reply = e.call(name, &args);
    assert!(reply.get("error").is_none(), "{name}: {reply}");
    reply
}

fn manual() -> EngineState {
    let mut e = EngineState::new();
    call(
        &mut e,
        "preview_open",
        json!({"url":"about:blank","clock":"manual"}),
    );
    e
}

#[test]
fn timeline_records_invisible_operations_without_exposing_source_or_typed_values() {
    let mut e = manual();
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"document.body.innerHTML='<input id=p type=password>'"}),
    );
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"globalThis.privateData=12345"}),
    );
    call(
        &mut e,
        "preview_act",
        json!({"action":"type","locator":"#p","text":"sensitive"}),
    );
    call(&mut e, "clock_step", json!({"mode":"manual","frames":2}));
    let timeline = call(&mut e, "scene_timeline", json!({}));
    assert_eq!(timeline["step"], 5);
    assert_eq!(timeline["lastStep"], 5);
    let entries = timeline["entries"].as_array().unwrap();
    assert_eq!(entries.len(), 6);
    assert_eq!(entries[0]["kind"], "load");
    assert_eq!(entries[1]["frameSeq"], entries[2]["frameSeq"]);
    assert_eq!(entries[3]["kind"], "type");
    assert_eq!(entries[5]["kind"], "clock");
    assert!(!timeline.to_string().contains("privateData"));
    assert!(!timeline.to_string().contains("sensitive"));
    assert_eq!(
        call(&mut e, "scene_timeline", json!({"offset":2,"limit":2}))["entries"],
        json!([entries[2], entries[3]])
    );
}

#[test]
fn seek_restores_inputs_timers_and_future_without_overwriting_the_source() {
    let mut e = manual();
    let code = r#"document.body.innerHTML='<button id="go">Go</button><input id="text">';
        globalThis.clicks=0;
        document.querySelector('#go').onclick=()=>{clicks++;
          setTimeout(()=>document.querySelector('#go').textContent='done '+clicks,25)}"#;
    call(&mut e, "preview_evaluate", json!({"expression":code}));
    call(
        &mut e,
        "preview_act",
        json!({"action":"type","locator":"#text","text":"hello"}),
    );
    call(
        &mut e,
        "preview_act",
        json!({"action":"click","locator":"#go"}),
    );
    let before = call(&mut e, "scene_query", json!({}));
    call(&mut e, "clock_step", json!({"mode":"manual","deltaMs":25}));
    let after = call(&mut e, "scene_query", json!({}));
    assert_ne!(before["contentHash"], after["contentHash"]);
    let rewind = call(&mut e, "scene_seek", json!({"step":3}));
    assert_eq!(rewind["clockMs"], json!(0.0));
    assert_eq!(rewind["lastStep"], 4);
    assert_eq!(
        call(&mut e, "scene_query", json!({}))["contentHash"],
        before["contentHash"]
    );
    assert_eq!(
        e.call("clock_step", &json!({"mode":"manual","deltaMs":1}))["code"],
        "history_read_only"
    );
    assert_eq!(
        e.call("preview_evaluate", &json!({"expression":"clicks=4"}))["code"],
        "history_read_only"
    );
    call(&mut e, "tab_fork", json!({"newTabId":"try"}));
    call(
        &mut e,
        "clock_step",
        json!({"tabId":"try","mode":"manual","deltaMs":25}),
    );
    assert_eq!(
        call(&mut e, "scene_query", json!({"tabId":"try"}))["contentHash"],
        after["contentHash"]
    );
    call(&mut e, "tab_fork", json!({"step":1,"newTabId":"early"}));
    assert_eq!(
        call(
            &mut e,
            "preview_evaluate",
            json!({"tabId":"early","expression":"[clicks,document.querySelector('#text').value]"})
        )["value"],
        json!([0, ""])
    );
    assert!(call(
        &mut e,
        "scene_diff",
        json!({"fromSceneId":rewind["sceneId"],"toSceneId":after["sceneId"]})
    )["changed"]
        .as_bool()
        .unwrap());
    call(&mut e, "scene_seek", json!({"step":0}));
    assert_eq!(
        call(&mut e, "scene_query", json!({"selector":"button"}))["nodes"],
        json!([])
    );
    call(&mut e, "scene_seek", json!({"step":4}));
    assert_eq!(
        call(
            &mut e,
            "preview_evaluate",
            json!({"expression":"[clicks,document.querySelector('#text').value]"})
        )["value"],
        json!([1, "hello"])
    );
}

#[test]
fn seek_is_atomic_and_recoverable_across_bad_requests_and_expired_frames() {
    let mut e = manual();
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"globalThis.n=3;document.title='safe'"}),
    );
    let id = call(&mut e, "scene_timeline", json!({}))["timelineId"].clone();
    call(&mut e, "clock_step", json!({"mode":"manual","frames":140}));
    let current = call(&mut e, "scene_query", json!({}));
    for bad in [
        json!({}),
        json!({"step":142}),
        json!({"step":-1}),
        json!({"step":false}),
        json!({"step":2.5}),
        json!({"step":null}),
    ] {
        assert_eq!(e.call("scene_seek", &bad)["code"], "invalid_arguments");
        assert_eq!(current, call(&mut e, "scene_query", json!({})));
    }
    let first = call(&mut e, "scene_seek", json!({"step":1,"timelineId":id}));
    assert_eq!(first["title"], "safe");
    call(&mut e, "scene_seek", json!({"step":141}));
    assert_eq!(
        e.call(
            "preview_evaluate",
            &json!({"expression":"n=99;throw Error('bad')"})
        )["code"],
        "javascript"
    );
    assert_eq!(
        e.call("tab_fork", &json!({"newTabId":"x"}))["code"],
        "replay_failed"
    );
    assert_eq!(
        call(&mut e, "scene_seek", json!({"step":141}))["reloadRequired"],
        false
    );
    assert_eq!(
        call(&mut e, "preview_evaluate", json!({"expression":"n"}))["value"],
        3
    );
    call(&mut e, "preview_reload", json!({}));
    assert_eq!(
        e.call("scene_seek", &json!({"step":0,"timelineId":id}))["code"],
        "stale_timeline"
    );
    assert_eq!(call(&mut e, "scene_timeline", json!({}))["lastStep"], 0);
}

#[test]
fn generated_mixed_history_matches_every_saved_frame_and_branch() {
    let mut engine = manual();
    let mut seen = vec![call(&mut engine, "scene_query", json!({}))];
    let init = r#"document.body.innerHTML='<button id="go">Start</button><div style="height:1800px"></div>';
        globalThis.counter=0;
        document.querySelector('#go').onclick=()=>{counter++;document.querySelector('#go').textContent=String(counter)};
        setInterval(()=>document.title=String(Date.now()),40)"#;
    call(&mut engine, "preview_evaluate", json!({"expression":init}));
    seen.push(call(&mut engine, "scene_query", json!({})));
    for i in 0..32 {
        let (name, args) = match (i * 7) % 5 {
            0 => ("preview_act", json!({"action":"click","locator":"#go"})),
            1 => ("preview_resize", json!({"width":320+i*7,"height":600})),
            2 => ("clock_step", json!({"mode":"manual","deltaMs":i*3})),
            3 => ("preview_evaluate", json!({"expression":"counter+=2"})),
            _ => (
                "preview_act",
                json!({"action":"scroll","deltaY":if i%2==0 {1} else {-1}}),
            ),
        };
        call(&mut engine, name, args);
        seen.push(call(&mut engine, "scene_query", json!({})));
    }
    for i in 0..seen.len() {
        let n = i * 13 % seen.len();
        let at = call(&mut engine, "scene_seek", json!({"step":n}));
        let current = call(&mut engine, "scene_query", json!({}));
        assert_ne!(current["sceneId"], seen[n]["sceneId"]);
        for field in ["contentHash", "clockMs", "frameSeq", "viewport", "nodes"] {
            assert_eq!(current[field], seen[n][field], "step {n} {field}");
        }
        assert_eq!(at["lastStep"], seen.len() - 1);
        call(&mut engine, "tab_fork", json!({"newTabId":"variant"}));
        call(
            &mut engine,
            "preview_evaluate",
            json!({"tabId":"variant","expression":"document.title='different'"}),
        );
        assert_eq!(current, call(&mut engine, "scene_query", json!({})));
        call(&mut engine, "preview_close", json!({"tabId":"variant"}));
    }
}

#[test]
fn a_key_reaches_the_focused_control_and_history_repeats_it() {
    let mut e = manual();
    let page = r#"document.body.innerHTML='<div id=go role=button tabindex=0>Go</div><p id=log></p>';
        for (const t of ['focus','keydown','keyup','click']) document.querySelector('#go').addEventListener(t,
            e=>document.querySelector('#log').textContent+=t+(e.key?'['+e.key+']':'')+';')"#;
    call(&mut e, "preview_evaluate", json!({"expression":page}));
    let press = |key: &str| json!({"action":"press_key","locator":"#go","key":key});
    call(&mut e, "preview_act", press("Enter"));
    call(&mut e, "preview_act", press("Space"));
    let log = |e: &mut EngineState| {
        call(e, "scene_query", json!({"selector":"#log"}))["nodes"][0]["name"].clone()
    };
    let all = "focus;keydown[Enter];keyup[Enter];keydown[ ];keyup[ ];";
    assert_eq!(log(&mut e), all);
    let steps = call(&mut e, "scene_timeline", json!({}));
    assert_eq!(steps["entries"][2]["kind"], "press_key");
    assert!(!steps.to_string().contains("Enter"));
    call(&mut e, "scene_seek", json!({"step":2}));
    assert_eq!(log(&mut e), "focus;keydown[Enter];keyup[Enter];");
    call(&mut e, "scene_seek", json!({"step":3}));
    assert_eq!(log(&mut e), all);
    // A browser gives these a meaning of their own, or they go to no named control.
    for args in [
        press("Tab"),
        json!({"action":"press_key","locator":"#go","key":"Enter","modifiers":"Shift"}),
        json!({"action":"press_key","key":"Enter"}),
    ] {
        assert_eq!(
            e.call("preview_act", &args)["outcome"],
            "rejected",
            "{args}"
        );
    }
}

#[test]
fn live_history_does_not_tick_on_inspection_and_randomness_blocks_seek() {
    let mut e = EngineState::new();
    call(&mut e, "preview_open", json!({"url":"about:blank"}));
    let log = call(&mut e, "scene_timeline", json!({}));
    assert_eq!(log["canSeek"], false);
    assert_eq!(
        e.call("scene_seek", &json!({"step":0}))["code"],
        "unsupported_operation"
    );
    assert_eq!(log, call(&mut e, "scene_timeline", json!({})));
    let mut e = manual();
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"crypto.getRandomValues(new Uint8Array(1))"}),
    );
    assert_eq!(call(&mut e, "scene_timeline", json!({}))["canSeek"], false);
    for (name, args) in [
        ("scene_seek", json!({"step":0})),
        ("tab_fork", json!({"step":0,"newTabId":"x"})),
    ] {
        assert_eq!(e.call(name, &args)["code"], "replay_failed");
    }
}

#[test]
fn checker_selectors_count_hidden_siblings_and_follow_edits_and_rewinds() {
    let mut e = manual();
    let init = r#"document.body.innerHTML='<button hidden>First</button>text<b>Other</b><button>Second</button><button>Third</button>'"#;
    call(&mut e, "preview_evaluate", json!({"expression":init}));
    let labels = |e: &mut EngineState, formula: &str| {
        let selector = format!("html > body:nth-of-type(1) > button:nth-of-type({formula})");
        let found = call(e, "scene_query", json!({"selector":selector}));
        found["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .map(|n| n["name"].clone())
            .collect::<Vec<_>>()
    };
    for (formula, expected) in [
        ("even", "Second"),
        ("odd", "Third"),
        ("-n+2", "Second"),
        ("2n+3", "Third"),
    ] {
        assert_eq!(labels(&mut e, formula), [expected]);
    }
    assert!(labels(&mut e, "0").is_empty());
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"document.querySelector('button').remove()"}),
    );
    assert_eq!(labels(&mut e, "2"), ["Third"]);
    call(&mut e, "scene_seek", json!({"step":1}));
    assert_eq!(labels(&mut e, "2"), ["Second"]);
}

#[test]
fn debug_text_and_waits_follow_rendered_visibility_after_seek() {
    let mut e = manual();
    let code = r#"document.body.innerHTML='<style>.gone{display:none}section{display:flex;gap:20px}</style><section><span>Task</span><span>Today</span></section><p class=gone>Later</p><i style="visibility:hidden">Secret</i><input type=password value=private>'"#;
    call(&mut e, "preview_evaluate", json!({"expression":code}));
    assert_eq!(
        call(&mut e, "preview_snapshot", json!({}))["visibleText"],
        "Task Today"
    );
    let wait = json!({"condition":"text","value":"Later"});
    assert_eq!(e.call("preview_wait_for", &wait)["code"], "timeout");
    call(
        &mut e,
        "preview_evaluate",
        json!({"expression":"document.querySelector('p').removeAttribute('class')"}),
    );
    assert_eq!(
        call(&mut e, "preview_wait_for", wait.clone())["value"],
        true
    );
    call(&mut e, "scene_seek", json!({"step":1}));
    assert_eq!(e.call("preview_wait_for", &wait)["code"], "timeout");
}
