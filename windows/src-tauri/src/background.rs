//! The tray owns account sampling even when neither WebView exists.
//! One bounded queue coalesces wakeups. No persistent Python or CLI process.
use crate::{collector, panel, snapshot::SnapshotStore, store};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicBool, AtomicU64, Ordering},
    mpsc::{self, RecvTimeoutError, SyncSender},
    Mutex,
};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow};

const CONFIG: &str = "standalone-background.json";
const SAMPLE: Duration = Duration::from_secs(60);
const IDLE_SCAN: Duration = Duration::from_secs(300);

#[derive(Clone, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "camelCase", default)]
pub struct Settings {
    pub light: bool,
    pub account_tip: bool,
    hidden: Vec<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            light: true,
            account_tip: true,
            hidden: vec![],
        }
    }
}

pub struct Background {
    options: Mutex<Settings>,
    kick: Mutex<Option<SyncSender<()>>>,
    requested: AtomicBool,
    pub panel_visible: AtomicBool,
    pub usage_busy: Mutex<()>,
    pub last_scan: AtomicU64,
    last_poll: AtomicU64,
    last_ok: AtomicU64,
    last_idle_scan: AtomicU64,
    failed: AtomicBool,
    pub quick_read: Mutex<()>,
    scan_queued: AtomicBool,
    summary: Mutex<Vec<Value>>,
    tip_expiry: AtomicU64,
    revisions: AtomicU64,
}

pub(crate) fn epoch() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

pub(crate) fn valid_id(id: &str) -> bool {
    id.len() == 16
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl Background {
    pub fn load() -> Self {
        let options = store::read_tokei_file(CONFIG.into())
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str::<Settings>(&s).ok())
            .unwrap_or_default();
        Self {
            options: Mutex::new(options),
            kick: Mutex::new(None),
            requested: AtomicBool::new(false),
            panel_visible: AtomicBool::new(false),
            usage_busy: Mutex::new(()),
            quick_read: Mutex::new(()),
            last_scan: AtomicU64::new(0),
            last_poll: AtomicU64::new(0),
            last_ok: AtomicU64::new(0),
            last_idle_scan: AtomicU64::new(0),
            failed: AtomicBool::new(false),
            scan_queued: AtomicBool::new(false),
            summary: Mutex::new(vec![]),
            tip_expiry: AtomicU64::new(0),
            revisions: AtomicU64::new(0),
        }
    }

    pub fn light(&self) -> bool {
        self.options.lock().unwrap_or_else(|e| e.into_inner()).light
    }
    pub fn account_tip(&self) -> bool {
        self.options
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .account_tip
    }
    pub fn visible(&self) -> bool {
        self.panel_visible.load(Ordering::Relaxed)
    }
    pub fn revision(&self) -> u64 {
        self.revisions.load(Ordering::Acquire)
    }

    // Readers can finish after a switch. Never turn a late result into the
    // new current account, even when the scanner itself succeeded.
    fn replace_summary(&self, revision: u64, value: Vec<Value>) -> bool {
        let mut rows = self.summary.lock().unwrap_or_else(|e| e.into_inner());
        if self.revision() != revision {
            return false;
        }
        *rows = value;
        true
    }

    fn wake(&self) {
        if let Some(sender) = self.kick.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
            let _ = sender.try_send(());
        }
    }

    fn set_tip_expiry(&self, expiry: u64) {
        if self.tip_expiry.swap(expiry, Ordering::AcqRel) != expiry {
            // Recalculate the existing worker's sleep without requesting a sample.
            self.wake();
        }
    }
}

#[tauri::command]
pub fn background_status(
    window: WebviewWindow,
    state: tauri::State<'_, Background>,
) -> Result<Value, String> {
    if window.label() != panel::LABEL {
        return Err("Main window only".into());
    }
    Ok(json!({
        "light":state.light(),"accountTip":state.account_tip(),"visible":state.visible(),
        "lastPoll":state.last_poll.load(Ordering::Relaxed),"lastSuccess":state.last_ok.load(Ordering::Relaxed),
        "failed":state.failed.load(Ordering::Relaxed),"lastIdleScan":state.last_idle_scan.load(Ordering::Relaxed),
        "interval":SAMPLE.as_secs(),"idleInterval":IDLE_SCAN.as_secs()
    }))
}

