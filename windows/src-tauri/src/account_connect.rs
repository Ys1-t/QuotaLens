//! Account enrollment has its own stdin protocol. No diagnostic output or
//! collector credentials are available on this path.

use std::io::{BufRead, BufReader, BufWriter, Read, Write};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::json;
use tauri::{ipc::Channel, AppHandle, WebviewWindow};

use crate::{background, collector, panel, store};

const FLAG: &str = "--account-connect";
const MAX_INPUT: usize = 262_144;
const MAX_OUTPUT: usize = 4096;
type Outcome<T> = Result<T, &'static str>;

pub fn check_collector_args(args: &[String]) -> Result<(), String> {
    if args.iter().any(|arg| arg.starts_with(FLAG) || arg == "recover-startup") {
        return Err("invalid_argument".into());
    }
    if args.iter().any(|arg| arg == "recover")
        && !matches!(args, [flag, scope, op, action] if flag == "--account-usage"
            && scope == "quota" && op == "recover"
            && matches!(action.as_str(), "preview" | "apply" | "on" | "off"))
    {
        return Err("invalid_argument".into());
    }
    Ok(())
}

fn hex_id(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

#[derive(Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
enum Request {
    Json { payload: String, expected: Option<String> },
    Antigravity { payload: String, expected: Option<String> },
    Device { ticket: String, expected: Option<String> },
}

// Select the reply contract from the trusted command, never from child output.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Flow {
    Codex,
    Antigravity,
    Device,
}

impl Request {
    fn flow(&self) -> Flow {
        match self {
            Self::Json { .. } => Flow::Codex,
            Self::Antigravity { .. } => Flow::Antigravity,
            Self::Device { .. } => Flow::Device,
        }
    }

    fn validate(&self) -> Outcome<(Duration, Option<String>)> {
        let expected = match self {
            Self::Json { payload, expected } | Self::Antigravity { payload, expected } => {
                if payload.len() > MAX_INPUT {
                    return Err("json_too_large");
                }
                if payload.trim().is_empty() {
                    return Err("json_invalid");
                }
                expected
            }
            Self::Device { ticket, expected } => {
                if !hex_id(ticket, 32) {
                    return Err("invalid_argument");
                }
                expected
            }
        };
        if expected.as_deref().is_some_and(|id| !hex_id(id, 16)) {
            return Err("invalid_argument");
        }
        let seconds = match self.flow() {
            Flow::Codex => 65,
            Flow::Antigravity => 90,
            Flow::Device => 165,
        };
        Ok((Duration::from_secs(seconds), expected.clone()))
    }
}

// Return a static label, never a Python exception, path or arbitrary token-like string.
fn marker(value: &str) -> &'static str {
    const LABELS: &[&str] = &[
        "json_invalid", "json_too_large", "json_unsupported", "json_multiple", "json_incomplete",
        "invalid_argument", "identity_mismatch", "account_changed", "profile_paused",
        "unavailable", "no_account", "request_failed", "timeout", "protocol", "storage",
        "cancelled", "device_unsupported", "login_failed", "login_in_progress",
        "already_signed_in", "invalid_profile", "isolation_failed", "unverified",
        "refresh_in_progress", "no_limits", "desktop_only", "cleanup_failed", "unsupported_cli",
        "agy_invalid_grant", "agy_json_unsupported", "agy_invalid_token", "agy_ambiguous",
        "agy_pending_only",
    ];
    LABELS.iter().copied().find(|label| *label == value).unwrap_or("failed")
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DeviceCode {
    code: String,
}

#[derive(Deserialize)]
struct Reply {
    ok: bool,
    id: Option<String>,
    count: Option<u16>,
    existing: Option<bool>,
    verified: Option<bool>,
    pending: Option<bool>,
    platform: Option<String>,
    warning: Option<String>,
    error: Option<String>,
    code: Option<serde::de::IgnoredAny>,
}

