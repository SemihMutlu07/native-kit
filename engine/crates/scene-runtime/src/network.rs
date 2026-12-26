use super::{err, Script};
use serde_json::Value;

pub(super) fn fixture(routes: &Value, scene: bool) -> Result<Script, Value> {
    let invalid = || {
        err("invalid_arguments","Expected up to 128 local fetch fixtures with a URL, method, delayMs, status, body or offline")
    };
    let items = routes
        .as_array()
        .filter(|items| items.len() <= 128)
        .ok_or_else(invalid)?;
    for route in items {
        let object = route.as_object().ok_or_else(invalid)?;
        if object.keys().any(|key| {
            !matches!(
                key.as_str(),
                "url" | "method" | "status" | "delayMs" | "body" | "offline"
            )
        }) {
            return Err(invalid());
        }
        let url = route["url"].as_str().ok_or_else(invalid)?;
        if url.chars().any(char::is_control)
            || url.starts_with("//")
            || !["/", "kit://app/", "http://", "https://"]
                .iter()
                .any(|prefix| url.starts_with(prefix))
            || scene_js::resolve_url(url, Some("kit://app/")).is_none()
            || route.get("method").is_some_and(|m| {
                !matches!(
                    m.as_str(),
                    Some("GET" | "HEAD" | "PUT" | "POST" | "PATCH" | "DELETE")
                )
            })
            || route
                .get("delayMs")
                .is_some_and(|v| !matches!(v.as_u64(), Some(0..=60000)))
            || route
                .get("status")
                .is_some_and(|v| !matches!(v.as_u64(), Some(200..=599)))
            || route.get("body").is_some_and(|v| {
                v.as_str().is_none_or(|s| s.len() > 65536)
                    || matches!(route["status"].as_u64(), Some(204 | 205 | 304))
                    || route["method"] == "HEAD"
            })
            || route.get("offline").is_some_and(|v| {
                !v.is_boolean()
                    || (v == true && (object.contains_key("status") || object.contains_key("body")))
            })
        {
            return Err(invalid());
        }
    }
    let data = routes.to_string();
    if data.len() > 262144 {
        return Err(err("invalid_arguments", "Network fixtures exceed 256 KiB"));
    }
    Ok(Script {
        url: "dormer:fixtures".into(),
        module: false,
        source: format!("({})({data},{scene})", include_str!("fetch.js")).into(),
    })
}