#[tauri::command]
pub fn configure_background(
    app: AppHandle,
    window: WebviewWindow,
    state: tauri::State<'_, Background>,
    options: Settings,
) -> Result<(), String> {
    if window.label() != panel::LABEL
        || options.hidden.len() > 4096
        || !options.hidden.iter().all(|id| valid_id(id))
    {
        return Err("Invalid settings".into());
    }
    let mut prefs = state.options.lock().unwrap_or_else(|e| e.into_inner());
    if *prefs == options {
        return Ok(());
    }
    store::write_tokei_file(
        CONFIG.into(),
        serde_json::to_string(&options).map_err(|e| e.to_string())?,
    )?;
    let enable_light = !prefs.light && options.light;
    let reset = prefs.account_tip && !options.account_tip;
    *prefs = options;
    drop(prefs);
    if enable_light {
        panel::schedule_quick_release(&app);
    }
    if reset {
        state.set_tip_expiry(0);
        if let Some(tray) = app.tray_by_id("main") {
            let _ = tray.set_tooltip(Some("QuotaLens"));
        }
    } else {
        render_tip(&app);
    }
    Ok(())
}

#[tauri::command]
pub fn sample_accounts(
    window: WebviewWindow,
    state: tauri::State<'_, Background>,
) -> Result<(), String> {
    if window.label() != panel::LABEL {
        return Err("Main window only".into());
    }
    state.requested.store(true, Ordering::Release);
    state.wake();
    Ok(())
}

fn timed_tooltip(summary: &[Value], hidden: &[String], now: u64) -> (String, u64) {
    let mut lines = vec!["QuotaLens".to_string()];
    let mut expiry = 0;
    for (platform, key, name) in [
        ("codex", "weekly", "Codex 7d"),
        ("codex", "30d", "Codex 30d"),
        ("codex", "short", "Codex 5h"),
        ("antigravity", "gemini-weekly", "Gemini 7d"),
        ("antigravity", "gemini-5h", "Gemini 5h"),
        ("antigravity", "3p-weekly", "Claude/GPT 7d"),
        ("antigravity", "3p-5h", "Claude/GPT 5h"),
        ("antigravity", "gemini-argon-weekly", "Argon 7d"),
    ] {
        let Some(reading) = summary
            .iter()
            .find(|v| v["key"] == key && v["platform"] == platform)
        else {
            continue;
        };
        let Some(id) = reading["id"].as_str() else {
            continue;
        };
        let Some(p) = reading["remaining"].as_f64() else {
            continue;
        };
        let observed = reading["observedAt"].as_u64().unwrap_or(0);
        // Both deadlines use Unix seconds. A conservative expiry is a limit
        // on displaying the sample, never a prediction of a provider reset.
        let reset = &reading["resetAt"];
        let cutoff = &reading["validUntil"];
        let lifetime = match key {
            "30d" => 30 * 86400,
            _ if key.ends_with("weekly") => 7 * 86400,
            _ => 5 * 3600,
        };
        if !valid_id(id)
            || hidden.iter().any(|x| x == id)
            || !(0.0..=100.0).contains(&p)
            || observed == 0
            || observed > now
            || reading["expired"] == true
            || (reset.is_null() && (cutoff.is_null() || observed.saturating_add(lifetime) <= now))
            || [reset, cutoff]
                .iter()
                .any(|t| !t.is_null() && t.as_u64().is_none_or(|v| v <= now))
        {
            continue;
        }
        let native = matches!(
            (platform, reading["source"].as_str()),
            ("codex", Some("codex-cli" | "codex-log"))
                | ("antigravity", Some("agy-cli" | "antigravity-local"))
        );
        let previous = if native { "" } else { " · 上次" };
        let age = now - observed;
        let label = if age >= 86400 {
            format!(" · {}d前", age / 86400)
        } else if age >= 3600 {
            format!(" · {}h前", age / 3600)
        } else {
            String::new()
        };
        // Mirror balancePercent in the webviews, including the two open bounds.
        let percent = match (p * 100.0).round() as u32 {
            0 if p > 0.0 => "<0.01%".to_string(),
            10_000 if p < 100.0 => ">99.99%".to_string(),
            hundredths => format!("{}%", f64::from(hundredths) / 100.0),
        };
        let line = format!("{name}  {percent}{previous}{label}");
        if lines.len() == 1 {
            lines[0] = "QuotaLens · 剩余".to_string();
        }
        if lines
            .iter()
            .map(|s| s.encode_utf16().count() + 1)
            .sum::<usize>()
            + line.encode_utf16().count()
            > 125
        {
            break;
        }
        let until = reset
            .as_u64()
            .unwrap_or_else(|| observed.saturating_add(lifetime))
            .min(cutoff.as_u64().unwrap_or(u64::MAX));
        if expiry == 0 || until < expiry {
            expiry = until;
        }
        lines.push(line);
    }
    (lines.join("\n"), expiry)
}

