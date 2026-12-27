//! 主窗口采集一次，快捷面板订阅同一份状态。历史记录仍由主窗口写入。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager, WebviewWindow};

#[derive(Clone, Default, Serialize, Deserialize)]
pub struct UsageState {
    pub usage: Option<Value>,
    pub error: Option<String>,
    pub updated_at: Option<u64>,
    pub refreshing: bool,
    #[serde(default)]
    pub source: Option<String>,
}

#[derive(Clone, Default, Serialize)]
pub struct UsageSnapshot {
    pub revision: u64,
    pub state: UsageState,
}

#[derive(Default)]
pub struct SnapshotStore(Mutex<UsageSnapshot>);

impl SnapshotStore {
    fn read(&self) -> UsageSnapshot {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn update(&self, change: impl FnOnce(&mut UsageState)) -> u64 {
        let mut current = self.0.lock().unwrap_or_else(|e| e.into_inner());
        current.revision += 1;
        change(&mut current.state);
        current.revision
    }

    fn publish(&self, state: UsageState) -> u64 {
        self.update(|current| *current = state)
    }

    fn record_local(&self, usage: Option<Value>, now_ms: u64) -> u64 {
        self.update(|state| {
            state.refreshing = false;
            if let Some(data) = usage {
                state.usage = Some(data);
                state.error = None;
                state.updated_at = Some(now_ms);
                state.source = Some("local".into());
            } else {
                state.error = Some("Local usage unavailable".into());
            }
        })
    }

    fn for_quick(&self, revision: u64, present: bool) -> Option<UsageSnapshot> {
        if !present {
            return None;
        }
        let latest = self.0.lock().unwrap_or_else(|e| e.into_inner());
        (latest.revision == revision).then(|| latest.clone())
    }

    fn notify(&self, app: &AppHandle, revision: u64) -> Result<(), String> {
        // Commit before checking for a listener. Newly created tools subscribe
        // before reading this store. A hidden but resident window still listens.
        let label = crate::panel::QUICK_LABEL;
        if let Some(latest) = self.for_quick(revision, app.get_webview_window(label).is_some()) {
            app.emit_to(label, "tokei://usage-state", latest)
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }
}

#[tauri::command]
pub fn get_usage_snapshot(store: tauri::State<'_, SnapshotStore>) -> UsageSnapshot {
    store.read()
}

#[tauri::command]
pub fn publish_usage_snapshot(
    app: AppHandle,
    window: WebviewWindow,
    store: tauri::State<'_, SnapshotStore>,
    snapshot: UsageState,
) -> Result<(), String> {
    if window.label() != crate::panel::LABEL {
        return Err("Only the main window can publish usage".into());
    }
    if snapshot
        .usage
        .as_ref()
        .is_some_and(|usage| !usage.is_object())
    {
        return Err("Usage must be a JSON object".into());
    }
    let revision = store.publish(snapshot);
    store.notify(&app, revision)
}

#[tauri::command]
pub fn request_usage_refresh(app: AppHandle) -> Result<(), String> {
    crate::background::request_refresh(&app);
    Ok(())
}

// The tray only receives a narrow projection of subscription state. No
// addresses or aliases, model ledger, attribution evidence or activity history.
fn compact_report(data: &Value) -> Option<Value> {
    let now = data.get("now")?.as_u64()?;
    let mut accounts = Vec::new();
    for row in data.get("accounts")?.as_array()? {
        let Some(id) = row["id"]
            .as_str()
            .filter(|s| crate::background::valid_id(s))
        else {
            continue;
        };
        if row["pendingLogin"] == true
            || !matches!(row["platform"].as_str(), Some("codex" | "antigravity"))
        {
            continue;
        }
        let mut windows = Vec::new();
        for w in row["windows"].as_array().into_iter().flatten() {
            let Some(key) = w["key"].as_str() else {
                continue;
            };
            if !matches!(
                key,
                "weekly"
                    | "short"
                    | "30d"
                    | "gemini-weekly"
                    | "gemini-5h"
                    | "gemini-argon-weekly"
                    | "3p-weekly"
                    | "3p-5h"
            ) {
                continue;
            }
            if w["expired"] == true
                || w["observedAt"].as_u64().is_none_or(|t| t == 0 || t > now)
                || ["resetAt", "validUntil"].iter().any(|&field| {
                    !w[field].is_null() && w[field].as_u64().is_none_or(|t| t <= now)
                })
                || w["remaining"]
                    .as_f64()
                    .is_none_or(|v| !(0.0..=100.0).contains(&v))
            {
                continue;
            }
            // Accounts may have both imported history and fresh native readings.
            // Preserve the per-window source before applying the account fallback.
            let source = match w["source"].as_str() {
                Some(s @ ("codex-cli" | "codex-log" | "agy-cli" | "antigravity-local")) => Some(s),
                Some(s) if s == "imported" || s.starts_with("cockpit") => Some("imported"),
                _ if row["imported"] == true => Some("imported"),
                _ => None,
            };
            windows.push(serde_json::json!({
                "key":key,"remaining":w["remaining"],"observedAt":w["observedAt"],
                "resetAt":w["resetAt"].as_u64(),"validUntil":w["validUntil"].as_u64(),
                "sampleCost":w["sampleCost"],"sampleTokens":w["sampleTokens"],"sampleDrop":w["sampleDrop"],
                "reason":w["reason"].as_str().is_some_and(|s|!s.is_empty()),"source":source
            }));
        }
        let plan = row["plan"]
            .as_str()
            .filter(|s| s.len() <= 80 && !s.contains('@') && !s.contains('\n'))
            .unwrap_or("");
        let profile = data["profiles"].as_array().and_then(|profiles| {
            profiles.iter().find(|p| {
                p["id"] == id && p["platform"].as_str().unwrap_or("codex") == row["platform"]
                    && p["expected"].is_null()
            })
        });
        let paused = row["profilePaused"] == true || profile.is_some_and(|p| p["paused"] == true);
        let connected = !paused && (row["connected"] == true || profile.is_some());
        let error = profile.and_then(|p| p["error"].as_str())
            .or_else(|| row["profileError"].as_str())
            .filter(|e| connected && matches!(*e, "no_account" | "account_changed" | "invalid_profile"
                | "unverified" | "identity_mismatch" | "unsupported_cli" | "isolation_failed"
                | "request_failed" | "timeout" | "unavailable" | "no_limits" | "protocol"));
        accounts.push(serde_json::json!({
            "id":id,"platform":row["platform"],"active":row["active"]==true,
            "cliActive":row["cliActive"]!=false,"plan":plan,"windows":windows,
            "connected":connected, "profileError":error, "profilePaused":paused
        }));
    }
    Some(serde_json::json!({"now":now,"accounts":accounts}))
}

#[derive(Default)]
struct QuickData {
    full: Option<Value>,
    preview: Option<Value>,
}

impl QuickData {
    fn recent(slot: &Option<Value>, now: u64, limit: u64) -> Option<Value> {
        let data = slot.as_ref()?;
        let age = now.checked_sub(data["now"].as_u64()?)?;
        (age <= limit).then(|| data.clone())
    }
    fn initial(&self, now: u64) -> Option<Value> {
        Self::recent(&self.full, now, 30).or_else(|| Self::recent(&self.preview, now, 90))
    }
}

#[derive(Default)]
pub struct QuickStore(Mutex<QuickData>);

impl QuickStore {
    pub fn preview(&self, app: &AppHandle, revision: u64, raw: &Value) {
        if let Some(mut data) = compact_report(raw) {
            let mut guard = self.0.lock().unwrap_or_else(|e| e.into_inner());
            if app.state::<crate::background::Background>().revision() != revision {
                return;
            }
            data["preview"] = Value::Bool(true);
            guard.preview = Some(data);
        }
    }
    pub fn accept(&self, app: &AppHandle, revision: u64, payload: &str) {
        let Ok(raw) = serde_json::from_str::<Value>(payload) else {
            return;
        };
        if let Some(data) = compact_report(&raw) {
            let mut guard = self.0.lock().unwrap_or_else(|e| e.into_inner());
            if app.state::<crate::background::Background>().revision() != revision {
                return;
            }
            if !guard.full.as_ref().is_some_and(|prev| {
                prev["now"].as_u64() > data["now"].as_u64()
                    && prev["now"].as_u64().unwrap_or(0) <= crate::background::epoch()
            }) {
                guard.full = Some(data);
                drop(guard);
                if raw["traySummary"].is_array() {
                    crate::background::update_tip(app, revision, &raw["traySummary"]);
                }
            }
        }
    }
    pub fn invalidate(&self) {
        *self.0.lock().unwrap_or_else(|e| e.into_inner()) = QuickData::default();
    }
    fn recent(&self) -> Option<Value> {
        let guard = self.0.lock().unwrap_or_else(|e| e.into_inner());
        QuickData::recent(&guard.full, crate::background::epoch(), 30)
    }
}

// Reads only the resident tray snapshot, never acquires the collector lock.
#[tauri::command]
pub fn get_quick_preview(
    window: WebviewWindow,
    store: tauri::State<'_, QuickStore>,
) -> Option<Value> {
    if window.label() != crate::panel::QUICK_LABEL {
        return None;
    }
    store
        .0
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .initial(crate::background::epoch())
}

#[tauri::command]
pub async fn quick_accounts(
    app: AppHandle,
    window: WebviewWindow,
    force: Option<bool>,
) -> Result<Value, String> {
    if window.label() != crate::panel::QUICK_LABEL {
        return Err("Quick window only".into());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let bg = app.state::<crate::background::Background>();
        let _guard = bg.quick_read.lock().unwrap_or_else(|e| e.into_inner());
        let store = app.state::<QuickStore>();
        if !force.unwrap_or(false) {
            if let Some(data) = store.recent() {
                return Ok(data);
            }
        }
        let flags = ["--account-usage", "7d", "--local-only"].map(String::from);
        let revision = bg.revision();
        let raw = crate::collector::run(&app, &flags, &Default::default())
            .map_err(|_| "Read failed".to_string())?;
        store.accept(&app, revision, &raw);
        store.recent().ok_or_else(|| "No usable data".to_string())
    })
    .await
    .map_err(|_| "Read failed".to_string())?
}

impl SnapshotStore {
    pub fn local(&self, app: &AppHandle, usage: Option<Value>) {
        let revision = self.record_local(usage, crate::background::epoch() * 1000);
        let _ = self.notify(app, revision);
    }
}

#[cfg(test)]
mod quick_tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn preview_never_supersedes_a_fresh_report_or_survives_a_switch() {
        let store = QuickStore::default();
        {
            let mut data = store.0.lock().unwrap();
            data.full = Some(json!({"now":100,"cost":7}));
            data.preview = Some(json!({"now":120,"preview":true}));
            assert!(data.initial(99).is_none());
            assert_eq!(data.initial(130).unwrap()["cost"], 7);
            assert_eq!(data.initial(131).unwrap()["preview"], true);
            assert!(data.initial(211).is_none());
        }
        store.invalidate();
        assert!(store.0.lock().unwrap().initial(120).is_none());
    }
    #[test]
    fn quick_connections_require_matching_platform_and_only_show_known_errors() {
        let mut sample = json!({"now":200,
            "accounts":[{"id":"abcdef0123456789","platform":"antigravity","windows":[]}],
            "profiles":[{"id":"abcdef0123456789","profile":"PRIVATE","error":"account_changed"}]});
        let report = |data: &Value| compact_report(data).unwrap()["accounts"][0].clone();
        assert_eq!(report(&sample)["connected"], false);
        sample["profiles"][0]["platform"] = json!("antigravity");
        let out = report(&sample);
        assert_eq!(out["connected"], true);
        assert_eq!(out["profileError"], "account_changed");
        assert!(!out.to_string().contains("PRIVATE"));
        sample["profiles"][0]["paused"] = json!(true);
        let paused = report(&sample);
        assert_eq!(paused["profilePaused"], true);
        assert_eq!(paused["connected"], false);
        assert!(paused["profileError"].is_null());
        sample["profiles"][0]["paused"] = json!(false);
        sample["profiles"][0]["error"] = json!("PRIVATE");
        assert!(report(&sample)["profileError"].is_null());
        sample["profiles"] = json!([]);
        sample["accounts"][0]["connected"] = json!(true);
        sample["accounts"][0]["profileError"] = json!("timeout");
        assert_eq!(report(&sample)["profileError"], "timeout");
    }

