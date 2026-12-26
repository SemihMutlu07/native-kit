use scene_runtime::EngineState;
use serde_json::json;

#[test]
fn manual_motion_samples_exact_steps_and_detects_jump_reversal_and_intersection() {
    let mut e = EngineState::new();
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual"}),
    );
    let page = r#"document.body.innerHTML='<button id="dot" style="position:absolute;left:10px;top:8px;width:42px;height:28px">Go</button><button id="other" style="position:absolute;left:110px;top:8px;width:42px;height:28px">Stop</button>';
        const dot=document.querySelector('#dot');
        setTimeout(()=>dot.style.left='110px',50);
        setTimeout(()=>dot.style.left='60px',100);
        setTimeout(()=>dot.remove(),150)"#;
    e.call("preview_evaluate", &json!({"expression":page}));
    let before = e.call("scene_query", &json!({}));
    let log = e.call("scene_timeline", &json!({}));
    let args = json!({"selector":"#dot","frameCount":4,"fps":20,"jumpPx":75});
    let out = e.call("scene_motion", &args);
    let samples = out["samples"].as_array().unwrap_or_else(|| panic!("{out}"));
    assert_eq!(samples.len(), 4);
    for (i, x) in [10.0, 110.0, 60.0].iter().enumerate() {
        assert_eq!(samples[i]["clockMs"].as_f64(), Some(i as f64 * 50.0));
        assert_eq!(samples[i]["box"]["x"].as_f64(), Some(*x));
    }
    assert!(samples[3]["box"].is_null());
    let events = out["events"].as_array().unwrap();
    for (name, index) in [("jump", 1), ("overlap", 1), ("reversal", 2), ("removed", 3)] {
        assert!(
            events
                .iter()
                .any(|ev| ev["kind"] == name && ev["frame"] == index),
            "{name}: {out}"
        );
    }
    assert_eq!(out, e.call("scene_motion", &args));
    assert_eq!(before, e.call("scene_query", &json!({})));
    assert_eq!(log, e.call("scene_timeline", &json!({})));
}

#[test]
fn rejects_invalid_budgets_and_isolates_a_throwing_frame() {
    let mut e = EngineState::new();
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual"}),
    );
    for args in [
        json!({"selector":"#absent"}),
        json!({}),
        json!({"selector":"body","frameCount":0}),
        json!({"selector":"body","frameCount":601}),
        json!({"selector":"body","fps":121}),
        json!({"selector":"body","jumpPx":-1}),
    ] {
        assert!(e.call("scene_motion", &args)["error"].is_string());
    }
    e.call(
        "preview_evaluate",
        &json!({"expression":"setTimeout(()=>{throw Error('frame')},20)"}),
    );
    let before = e.call("scene_query", &json!({}));
    assert_eq!(
        e.call("scene_motion", &json!({"selector":"body","frameCount":3}))["code"],
        "javascript"
    );
    assert_eq!(before, e.call("scene_query", &json!({})));
    assert_eq!(
        e.call("preview_status", &json!({}))["reloadRequired"],
        false
    );
}

#[test]
fn unrelated_overlaps_do_not_exhaust_the_target_budget() {
    let mut e = EngineState::new();
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual"}),
    );
    let markup="<style>button{position:absolute;top:0;left:0;width:40px;height:40px}#target,#peer{left:180px}</style>".to_owned()
        +&"<button>Other</button>".repeat(40)+"<button id=peer>One</button><button id=target>Two</button>";
    e.call(
        "preview_evaluate",
        &json!({"expression":format!("document.body.innerHTML={}",json!(markup))}),
    );
    let out = e.call(
        "scene_motion",
        &json!({"selector":"#target","frameCount":1}),
    );
    assert_eq!(out["truncated"], false, "{out}");
    assert!(
        out["events"]
            .as_array()
            .unwrap()
            .iter()
            .any(|item| item["kind"] == "overlap" && item["detail"]["other"] == "#peer"),
        "{out}"
    );
}