fn render_tip(app: &AppHandle) {
    let ui = app.clone();
    let _ = app.run_on_main_thread(move || {
        let bg = ui.state::<Background>();
        let prefs = bg.options.lock().unwrap_or_else(|e| e.into_inner()).clone();
        if !prefs.account_tip {
            return;
        }
        let (content, expiry) = timed_tooltip(
            &bg.summary.lock().unwrap_or_else(|e| e.into_inner()),
            &prefs.hidden,
            epoch(),
        );
        bg.set_tip_expiry(expiry);
        if let Some(tray) = ui.tray_by_id("main") {
            let _ = tray.set_tooltip(Some(content));
        }
    });
}

pub fn update_tip(app: &AppHandle, revision: u64, summary: &Value) {
    let rows = summary.as_array().cloned().unwrap_or_default();
    if app.state::<Background>().replace_summary(revision, rows) {
        render_tip(app);
    }
}

pub fn account_changed(app: &AppHandle, clear: bool) {
    let bg = app.state::<Background>();
    let revision = bg.revisions.fetch_add(1, Ordering::AcqRel) + 1;
    invalidate_account_views(app, revision, clear);
}

fn invalidate_account_views(app: &AppHandle, revision: u64, clear: bool) {
    app.state::<crate::snapshot::QuickStore>().invalidate();
    if clear {
        update_tip(app, revision, &Value::Null);
    }
    if app.get_webview_window(panel::QUICK_LABEL).is_some() {
        let _ = app.emit_to(panel::QUICK_LABEL, "quotalens://accounts", ());
    }
}

// A busy SQLite file at login can be transient. Retry it once, after
// releasing the native scan lock. A second pass re-checks consent and
// re-deduplicates each source, so partial success cannot double-count.
fn startup_repair(mut attempt: impl FnMut() -> Option<Value>, wait: impl FnOnce()) -> bool {
    let Some(first) = attempt() else { return false };
    let changed = first["ok"] == true && first["changed"] == true;
    let busy = if first["ok"] == true {
        first["recovery"]["platforms"].as_array().is_some_and(|rows| {
            rows.iter().any(|row| {
                row["issues"].as_array().is_some_and(|issues| issues.iter().any(|s| s == "busy"))
            })
        })
    } else {
        first["error"] == "busy"
    };
    if !busy {
        return changed;
    }
    wait();
    let retried = attempt().is_some_and(|data| data["ok"] == true && data["changed"] == true);
    changed || retried
}

// Check the persisted opt-in on the first successful poll, including a
// restart inside the 45 s sampling guard. This job never delays the next poll.
fn recover_after_start(app: AppHandle) {
    let state = app.state::<Background>();
    // Share the foreground scan if it already started. A tray-only launch
    // should also compare with freshly indexed native events before importing.
    let args = ["--account-usage", "quota", "recover-startup"].map(String::from);
    let changed = startup_repair(
        || {
            let _guard = state.usage_busy.lock().unwrap_or_else(|e| e.into_inner());
            if state.last_scan.load(Ordering::Relaxed) == 0 {
                scan_locked(&app, &state);
            }
            collector::run(&app, &args, &Default::default())
                .ok()
                .and_then(|out| serde_json::from_str(&out).ok())
        },
        || std::thread::sleep(Duration::from_secs(2)),
    );
    if changed {
        account_changed(&app, false);
        if app.get_webview_window(panel::LABEL).is_some() {
            let _ = app.emit_to(panel::LABEL, "quotalens://accounts", ());
        }
    }
}