    #[test]
    fn quick_windows_keep_native_sources_and_distinguish_expiry_from_reset() {
        let mut data = json!({"now":200,"accounts":[{
            "id":"abcdef0123456789","platform":"codex","imported":true,
            "windows":[{"key":"weekly","remaining":8,"observedAt":195,"validUntil":201}]
        }]});
        let windows = |data: &Value| compact_report(data).unwrap()["accounts"][0]["windows"].clone();
        let first = windows(&data);
        assert_eq!(first[0]["source"], "imported");
        assert_eq!(first[0]["validUntil"], 201);
        assert!(first[0]["resetAt"].is_null());
        data["accounts"][0]["windows"][0]["source"] = json!("codex-cli");
        assert_eq!(windows(&data)[0]["source"], "codex-cli");
        data["accounts"][0]["imported"] = json!(false);
        for source in ["imported", "cockpit", "cockpit-cache", "cockpit-live"] {
            data["accounts"][0]["windows"][0]["source"] = json!(source);
            assert_eq!(windows(&data)[0]["source"], "imported");
        }
        data["accounts"][0]["windows"][0]["source"] = json!("PRIVATE");
        assert!(windows(&data)[0]["source"].is_null());
        for (reset, until) in [(300, 200), (200, 300)] {
            data["accounts"][0]["windows"][0]["resetAt"] = json!(reset);
            data["accounts"][0]["windows"][0]["validUntil"] = json!(until);
            assert_eq!(windows(&data), json!([]));
        }
        data["accounts"][0]["windows"][0]["resetAt"] = json!(300);
        data["accounts"][0]["windows"][0]["validUntil"] = json!("PRIVATE");
        assert_eq!(windows(&data), json!([]));
    }

