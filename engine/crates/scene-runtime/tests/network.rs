use scene_runtime::EngineState;
use serde_json::{json, Value};

fn eval(e: &mut EngineState, code: &str) -> Value {
    let result = e.call("preview_evaluate", &json!({"expression":code}));
    assert!(result.get("error").is_none(), "{result}");
    result["value"].clone()
}

#[test]
fn orders_responses_by_manual_time_and_replays_the_pending_queue() {
    let mut e = EngineState::new();
    let routes = json!([
        {"url":"/slow","delayMs":150,"body":"slow"},
        {"url":"/fast","delayMs":10,"status":503,"body":"fast"},
        {"url":"/fast","delayMs":25,"status":200,"body":"retry"}
    ]);
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual","backend":"scene","network":routes}),
    );
    eval(&mut e,"globalThis.log=[];for (const u of ['/slow','/fast','/fast']) fetch(u).then(async r=>log.push([await r.text(),r.status,r.ok,Date.now()]));");
    e.call("clock_step", &json!({"mode":"manual","deltaMs":10}));
    assert_eq!(eval(&mut e, "log"), json!([["fast", 503, false, 10]]));
    let point = e.call("scene_timeline", &json!({}))["step"].clone();
    assert_eq!(
        e.call("tab_fork", &json!({"newTabId":"other"}))["forkedFrom"],
        "default"
    );
    e.call(
        "clock_step",
        &json!({"tabId":"other","mode":"manual","deltaMs":140}),
    );
    let expected = json!([
        ["fast", 503, false, 10],
        ["retry", 200, true, 25],
        ["slow", 200, true, 150]
    ]);
    assert_eq!(
        e.call(
            "preview_evaluate",
            &json!({"tabId":"other","expression":"log"})
        )["value"],
        expected
    );
    assert_eq!(eval(&mut e, "log.length"), 1);
    e.call("clock_step", &json!({"mode":"manual","deltaMs":140}));
    assert_eq!(eval(&mut e, "log"), expected);
    assert_eq!(e.call("scene_seek", &json!({"step":point}))["step"], point);
    let trace = e.call("preview_trace", &json!({}));
    assert_eq!(
        trace["networkEntries"].as_array().unwrap().len(),
        4,
        "{trace}"
    );
    assert!(!trace.to_string().contains("retry"));
}

#[test]
fn aborts_rejects_unknown_routes_and_never_consumes_a_preaborted_request() {
    let mut e = EngineState::new();
    let routes = json!([
        {"url":"https://example.invalid/check","method":"POST","delayMs":250,"body":"ok"},
        {"url":"/offline","offline":true,"delayMs":15},
        {"url":"/empty","status":204}
    ]);
    e.call(
        "preview_open",
        &json!({"url":"about:blank","clock":"manual","backend":"scene","network":routes}),
    );
    eval(
        &mut e,
        r#"globalThis.log=[];const c=new AbortController();
        fetch('https://example.invalid/check',{method:'POST',signal:AbortSignal.abort()}).catch(e=>log.push('pre'+e.name));
        fetch('https://example.invalid/check',{method:'POST',signal:c.signal}).catch(e=>log.push(e.name));c.abort();
        fetch('/offline').catch(e=>log.push(e.name));
        fetch('/unknown').catch(e=>log.push(e.name));
        fetch('/empty').then(r=>log.push(r.status));"#,
    );
    e.call("clock_step", &json!({"mode":"manual","deltaMs":500}));
    assert_eq!(
        eval(&mut e, "log.sort()"),
        json!([204, "AbortError", "TypeError", "TypeError", "preAbortError"])
    );
    let trace = e.call("preview_trace", &json!({}));
    let rows = trace["networkEntries"].as_array().unwrap();
    assert_eq!(rows.iter().filter(|r| r["phase"] == "aborted").count(), 1);
    assert_eq!(rows.iter().filter(|r| r["phase"] == "complete").count(), 1);
}

#[test]
fn network_idle_follows_pending_fetches_and_the_quiet_window_across_seek_and_clear() {
    let mut e = EngineState::new();
    let options = json!({"url":"about:blank", "clock":"manual", "backend":"scene",
        "network":[{"url":"/slow","delayMs":600},{"url":"/offline","offline":true,"delayMs":5}]});
    e.call("preview_open", &options);
    let wait = json!({"condition":"network_idle"});
    assert_eq!(e.call("preview_wait_for", &wait)["value"], true);
    eval(&mut e, "fetch('/slow');fetch('/offline').catch(()=>{})");
    e.call("preview_trace", &json!({"clear":true}));
    for (n, delta) in [305, 295, 299, 1].into_iter().enumerate() {
        e.call("clock_step", &json!({"mode":"manual","deltaMs":delta}));
        let result = e.call("preview_wait_for", &wait);
        if n == 3 {
            assert_eq!(result["value"], true);
        } else {
            assert_eq!(result["code"], "timeout", "{n}: {result}");
        }
    }
    e.call("scene_seek", &json!({"step":2}));
    assert_eq!(e.call("preview_wait_for", &wait)["code"], "timeout");
    e.call("tab_fork", &json!({"newTabId":"other"}));
    e.call(
        "clock_step",
        &json!({"tabId":"other","mode":"manual","deltaMs":595}),
    );
    assert_eq!(
        e.call(
            "preview_wait_for",
            &json!({"condition":"network_idle","tabId":"other"})
        )["value"],
        true
    );
    assert_eq!(e.call("preview_wait_for", &wait)["code"], "timeout");
}

#[test]
fn invalid_fixtures_do_not_open_a_tab() {
    let mut e = EngineState::new();
    for routes in [
        json!({}),
        json!([{"url":"https://"}]),
        json!([{"url":"http://[bad]"}]),
        json!([{"url":"//"}]),
        json!([{"url":"/x","delayMs":-1}]),
        json!([{"url":"/x","status":204,"body":"bad"}]),
        json!([{"url":"/x","offline":true,"status":200}]),
        json!([{"url":"/x","typo":200}]),
    ] {
        assert_eq!(
            e.call(
                "preview_open",
                &json!({"url":"about:blank","clock":"manual","backend":"scene","network":routes})
            )["code"],
            "invalid_arguments"
        );
    }
    assert_eq!(e.call("scene_has_tab", &json!({}))["present"], false);
}