fn poll(app: &AppHandle, startup_pending: &mut bool) -> bool {
    let state = app.state::<Background>();
    let revision = state.revision();
    let args = ["--account-usage", "quota", "poll"].map(String::from);
    let result = collector::run(app, &args, &Default::default())
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .filter(|v| v["ok"] == true);
    if *startup_pending {
        if let Some(data) = result.as_ref() {
            *startup_pending = false;
            if data["recoverOnOpen"] == true {
                let handle = app.clone();
                std::thread::spawn(move || recover_after_start(handle));
            }
        }
    }
    if result.as_ref().is_some_and(|v| v["skipped"] == true) {
        return false;
    }
    let now = epoch();
    state.last_poll.store(now, Ordering::Relaxed);
    state.failed.store(result.is_none(), Ordering::Relaxed);
    if let Some(data) = result.as_ref() {
        state.last_ok.store(now, Ordering::Relaxed);
        if state.revision() == revision {
            let revision = if data["changed"] == true || data["updated"].as_u64().unwrap_or(0) > 0 {
                let fresh = revision.wrapping_add(1);
                if state
                    .revisions
                    .compare_exchange(revision, fresh, Ordering::AcqRel, Ordering::Acquire)
                    .is_err()
                {
                    return true;
                }
                invalidate_account_views(app, fresh, false);
                if app.get_webview_window(panel::LABEL).is_some() {
                    let _ = app.emit_to(panel::LABEL, "quotalens://accounts", ());
                }
                fresh
            } else {
                revision
            };
            app.state::<crate::snapshot::QuickStore>()
                .preview(app, revision, &data["quick"]);
            update_tip(app, revision, &data["summary"]);
        }
    } else {
        update_tip(app, revision, &Value::Null);
    }
    let _ = app.emit_to(panel::LABEL, "quotalens://heartbeat", ());
    true
}

// Only a user opening Tools or a scheduled local catch-up requests this.
// Never make remote provider requests on behalf of a hidden window.
fn scan(app: &AppHandle, manual: bool) {
    let state = app.state::<Background>();
    let _guard = state.usage_busy.lock().unwrap_or_else(|e| e.into_inner());
    if !manual
        && (state.visible()
            || !state.light()
            || !due(
                epoch(),
                state.last_scan.load(Ordering::Relaxed),
                IDLE_SCAN.as_secs(),
            ))
    {
        return;
    }
    scan_locked(app, &state);
}

fn scan_locked(app: &AppHandle, state: &Background) {
    let args = ["--json", "--no-sync-snapshot", "--local-only"].map(String::from);
    let result = collector::run(app, &args, &Default::default())
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .filter(|v| v.is_object());
    if result.is_some() {
        state.last_scan.store(epoch(), Ordering::Relaxed);
        state.last_idle_scan.store(epoch(), Ordering::Relaxed);
    }
    app.state::<SnapshotStore>().local(app, result);
}

fn due(now: u64, last: u64, interval: u64) -> bool {
    last == 0 || now < last || now - last >= interval
}

// Clicks while a scan is running do not queue extra collectors behind it.
fn queue_scan(app: &AppHandle, manual: bool) {
    if app
        .state::<Background>()
        .scan_queued
        .swap(true, Ordering::AcqRel)
    {
        return;
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        scan(&handle, manual);
        handle
            .state::<Background>()
            .scan_queued
            .store(false, Ordering::Release);
    });
}

pub fn request_refresh(app: &AppHandle) {
    let state = app.state::<Background>();
    if state.visible() || (!state.light() && app.get_webview_window(panel::LABEL).is_some()) {
        let _ = app.emit_to(panel::LABEL, "tokei://refresh", ());
    } else {
        queue_scan(app, true);
    }
}

fn worker_wait(sample_in: Duration, tip: u64, wall: Duration) -> Duration {
    if tip == 0 {
        sample_in
    } else {
        sample_in.min(Duration::from_secs(tip).saturating_sub(wall))
    }
}