    #[test]
    fn quick_projection_uses_no_labels_secrets_or_trace_and_keeps_zero() {
        let sample = json!({"now":200,"accounts":[{"id":"abcdef0123456789","platform":"codex","active":true,
            "label":"PRIVATE","models":["PRIVATE"],"plan":"test@example.com",
            "windows":[{"key":"weekly","remaining":0,"observedAt":195,"resetAt":300,"trace":["PRIVATE"]},
                       {"key":"short","remaining":101,"observedAt":195},{"key":"short","remaining":98,"observedAt":201}]},
            {"id":"1111111111111111","platform":"codex","pendingLogin":true}]});
        let out = compact_report(&sample).unwrap();
        assert_eq!(out["accounts"].as_array().unwrap().len(), 1);
        assert_eq!(out["accounts"][0]["windows"].as_array().unwrap().len(), 1);
        assert_eq!(out["accounts"][0]["windows"][0]["remaining"], 0);
        assert!(!out.to_string().contains("PRIVATE"));
        assert!(!out.to_string().contains('@'));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_snapshot_preserves_last_usage_while_refreshing_or_failing() {
        let store = SnapshotStore::default();
        assert_eq!(store.read().revision, 0);
        let usage = serde_json::json!({ "codex": { "tokens": 12345 } });
        let first = store.publish(UsageState {
            usage: Some(usage.clone()),
            updated_at: Some(1234),
            ..Default::default()
        });
        let next = store.publish(UsageState {
            usage: Some(usage.clone()),
            updated_at: Some(1234),
            refreshing: true,
            ..Default::default()
        });
        let failed = store.publish(UsageState {
            usage: Some(usage.clone()),
            updated_at: Some(1234),
            error: Some("offline".into()),
            refreshing: false,
            ..Default::default()
        });
        assert!(first < next && next < failed);
        assert_eq!(store.read().revision, failed);
        assert_eq!(store.read().state.usage, Some(usage));
        assert_eq!(store.read().state.updated_at, Some(1234));
        assert!(!store.read().state.refreshing);
    }

    #[test]
    fn quick_reopens_with_the_latest_snapshot_without_replaying_old_updates() {
        let store = SnapshotStore::default();
        let first = store.record_local(Some(serde_json::json!({"tokens": 3})), 1000);
        assert!(store.for_quick(first, false).is_none());
        assert_eq!(store.read().revision, first);

        // A hidden WebView still has listeners. Its initial snapshot may
        // arrive after the next event, so revisions must remain monotonic.
        let next = store.record_local(Some(serde_json::json!({"tokens": 5})), 2000);
        assert!(store.for_quick(first, true).is_none());
        let event = store.for_quick(next, true).unwrap();
        assert_eq!(event.state.usage.unwrap()["tokens"], 5);
        assert_eq!(event.state.source.as_deref(), Some("local"));
        assert!(event.revision > first);

        // Once destroyed, no event payload is needed. The next window
        // reads the newer value directly from the process-wide store.
        let last = store.record_local(Some(serde_json::json!({"tokens": 7})), 3000);
        assert!(store.for_quick(last, false).is_none());
        let reopened = store.read();
        assert_eq!(reopened.revision, last);
        assert_eq!(reopened.state.usage.unwrap()["tokens"], 7);
    }

    #[test]
    fn local_failure_keeps_newer_foreground_data_and_its_timestamp() {
        let store = SnapshotStore::default();
        let live = store.publish(UsageState {
            usage: Some(serde_json::json!({"tokens": 11})),
            updated_at: Some(1234),
            source: Some("live".into()),
            refreshing: true,
            ..Default::default()
        });
        let failed = store.record_local(None, 2000);
        assert!(failed > live);
        let state = store.read().state;
        assert!(!state.refreshing && state.error.is_some());
        assert_eq!(state.usage.unwrap()["tokens"], 11);
        assert_eq!(state.updated_at, Some(1234));
        assert_eq!(state.source.as_deref(), Some("live"));
    }
}