fn clean_reply(bytes: &[u8], flow: Flow, expected: Option<&str>) -> Outcome<String> {
    let reply: Reply = serde_json::from_slice(bytes).map_err(|_| "protocol")?;
    if reply.code.is_some() {
        return Err("protocol");
    }
    if !reply.ok {
        return Err(marker(reply.error.as_deref().ok_or("protocol")?));
    }
    let id = reply.id.as_deref().filter(|id| hex_id(id, 16)).ok_or("protocol")?;
    let platform = if flow == Flow::Antigravity { "antigravity" } else { "codex" };
    if expected.is_some_and(|target| target != id)
        || reply.platform.as_deref() != Some(platform)
    {
        return Err("identity_mismatch");
    }
    if reply.verified != Some(true) && reply.pending != Some(true) {
        return Err("unverified");
    }
    if reply.error.is_some() {
        return Err("protocol");
    }
    let count = reply.count.ok_or("protocol")?;
    let existing = reply.existing.ok_or("protocol")?;
    if reply.pending == Some(true) {
        // An address-only registration never binds a login or updates a
        // targeted account. Keep this distinct from a verified zero-window read.
        if flow != Flow::Antigravity || reply.verified != Some(false)
            || count != 0 || reply.warning.is_some()
        {
            return Err("protocol");
        }
        if expected.is_some() {
            return Err("agy_pending_only");
        }
        return Ok(json!({"ok": true, "id": id, "count": 0, "existing": existing,
                         "verified": false, "platform": platform, "pending": true}).to_string());
    }
    let mut result = json!({"ok": true, "id": id, "count": count, "existing": existing,
                            "verified": true, "platform": platform});
    if let Some(warning) = reply.warning {
        if flow == Flow::Antigravity && warning != "no_limits" {
            return Err("protocol");
        }
        result["warning"] = json!(marker(&warning));
    }
    Ok(result.to_string())
}

fn read_reply(
    output: impl Read,
    flow: Flow,
    expected: Option<&str>,
    on_code: impl FnOnce(String) -> Outcome<()>,
) -> Outcome<String> {
    // Bound the entire stream, including a line with no newline. Check EOF
    // after the result so a second code or a diagnostic cannot pass as success.
    let mut reader = BufReader::new(output.take((MAX_OUTPUT + 1) as u64));
    let mut bytes = Vec::new();
    let mut used = reader.read_until(b'\n', &mut bytes).map_err(|_| "protocol")?;
    if used > MAX_OUTPUT {
        return Err("protocol");
    }
    let mut issued = false;
    if flow == Flow::Device {
        if let Ok(DeviceCode { code }) = serde_json::from_slice(&bytes) {
            if !(8..=20).contains(&code.len())
                || !code.bytes().all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'-')
                || !code.bytes().any(|b| b.is_ascii_alphanumeric())
            {
                return Err("protocol");
            }
            on_code(code)?;
            issued = true;
            bytes.clear();
            used += reader.read_until(b'\n', &mut bytes).map_err(|_| "protocol")?;
        }
    }
    if used > MAX_OUTPUT || !reader.fill_buf().map_err(|_| "protocol")?.is_empty() {
        return Err("protocol");
    }
    let receipt = clean_reply(&bytes, flow, expected)?;
    if flow == Flow::Device && !issued {
        return Err("protocol");
    }
    Ok(receipt)
}