pub fn start(app: &AppHandle) {
    let (tx, rx) = mpsc::sync_channel(1);
    *app.state::<Background>()
        .kick
        .lock()
        .unwrap_or_else(|e| e.into_inner()) = Some(tx);
    let app = app.clone();
    std::thread::spawn(move || {
        let state = app.state::<Background>();
        let mut next = Instant::now() + Duration::from_secs(1);
        let mut first = true;
        let mut startup_pending = true;
        loop {
            let expiry = state.tip_expiry.load(Ordering::Acquire);
            let wait = worker_wait(
                next.saturating_duration_since(Instant::now()),
                expiry,
                SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default(),
            );
            match rx.recv_timeout(wait) {
                Err(RecvTimeoutError::Disconnected) => break,
                Ok(()) if !state.requested.swap(false, Ordering::AcqRel) => continue,
                Err(RecvTimeoutError::Timeout) => {
                    // Only retire the deadline we actually waited for. Repaint
                    // from memory once, leaving poll and idle-scan dates intact.
                    if expiry != 0
                        && expiry <= epoch()
                        && state
                            .tip_expiry
                            .compare_exchange(expiry, 0, Ordering::AcqRel, Ordering::Acquire)
                            .is_ok()
                    {
                        render_tip(&app);
                    }
                    if Instant::now() < next {
                        continue;
                    }
                }
                _ => {}
            }
            let start = Instant::now();
            if !poll(&app, &mut startup_pending) {
                // A manual wakeup inside the ledger's 45 s guard does not
                // postpone the next scheduled sample or spin at boot.
                if next <= Instant::now() {
                    next = Instant::now() + SAMPLE;
                }
                continue;
            }
            next = start + SAMPLE;
            // Defer the first full scan on a tray-only boot. Thereafter the
            // last foreground scan counts toward the same five-minute budget.
            if !first
                && !state.visible()
                && state.light()
                && due(
                    epoch(),
                    state.last_scan.load(Ordering::Relaxed),
                    IDLE_SCAN.as_secs(),
                )
            {
                queue_scan(&app, false);
            }
            first = false;
            if next <= Instant::now() {
                next = Instant::now() + SAMPLE;
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tooltip(summary: &[Value], hidden: &[String], now: u64) -> String {
        timed_tooltip(summary, hidden, now).0
    }

    #[test]
    fn tray_deadline_can_only_shorten_sleep_for_visible_balances() {
        let hidden = "1111222233334444";
        let rows = [
            json!({"id":hidden,"key":"weekly","platform":"codex","remaining":2,
                "observedAt":90,"resetAt":101}),
            json!({"id":"aaaabbbbccccdddd","key":"short","platform":"codex","remaining":5,
                "observedAt":90,"resetAt":135,"validUntil":105}),
            json!({"id":"eeeeffffaaaabbbb","key":"gemini-weekly","platform":"antigravity",
                "remaining":15,"observedAt":95,"resetAt":115}),
        ];
        let visible = |now| timed_tooltip(&rows, &[hidden.into()], now);
        assert_eq!(visible(100).1, 105);
        assert_eq!(visible(105).1, 115);
        assert!(!visible(105).0.contains("Codex"));
        assert_eq!(visible(115), ("QuotaLens".to_string(), 0));
        let wall = Duration::from_millis(100_250);
        let wait = |tip| worker_wait(SAMPLE, tip, wall);
        assert_eq!(wait(0), SAMPLE);
        assert_eq!(wait(100), Duration::ZERO);
        assert_eq!(wait(105), Duration::from_millis(4750));
        assert_eq!(wait(999), SAMPLE);
    }

    #[test]
    fn no_tooltip_for_hidden_stale_or_incomplete_identity() {
        let id = "aaaabbbbccccdddd";
        let row = json!({"id":id,"key":"weekly","platform":"codex","source":"codex-cli",
            "remaining":0,"observedAt":20,"resetAt":30});
        assert_eq!(
            tooltip(&[row.clone()], &[], 25),
            "QuotaLens · 剩余\nCodex 7d  0%"
        );
        assert_eq!(tooltip(&[row.clone()], &[id.into()], 25), "QuotaLens");
        assert_eq!(tooltip(&[row.clone()], &[], 30), "QuotaLens");
        assert_eq!(tooltip(&[row], &[], 15), "QuotaLens");
        assert_eq!(
            tooltip(&[json!({"id":id,"key":"weekly"})], &[], 25),
            "QuotaLens"
        );
    }
    #[test]
    fn tooltip_does_not_claim_an_imported_or_unmatched_reading_is_live() {
        let mut row = json!({"id":"aaaabbbbccccdddd","key":"weekly","platform":"codex",
            "observedAt":20,"resetAt":30,"remaining":4});
        assert!(tooltip(&[row.clone()], &[], 25).contains("4% · 上次"));
        for source in ["imported", "cockpit-cache", "agy-cli", "PRIVATE"] {
            row["source"] = json!(source);
            let text = tooltip(&[row.clone()], &[], 25);
            assert!(text.contains("4% · 上次"));
            assert!(!text.contains(source));
        }
        row["source"] = json!("codex-log");
        assert!(!tooltip(&[row.clone()], &[], 25).contains("上次"));
        row["key"] = json!("gemini-weekly");
        row["platform"] = json!("antigravity");
        assert!(tooltip(&[row.clone()], &[], 25).contains("上次"));
        row["source"] = json!("agy-cli");
        assert!(!tooltip(&[row], &[], 25).contains("上次"));
    }

    #[test]
    fn tooltip_keeps_small_balances_and_enforces_both_deadlines_in_seconds() {
        let mut reading = json!({"id":"aaaabbbbccccdddd","key":"weekly","platform":"codex",
            "source":"codex-cli","observedAt":1700000000,"validUntil":1700010000});
        for (p, expected) in [
            (0.0, "0%"),
            (0.004, "<0.01%"),
            (0.4, "0.4%"),
            (93.869883, "93.87%"),
            (99.996, ">99.99%"),
            (100.0, "100%"),
        ] {
            reading["remaining"] = json!(p);
            assert_eq!(
                tooltip(&[reading.clone()], &[], 1_700_003_600),
                format!("QuotaLens · 剩余\nCodex 7d  {expected} · 1h前")
            );
        }
        assert_eq!(tooltip(&[reading.clone()], &[], 1_700_010_000), "QuotaLens");
        reading["resetAt"] = json!(1_700_020_000);
        assert_eq!(tooltip(&[reading.clone()], &[], 1_700_010_000), "QuotaLens");
        reading["resetAt"] = json!(1_700_004_000);
        assert_eq!(tooltip(&[reading.clone()], &[], 1_700_004_000), "QuotaLens");
        reading["validUntil"] = json!("invalid");
        assert_eq!(tooltip(&[reading.clone()], &[], 1_700_000_001), "QuotaLens");
        reading["validUntil"] = Value::Null;
        reading["resetAt"] = Value::Null;
        assert_eq!(tooltip(&[reading.clone()], &[], 1_700_000_001), "QuotaLens");
        // A local validity limit cannot extend a 5-hour sample indefinitely.
        reading["key"] = json!("short");
        reading["validUntil"] = json!(1_700_100_000);
        assert_eq!(tooltip(&[reading], &[], 1_700_018_000), "QuotaLens");
    }

    #[test]
    fn startup_retries_only_busy_sources_once_including_after_partial_success() {
        let busy = json!({"ok": true,"changed":true,"recovery":{"platforms":[
            {"issues":[]},{"issues":["invalid","busy"]}]}});
        for (first, second, expected) in [
            (busy.clone(), json!({"ok":true,"skipped":true}), true),
            (json!({"ok":false,"error":"busy"}), json!({"ok":true,"changed":true}), true),
            (json!({"ok":false,"error":"busy"}), json!({"ok":false,"error":"busy"}), false),
            (busy.clone(), busy, true),
        ] {
            let mut outputs = [first, second].into_iter();
            let mut waited = false;
            assert_eq!(startup_repair(|| outputs.next(), || waited = true), expected);
            assert!(waited && outputs.len() == 0);
        }
        for reply in [
            json!({"ok":true,"skipped":true}),
            json!({"ok":false,"error":"storage"}),
            json!({"ok":true,"recovery":{"platforms":[{"issues":["invalid","unsafe"]}]}}),
        ] {
            assert!(!startup_repair(|| Some(reply.clone()), || panic!("unexpected retry")));
        }
    }

    #[test]
    fn catch_up_is_bounded_and_recovers_after_clock_change() {
        assert!(!due(1000, 701, 300));
        assert!(due(1001, 701, 300));
        assert!(due(699, 701, 300));
        assert!(due(2, 0, 300));
    }
}
