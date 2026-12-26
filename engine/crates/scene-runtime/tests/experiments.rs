use scene_runtime::EngineState;
use serde_json::{json, Value};

fn setup() -> EngineState {
    let mut engine = EngineState::new();
    engine.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual","width":320,"height":200}),
    );
    engine.call("preview_evaluate",&json!({"expression":"document.body.innerHTML='<style>body{margin:0}button{width:400px;height:30px}</style><button id=go>Pay</button>'"}));
    engine
}

#[test]
fn compares_in_order_without_hiding_controls_or_mutating_the_source() {
    let mut e = setup();
    let before = e.call("scene_query", &json!({}));
    let log = e.call("scene_timeline", &json!({}));
    let variants = vec![
        "#go{display:none}",
        "#go{width:300px}",
        "#go{width:310px}",
        "#go{width:600px}",
    ];
    let args = json!({"variants":variants,"checks":["clip"]});
    let out = e.call("scene_experiment", &args);
    assert_eq!(out["bestIndex"], 1, "{out}");
    assert_eq!(out["baseline"]["issues"], 1);
    assert_eq!(out["results"][0]["lostControls"], 1);
    assert_eq!(out["results"][1]["issues"], 0);
    assert_eq!(out["results"][3]["issues"], 1);
    assert_eq!(e.call("scene_experiment", &args), out);
    assert_eq!(e.call("scene_query", &json!({})), before);
    assert_eq!(e.call("scene_timeline", &json!({})), log);
    let f = e.call("tab_fork", &json!({"css":variants[1],"newTabId":"trial"}));
    assert_eq!(f["step"], 2, "{f}");
    let after = e.call("scene_query", &json!({"tabId":"trial","selector":"#go"}));
    assert_eq!(after["nodes"][0]["box"]["w"].as_f64(), Some(300.0));
    assert_eq!(out["results"][1]["contentHash"], after["contentHash"]);
    assert_eq!(e.call("scene_query", &json!({})), before);
    assert_eq!(
        e.call("scene_seek", &json!({"tabId":"trial","step":1}))["step"],
        1
    );
    assert_eq!(
        e.call("scene_seek", &json!({"tabId":"trial","step":2}))["step"],
        2
    );
}

#[test]
fn rejects_invalid_batches_and_never_promotes_a_tie() {
    let mut e = setup();
    let before = e.call("scene_query", &json!({}));
    for invalid in [
        Value::Null,
        json!([]),
        json!([""]),
        json!([1]),
        json!(vec!["a{}"; 33]),
        json!(["x".repeat(16385)]),
    ] {
        assert_eq!(
            e.call("scene_experiment", &json!({"variants":invalid}))["code"],
            "invalid_arguments"
        );
    }
    let args = json!({"variants":vec!["#absent{width:1px}";20]});
    let result = e.call("scene_experiment", &args);
    assert!(result["bestIndex"].is_null());
    assert_eq!(result["results"].as_array().unwrap().len(), 20);
    assert_eq!(e.call("scene_query", &json!({})), before);
}