fn command(runtime: collector::Runtime, state: &Path) -> Command {
    let mut cmd = Command::new(runtime.python);
    cmd.args(["-I", "-B", "-X", "utf8"]).arg(runtime.script)
        .arg(FLAG)
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .env("TOKEI_HOST", "tauri")
        .env("TOKEI_WINDOWS_STATE_DIR", state)
        .env_remove("TOKEI_PROVIDER_KEYS_STDIN")
        .env_remove("TOKEI_OPENCODE_GO_API_KEY")
        .env_remove("OPENAI_API_KEY")
        .env_remove("CODEX_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    for (_, name) in store::SECRETS {
        cmd.env_remove(name);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    cmd
}

enum Event {
    Written(bool),
    Code(String),
    Done(Outcome<String>),
}

fn remaining(deadline: Instant) -> Outcome<Duration> {
    deadline.checked_duration_since(Instant::now()).ok_or("timeout")
}

fn receive(
    events: Receiver<Event>,
    deadline: Instant,
    on_code: Option<&Channel<String>>,
) -> Outcome<String> {
    let mut written = false;
    let mut result = None;
    while !written || result.is_none() {
        let event = events.recv_timeout(remaining(deadline)?).map_err(|err| match err {
            RecvTimeoutError::Timeout => "timeout",
            RecvTimeoutError::Disconnected => "request_failed",
        })?;
        match event {
            Event::Written(true) => written = true,
            Event::Written(false) => return Err("request_failed"),
            Event::Code(code) => on_code.ok_or("protocol")?.send(code).map_err(|_| "cancelled")?,
            Event::Done(reply) => result = Some(reply?),
        }
    }
    result.ok_or("protocol")
}

fn exchange(
    child: &mut Child,
    request: Request,
    expected: Option<String>,
    on_code: Option<&Channel<String>>,
    deadline: Instant,
) -> Outcome<String> {
    let input = child.stdin.take().ok_or("request_failed")?;
    let output = child.stdout.take().ok_or("request_failed")?;
    let flow = request.flow();
    // The writer may block before the child reads stdin, and a descendant
    // can inherit an open pipe. Never join either worker past the deadline.
    let (send, events) = mpsc::channel();
    let writer = send.clone();
    thread::Builder::new().spawn(move || {
        let mut pipe = BufWriter::new(input);
        let written = serde_json::to_writer(&mut pipe, &request).is_ok() && pipe.flush().is_ok();
        drop(pipe);
        let _ = writer.send(Event::Written(written));
    }).map_err(|_| "request_failed")?;
    thread::Builder::new().spawn(move || {
        let result = read_reply(output, flow, expected.as_deref(), |code| {
            send.send(Event::Code(code)).map_err(|_| "cancelled")
        });
        let _ = send.send(Event::Done(result));
    }).map_err(|_| "request_failed")?;
    let result = receive(events, deadline, on_code)?;
    loop {
        let left = remaining(deadline)?;
        match child.try_wait().map_err(|_| "request_failed")? {
            Some(status) if status.success() => return Ok(result),
            Some(_) => return Err("request_failed"),
            None => thread::sleep(left.min(Duration::from_millis(20))),
        }
    }
}

fn run(app: &AppHandle, request: Request, on_code: Option<Channel<String>>) -> Outcome<String> {
    let (timeout, expected) = request.validate()?;
    let deadline = Instant::now() + timeout;
    // A packaged login must never be redirected by collector debug overrides.
    #[cfg(all(windows, not(debug_assertions)))]
    let runtime = {
        use tauri::Manager;
        let root = app.path().resource_dir().map_err(|_| "unavailable")?;
        collector::Runtime {
            python: root.join("python").join("python.exe"),
            script: root.join("collector").join("usage.30s.py"),
        }
    };
    #[cfg(not(all(windows, not(debug_assertions))))]
    let runtime = collector::resolve(app).map_err(|_| "unavailable")?;
    let state = store::tokei_dir().map_err(|_| "storage")?;
    let mut child = command(runtime, &state).spawn().map_err(|_| "unavailable")?;
    let result = exchange(&mut child, request, expected, on_code.as_ref(), deadline);
    if result.is_err() {
        if child.kill().is_ok() {
            let _ = child.wait();
        } else {
            let _ = child.try_wait();
        }
    }
    result
}

async fn connect(
    app: AppHandle,
    window: WebviewWindow,
    request: Request,
    on_code: Option<Channel<String>>,
) -> Result<String, String> {
    if window.label() != panel::LABEL {
        return Err("desktop_only".into());
    }
    let outcome = tauri::async_runtime::spawn_blocking(move || {
        let result = run(&app, request, on_code)?;
        background::account_changed(&app, false);
        Ok(result)
    })
    .await
    .unwrap_or(Err("request_failed"));
    Ok(outcome.unwrap_or_else(|error| json!({"ok": false, "error": error}).to_string()))
}

#[tauri::command]
pub async fn import_account_json(
    app: AppHandle,
    window: WebviewWindow,
    payload: String,
    expected: Option<String>,
) -> Result<String, String> {
    connect(app, window, Request::Json { payload, expected }, None).await
}

#[tauri::command]
pub async fn import_antigravity_json(
    app: AppHandle,
    window: WebviewWindow,
    payload: String,
    expected: Option<String>,
) -> Result<String, String> {
    connect(app, window, Request::Antigravity { payload, expected }, None).await
}

#[tauri::command]
pub async fn authorize_account_device(
    app: AppHandle,
    window: WebviewWindow,
    ticket: String,
    expected: Option<String>,
    on_code: Channel<String>,
) -> Result<String, String> {
    connect(app, window, Request::Device { ticket, expected }, Some(on_code)).await
}

#[cfg(test)]
mod tests {
    use super::*;

    const ID: &str = "0123456789abcdef";
    const DONE: &str = r#"{"ok":true,"id":"0123456789abcdef","count":0,"existing":false,"verified":true,"platform":"codex"}"#;

    #[test]
    fn private_flag_is_not_a_collector_argument_or_diagnostic() {
        for args in [
            vec![FLAG.into()],
            vec!["--json".into(), FLAG.into()],
            vec!["--account-connect=anything".into()],
        ] {
            assert_eq!(check_collector_args(&args).unwrap_err(), "invalid_argument");
        }
        assert!(check_collector_args(&["--account-usage".into(), "7d".into()]).is_ok());
        let repair = |action: &str| ["--account-usage", "quota", "recover", action].map(String::from);
        assert!(check_collector_args(&repair("preview")).is_ok());
        assert!(check_collector_args(&repair("apply")).is_ok());
        assert!(check_collector_args(&repair("startup")).is_err());
        assert!(check_collector_args(&repair("C:/arbitrary.sqlite")).is_err());
        assert!(check_collector_args(&["recover-startup".into()]).is_err());
        let runtime = collector::Runtime {
            python: "fake-python".into(),
            script: "mock.py".into(),
        };
        let cmd = command(runtime, Path::new("fixture-state"));
        let args: Vec<_> = cmd.get_args().map(|s| s.to_str().unwrap()).collect();
        assert_eq!(args, ["-I", "-B", "-X", "utf8", "mock.py", FLAG]);
        for name in ["TOKEI_PROVIDER_KEYS_STDIN", "OPENAI_API_KEY", "CODEX_API_KEY"] {
            assert!(cmd.get_envs().any(|(key, value)| key == name && value.is_none()));
        }
    }

    #[test]
    fn envelope_preserves_input_and_checks_bytes_and_deadlines() {
        let payload = "  {\"fixture\":\"样例\"}\n";
        let import = |text: &str| Request::Json { payload: text.into(), expected: None };
        let request = import(payload);
        assert_eq!(request.validate(), Ok((Duration::from_secs(65), None)));
        assert_eq!(
            serde_json::to_value(&request).unwrap(),
            json!({"kind": "json", "expected": null, "payload": payload})
        );
        assert!(import(&"x".repeat(MAX_INPUT)).validate().is_ok());
        assert_eq!(import(&"字".repeat(MAX_INPUT / 3 + 1)).validate(), Err("json_too_large"));
        assert_eq!(import(" \n").validate(), Err("json_invalid"));
        let login = |ticket, expected| Request::Device { ticket, expected: Some(expected) };
        let valid = login(ID.repeat(2), ID.into());
        assert_eq!(valid.validate(), Ok((Duration::from_secs(165), Some(ID.into()))));
        assert_eq!(
            serde_json::to_value(&valid).unwrap(),
            json!({"kind": "device", "ticket": ID.repeat(2), "expected": ID})
        );
        for bad in [
            login(ID.into(), ID.into()),
            login(ID.repeat(2).to_uppercase(), ID.into()),
            login(ID.repeat(2), "0123456789abcdeG".into()),
            Request::Json { payload: "{}".into(), expected: Some("".into()) },
        ] {
            assert_eq!(bad.validate(), Err("invalid_argument"));
        }
    }

    #[test]
    fn antigravity_has_a_single_bounded_stdin_envelope() {
        let import = |payload: &str, expected| Request::Antigravity {
            payload: payload.to_owned(),
            expected,
        };
        let payload = "  {\"name\":\"样例\"}\n";
        let request = import(payload, Some(ID.into()));
        assert!(request.flow() == Flow::Antigravity);
        assert_eq!(request.validate(), Ok((Duration::from_secs(90), Some(ID.into()))));
        assert_eq!(serde_json::to_value(&request).unwrap(), json!({
            "kind": "antigravity", "payload": payload, "expected": ID
        }));
        let single = import("synthetic-opaque-value", None);
        assert_eq!(serde_json::to_value(&single).unwrap(), json!({
            "kind": "antigravity", "payload": "synthetic-opaque-value", "expected": null
        }));
        assert!(import(&"x".repeat(MAX_INPUT), None).validate().is_ok());
        assert_eq!(import(&"字".repeat(MAX_INPUT / 3 + 1), None).validate(), Err("json_too_large"));
        assert_eq!(import(" \n", None).validate(), Err("json_invalid"));
        assert_eq!(import(payload, Some(ID.to_uppercase())).validate(), Err("invalid_argument"));
    }

    fn agy(input: &serde_json::Value, expected: Option<&str>) -> Outcome<String> {
        read_reply(input.to_string().as_bytes(), Flow::Antigravity, expected, |_| {
            panic!("An import must not emit device codes")
        })
    }

    #[test]
    fn antigravity_success_is_bound_to_the_request_platform_and_target() {
        let receipt = json!({
            "ok": true, "id": ID, "platform": "antigravity", "verified": true,
            "count": 2, "existing": true
        });
        let mut input = receipt.clone();
        input["private"] = json!({"ignored": "fixture"});
        assert_eq!(serde_json::from_str::<serde_json::Value>(&agy(&input, Some(ID)).unwrap()).unwrap(), receipt);
        assert_eq!(agy(&input, Some("aaaaaaaaaaaaaaaa")), Err("identity_mismatch"));
        let codex = serde_json::from_str(DONE).unwrap();
        assert_eq!(agy(&codex, None), Err("identity_mismatch"));
        for flow in [Flow::Codex, Flow::Device] {
            assert_eq!(clean_reply(input.to_string().as_bytes(), flow, None), Err("identity_mismatch"));
        }
        for (key, value) in [
            ("platform", json!(null)), ("id", json!("BAD")), ("existing", json!(1)),
            ("verified", json!(false)), ("verified", json!(null)), ("count", json!(-1)),
            ("count", json!(1.5)), ("warning", json!("timeout")), ("warning", json!("private")),
            ("error", json!("agy_ambiguous")), ("pending", json!(true)),
        ] {
            let mut bad = input.clone();
            bad[key] = value;
            assert!(agy(&bad, None).is_err());
        }
        let mut no_limits = receipt;
        no_limits["count"] = json!(0);
        no_limits["warning"] = json!("no_limits");
        let reply = agy(&no_limits, None).unwrap();
        assert_eq!(serde_json::from_str::<serde_json::Value>(&reply).unwrap(), no_limits);
    }

    #[test]
    fn only_untargeted_antigravity_can_return_an_address_only_registration() {
        let pending = json!({
            "ok": true, "id": ID, "platform": "antigravity", "verified": false,
            "pending": true, "count": 0, "existing": false
        });
        let mut input = pending.clone();
        input["email"] = json!("fixture@example.invalid");
        let response = agy(&input, None).unwrap();
        assert_eq!(serde_json::from_str::<serde_json::Value>(&response).unwrap(), pending);
        assert_eq!(agy(&input, Some(ID)), Err("agy_pending_only"));
        assert_eq!(agy(&input, Some("aaaaaaaaaaaaaaaa")), Err("identity_mismatch"));
        for (key, value) in [
            ("verified", json!(null)), ("verified", json!(true)), ("pending", json!(false)),
            ("pending", json!(null)), ("count", json!(1)), ("warning", json!("no_limits")),
            ("existing", json!(null)), ("platform", json!("codex")),
        ] {
            let mut bad = pending.clone();
            bad[key] = value;
            assert!(agy(&bad, None).is_err());
        }
        input["platform"] = json!("codex");
        for flow in [Flow::Codex, Flow::Device] {
            assert!(clean_reply(input.to_string().as_bytes(), flow, None).is_err());
        }
    }

    #[test]
    fn antigravity_errors_filter_untrusted_text() {
        for code in [
            "agy_invalid_grant", "agy_json_unsupported", "agy_invalid_token", "agy_ambiguous",
            "agy_pending_only",
        ] {
            assert_eq!(agy(&json!({"ok": false, "error": code, "private": "fixture"}), None), Err(code));
        }
        for unknown in ["agy_private", "fixture@example.invalid", "raw\noutput"] {
            assert_eq!(agy(&json!({"ok": false, "error": unknown}), None), Err("failed"));
        }
    }

    #[test]
    fn only_public_receipt_fields_and_fixed_markers_survive() {
        let incomplete = br#"{"ok":false,"error":"json_incomplete","untrusted":"private"}"#;
        assert_eq!(clean_reply(incomplete, Flow::Codex, None), Err("json_incomplete"));
        let mut input = json!({
            "ok": true, "id": ID, "platform": "codex", "verified": true, "count": 2,
            "existing": true, "warning": "no_limits", "unexpected": "fake-private-value",
            "context": { "path": "private", "stdout": ["never-forward"] }
        });
        let parse = |value: &serde_json::Value| clean_reply(value.to_string().as_bytes(), Flow::Codex, Some(ID));
        let safe: serde_json::Value = serde_json::from_str(&parse(&input).unwrap()).unwrap();
        assert_eq!(safe, json!({
            "ok": true, "id": ID, "platform": "codex", "verified": true,
            "count": 2, "existing": true, "warning": "no_limits"
        }));
        input["warning"] = json!("private_identifier");
        let safe: serde_json::Value = serde_json::from_str(&parse(&input).unwrap()).unwrap();
        assert_eq!(safe["warning"], "failed");
        assert_eq!(parse(&json!({"ok": false, "error": "other_private_value"})), Err("failed"));
        assert_eq!(parse(&json!({"ok": false, "error": "json_multiple", "path": "x"})), Err("json_multiple"));
        assert_eq!(parse(&json!({"ok": false, "error": "cleanup_failed"})), Err("cleanup_failed"));
        assert_eq!(parse(&json!({"ok": false})), Err("protocol"));
    }

    #[test]
    fn malformed_or_cross_account_results_never_count_as_success() {
        assert_eq!(clean_reply(DONE.as_bytes(), Flow::Codex, Some("aaaaaaaaaaaaaaaa")), Err("identity_mismatch"));
        let success: serde_json::Value = serde_json::from_str(DONE).unwrap();
        for (key, value) in [
            ("platform", json!("other")),
            ("id", json!(ID.to_uppercase())),
            ("id", json!("invalid")),
            ("count", json!(-1)),
            ("existing", json!(1)),
            ("error", json!("storage")),
            ("verified", json!(false)),
            ("code", json!("ABCD-1234")),
        ] {
            let mut bad = success.clone();
            bad[key] = value;
            assert!(clean_reply(bad.to_string().as_bytes(), Flow::Codex, None).is_err());
        }
    }

    #[test]
    fn only_device_mode_accepts_one_valid_standalone_code() {
        let message = "{\"code\":\"ABCD-1234\"}\r\n";
        let valid = format!("{message}{DONE}\n");
        let mut seen = Vec::new();
        let mut read = |input: &str, flow| {
            read_reply(input.as_bytes(), flow, Some(ID), |code| {
                seen.push(code);
                Ok(())
            })
        };
        assert!(read(&valid, Flow::Device).is_ok());
        assert_eq!(read(DONE, Flow::Device), Err("protocol"));
        assert!(read(&valid, Flow::Codex).is_err());
        assert!(read(&valid, Flow::Antigravity).is_err());
        for bad in [
            r#"{"code":"abcd-1234"}"#,
            r#"{"code":"ABC"}"#,
            r#"{"code":"--------"}"#,
            r#"{"code":"ABCD-12?"}"#,
            r#"{"code":"ABCDEFGHIJ-ABCDEFGHIJ"}"#,
            r#"{"code":"ABCD-1234","extra":"url"}"#,
        ] {
            assert_eq!(read(&format!("{bad}\n{DONE}"), Flow::Device), Err("protocol"));
        }
        assert_eq!(read(&format!("{message}{valid}"), Flow::Device), Err("protocol"));
        assert_eq!(seen, ["ABCD-1234", "ABCD-1234"]);
    }

    #[test]
    fn response_limit_trailing_output_and_stalled_pipes_fail_closed() {
        let ignore = |_| Ok(());
        let oversized = std::io::repeat(b'x').take((MAX_OUTPUT + 10_000) as u64);
        assert_eq!(read_reply(oversized, Flow::Codex, None, ignore), Err("protocol"));
        let extra = format!("{DONE}\nprivate\n");
        assert_eq!(read_reply(extra.as_bytes(), Flow::Codex, None, ignore), Err("protocol"));
        assert_eq!(read_reply(&b"\xff"[..], Flow::Codex, None, ignore), Err("protocol"));
        let (tx, rx) = mpsc::channel();
        tx.send(Event::Done(Ok(DONE.into()))).unwrap();
        let deadline = Instant::now() + Duration::from_millis(5);
        assert_eq!(receive(rx, deadline, None), Err("timeout"));
        let (tx, rx) = mpsc::channel();
        tx.send(Event::Written(false)).unwrap();
        assert_eq!(receive(rx, Instant::now() + Duration::from_secs(1), None), Err("request_failed"));
    }
}
