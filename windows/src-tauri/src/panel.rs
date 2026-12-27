//! 常规主窗口和独立托盘快捷面板，各自保留对应的窗口行为。

use crate::background::Background;
use crate::{
    placement::{quick_placement, Bounds},
    store,
};
use serde::{Deserialize, Serialize};
use std::sync::{atomic::Ordering, Mutex};
use std::time::{Duration, Instant};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, Rect, WebviewWindowBuilder,
    WindowEvent,
};

// 沿用原窗口标签，保留现有 WebView 偏好和权限配置。
pub const LABEL: &str = "panel";
pub const QUICK_LABEL: &str = "quick";
const PREFS_FILE: &str = "windows-ui.json";

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TrayAction {
    #[default]
    Quick,
    Window,
}

#[derive(Default)]
pub struct SurfaceState {
    main: Mutex<MainState>,
    quick: Mutex<QuickState>,
    action: Mutex<TrayAction>,
}

#[derive(Default)]
struct QuickState {
    tray: Option<Bounds>,
    blurred_at: Option<Instant>,
    creating: bool,
    requested: bool,
    pending_rect: Option<Rect>,
    hidden_at: Option<Instant>,
    release_pending: bool,
}

impl SurfaceState {
    pub fn load() -> Self {
        let action = store::read_tokei_file(PREFS_FILE.into())
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
            .and_then(|v| v.get("tray_action").cloned())
            .and_then(|v| serde_json::from_value(v).ok())
            .unwrap_or_default();
        Self {
            action: Mutex::new(action),
            ..Default::default()
        }
    }
}

#[tauri::command]
pub fn get_tray_click_action(state: tauri::State<'_, SurfaceState>) -> TrayAction {
    *state.action.lock().unwrap_or_else(|e| e.into_inner())
}

#[tauri::command]
pub fn set_tray_click_action(
    app: AppHandle,
    state: tauri::State<'_, SurfaceState>,
    action: TrayAction,
) -> Result<TrayAction, String> {
    let mut selected = state.action.lock().unwrap_or_else(|e| e.into_inner());
    let mut prefs = match store::read_tokei_file(PREFS_FILE.into())? {
        Some(text) => serde_json::from_str::<serde_json::Map<String, serde_json::Value>>(&text)
            .map_err(|e| e.to_string())?,
        None => serde_json::Map::new(),
    };
    prefs.insert(
        "tray_action".into(),
        serde_json::to_value(action).map_err(|e| e.to_string())?,
    );
    store::write_tokei_file(
        PREFS_FILE.into(),
        serde_json::to_string_pretty(&prefs).map_err(|e| e.to_string())?,
    )?;
    *selected = action;
    hide_quick(&app);
    Ok(action)
}

pub fn tray_click(app: &AppHandle, rect: Rect) {
    match get_tray_click_action(app.state::<SurfaceState>()) {
        TrayAction::Window => show(app),
        TrayAction::Quick => toggle_quick(app, rect),
    }
}

#[derive(Default)]
struct MainState {
    creating: bool,
    ready: bool,
    pending: Option<Navigation>,
}

impl MainState {
    // The WebView can install its listeners before the native creation
    // callback runs. Whichever side finishes last delivers the newest route.
    fn take_ready_route(&mut self) -> Option<Navigation> {
        if self.ready && !self.creating {
            self.pending.take()
        } else {
            None
        }
    }

    fn finish_creation(&mut self, success: bool) -> Option<Navigation> {
        self.creating = false;
        if !success {
            self.ready = false;
            self.pending = None;
        }
        self.take_ready_route()
    }
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Navigation {
    page: &'static str,
    range: Option<String>,
    account: Option<String>,
}

pub fn bind_main(window: &tauri::WebviewWindow) {
    let app = window.app_handle().clone();
    window.on_window_event(move |event| match event {
        WindowEvent::CloseRequested { api, .. } => {
            api.prevent_close();
            hide(&app);
        }
        WindowEvent::Destroyed => {
            app.state::<Background>()
                .panel_visible
                .store(false, Ordering::Release);
            app.state::<SurfaceState>()
                .main
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .ready = false;
        }
        _ => {}
    });
}

fn reveal(app: &AppHandle, pending: Option<Navigation>) {
    let Some(window) = app.get_webview_window(LABEL) else {
        return;
    };
    app.state::<Background>()
        .panel_visible
        .store(true, Ordering::Release);
    let _ = window.show();
    if window.is_minimized().unwrap_or(false) {
        let _ = window.unminimize();
    }
    let _ = window.set_focus();
    let _ = app.emit_to(LABEL, "tokei://panel-shown", ());
    if let Some(target) = pending {
        let _ = app.emit_to(LABEL, "quotalens://navigate", target);
    }
}

fn navigate(app: &AppHandle, route: Option<Navigation>) {
    hide_quick(app);
    let state = app.state::<SurfaceState>();
    let mut main = state.main.lock().unwrap_or_else(|e| e.into_inner());
    if route.is_some() {
        main.pending = route;
    }
    if main.creating {
        return;
    }
    if app.get_webview_window(LABEL).is_some() {
        let pending = main.take_ready_route();
        drop(main);
        reveal(app, pending);
        return;
    }
    main.creating = true;
    main.ready = false;
    drop(main);
    let handle = app.clone();
    std::thread::spawn(move || {
        let result = handle
            .config()
            .app
            .windows
            .iter()
            .find(|w| w.label == LABEL)
            .ok_or(tauri::Error::WindowNotFound)
            .and_then(|config| WebviewWindowBuilder::from_config(&handle, config)?.build());
        if let Ok(window) = &result {
            bind_main(window);
        }
        let ready = handle.clone();
        let _ = handle.run_on_main_thread(move || {
            let pending = ready
                .state::<SurfaceState>()
                .main
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .finish_creation(result.is_ok());
            if result.is_ok() {
                reveal(&ready, pending);
            } else if let Some(tray) = ready.tray_by_id("main") {
                let _ = tray.set_tooltip(Some("QuotaLens · 打开窗口失败，请重试"));
            }
        });
    });
}

pub fn show(app: &AppHandle) {
    navigate(app, None);
}
pub fn settings(app: &AppHandle) {
    navigate(
        app,
        Some(Navigation {
            page: "settings",
            range: None,
            account: None,
        }),
    );
}
pub fn accounts(app: &AppHandle, account: Option<String>) {
    navigate(
        app,
        Some(Navigation {
            page: "accountQuotas",
            range: None,
            account,
        }),
    );
}

#[tauri::command]
pub fn panel_ready(
    window: tauri::WebviewWindow,
    state: tauri::State<'_, SurfaceState>,
) -> Option<Navigation> {
    if window.label() != LABEL {
        return None;
    }
    let mut main = state.main.lock().unwrap_or_else(|e| e.into_inner());
    main.ready = true;
    main.take_ready_route()
}

#[tauri::command]
pub fn open_account_window(app: AppHandle, account: Option<String>) -> Result<(), String> {
    if account
        .as_deref()
        .is_some_and(|id| !crate::background::valid_id(id))
    {
        return Err("Invalid account".into());
    }
    accounts(&app, account);
    Ok(())
}

#[tauri::command]
pub fn open_main_window(app: AppHandle, range: Option<String>) -> Result<(), String> {
    if range.as_deref().is_some_and(|range| {
        !["today", "yesterday", "week", "last_week", "month", "year"].contains(&range)
    }) {
        return Err("Unknown time range".into());
    }
    let page = if range.is_some() { "cards" } else { "accounts" };
    navigate(
        &app,
        Some(Navigation {
            page,
            range,
            account: None,
        }),
    );
    Ok(())
}

// The frontend requests release only after checking for unsaved forms and
// running actions. Check native visibility again on the UI thread after delay.
#[tauri::command]
pub fn release_hidden_panel(window: tauri::WebviewWindow, app: AppHandle) {
    if window.label() != LABEL {
        return;
    }
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        let service = handle.state::<Background>();
        if !service.light() || service.visible() || window.is_visible().unwrap_or(true) {
            return;
        }
        let state = handle.state::<SurfaceState>();
        if state
            .main
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .creating
        {
            return;
        }
        let _ = window.destroy();
    });
}

#[tauri::command]
pub fn hide_quick_panel(app: AppHandle) {
    hide_quick(&app);
}

#[tauri::command]
pub fn open_quick_panel(app: AppHandle) {
    show_quick(&app, None);
}

#[tauri::command]
pub fn quick_panel_visible(app: AppHandle) -> bool {
    app.get_webview_window(QUICK_LABEL)
        .is_some_and(|window| window.is_visible().unwrap_or(false))
}

pub fn hide_quick(app: &AppHandle) {
    let state = app.state::<SurfaceState>();
    let mut quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
    quick.requested = false;
    if quick.hidden_at.is_some() {
        return;
    }
    let Some(window) = app.get_webview_window(QUICK_LABEL) else {
        return;
    };
    let at = Instant::now();
    quick.hidden_at = Some(at);
    drop(quick);
    let _ = app.emit_to(QUICK_LABEL, "quotalens://quick-hidden", ());
    let _ = window.hide();
    let _ = app.emit_to(LABEL, "tokei://quick-visible", false);
    schedule_quick_release(app);
}

// At most one delayed release, including rapid tray clicks. Re-evaluate the
// last hide time on the UI thread so a reopened popup cannot be destroyed.
pub fn schedule_quick_release(app: &AppHandle) {
    if !app.state::<Background>().light() {
        return;
    }
    let state = app.state::<SurfaceState>();
    let mut quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
    let Some(at) = quick.hidden_at else {
        return;
    };
    if quick.requested || quick.release_pending {
        return;
    }
    quick.release_pending = true;
    drop(quick);
    let handle = app.clone();
    let delay = Duration::from_secs(15).saturating_sub(at.elapsed());
    tauri::async_runtime::spawn_blocking(move || {
        std::thread::sleep(delay);
        let target = handle.clone();
        let _ = handle.run_on_main_thread(move || {
            let state = target.state::<SurfaceState>();
            let mut quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
            quick.release_pending = false;
            if quick.requested || quick.hidden_at.is_none() || !target.state::<Background>().light()
            {
                return;
            }
            if quick.hidden_at != Some(at) || quick.creating {
                if quick.creating {
                    quick.hidden_at = Some(Instant::now());
                }
                drop(quick);
                schedule_quick_release(&target);
                return;
            }
            quick.hidden_at = None;
            drop(quick);
            if let Some(window) = target.get_webview_window(QUICK_LABEL) {
                if !window.is_visible().unwrap_or(true) {
                    let _ = window.destroy();
                }
            }
        });
    });
}

pub fn quick_blurred(app: &AppHandle) {
    if !quick_panel_visible(app.clone()) {
        return;
    }
    let state = app.state::<SurfaceState>();
    state
        .quick
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .blurred_at = Some(Instant::now());
    hide_quick(app);
}

fn toggle_quick(app: &AppHandle, rect: Rect) {
    let state = app.state::<SurfaceState>();
    let quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
    let just_blurred = quick
        .blurred_at
        .is_some_and(|time| time.elapsed() < Duration::from_millis(300));
    let requested = quick.requested;
    drop(quick);
    if requested || quick_panel_visible(app.clone()) || just_blurred {
        hide_quick(app);
        return;
    }
    show_quick(app, Some(rect));
}

pub fn show_quick(app: &AppHandle, rect: Option<Rect>) {
    {
        let state = app.state::<SurfaceState>();
        let mut quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
        quick.requested = true;
        quick.hidden_at = None;
        if rect.is_some() {
            quick.pending_rect = rect;
        }
        if app.get_webview_window(QUICK_LABEL).is_none() {
            if quick.creating {
                return;
            }
            quick.creating = true;
            drop(quick);
            let handle = app.clone();
            // WebView2 creation must run outside synchronous command/event handlers.
            std::thread::spawn(move || {
                let result = create_quick(&handle);
                let state = handle.state::<SurfaceState>();
                state
                    .quick
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .creating = false;
                let ready = handle.clone();
                let _ = handle.run_on_main_thread(move || {
                    let state = ready.state::<SurfaceState>();
                    let quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
                    if !quick.requested {
                        drop(quick);
                        hide_quick(&ready);
                        return;
                    }
                    drop(quick);
                    if result.is_ok() {
                        show_ready_quick(&ready);
                    } else {
                        show(&ready);
                    }
                });
            });
            return;
        }
    }
    show_ready_quick(app);
}

fn create_quick(app: &AppHandle) -> tauri::Result<()> {
    let config = app
        .config()
        .app
        .windows
        .iter()
        .find(|config| config.label == QUICK_LABEL)
        .ok_or_else(|| tauri::Error::WindowNotFound)?;
    let window = WebviewWindowBuilder::from_config(app, config)?.build()?;
    let handle = app.clone();
    window.on_window_event(move |event| match event {
        WindowEvent::Focused(false) => quick_blurred(&handle),
        WindowEvent::CloseRequested { api, .. } => {
            api.prevent_close();
            hide_quick(&handle);
        }
        _ => {}
    });
    Ok(())
}

fn show_ready_quick(app: &AppHandle) {
    let Some(window) = app.get_webview_window(QUICK_LABEL) else {
        return;
    };
    let state = app.state::<SurfaceState>();
    let mut quick = state.quick.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(rect) = quick.pending_rect.take() {
        let scale = window.scale_factor().unwrap_or(1.0);
        let position = rect.position.to_physical::<f64>(scale);
        let size = rect.size.to_physical::<f64>(scale);
        quick.tray = Some(Bounds {
            x: position.x,
            y: position.y,
            width: size.width,
            height: size.height,
        });
    }
    let tray = quick.tray;
    quick.blurred_at = None;
    drop(quick);
    let monitor = tray
        .and_then(|rect| {
            window
                .monitor_from_point(rect.x + rect.width / 2.0, rect.y + rect.height / 2.0)
                .ok()
                .flatten()
        })
        .or_else(|| window.primary_monitor().ok().flatten());
    if let Some(monitor) = monitor {
        let work = monitor.work_area();
        let place = quick_placement(
            Bounds {
                x: work.position.x as f64,
                y: work.position.y as f64,
                width: work.size.width as f64,
                height: work.size.height as f64,
            },
            monitor.scale_factor(),
            tray,
        );
        let _ = window.set_position(PhysicalPosition::new(place.x, place.y));
        let _ = window.set_size(PhysicalSize::new(place.width, place.height));
        let _ = window.set_position(PhysicalPosition::new(place.x, place.y));
    }
    let _ = window.show();
    let _ = window.set_focus();
    let _ = app.emit_to(QUICK_LABEL, "quotalens://quick-shown", ());
    let _ = app.emit_to(LABEL, "tokei://quick-visible", true);
}

pub fn hide(app: &AppHandle) {
    app.state::<Background>()
        .panel_visible
        .store(false, Ordering::Release);
    if let Some(window) = app.get_webview_window(LABEL) {
        let _ = app.emit_to(LABEL, "tokei://panel-hidden", ());
        let _ = window.hide();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn creating_main() -> MainState {
        MainState {
            creating: true,
            ready: false,
            pending: Some(Navigation {
                page: "settings",
                range: None,
                account: None,
            }),
        }
    }

    #[test]
    fn early_listener_receives_latest_route_once_after_creation() {
        let mut main = creating_main();
        main.ready = true;
        assert!(main.take_ready_route().is_none());
        main.pending = Some(Navigation {
            page: "accountQuotas",
            range: None,
            account: Some("aaaabbbbccccdddd".into()),
        });
        let target = main.finish_creation(true).unwrap();
        assert_eq!(target.page, "accountQuotas");
        assert_eq!(target.account.as_deref(), Some("aaaabbbbccccdddd"));
        assert!(main.take_ready_route().is_none());
    }

    #[test]
    fn late_listener_consumes_route_once_and_failure_clears_old_target() {
        let mut main = creating_main();
        assert!(main.finish_creation(true).is_none());
        main.ready = true;
        assert_eq!(main.take_ready_route().unwrap().page, "settings");
        assert!(main.take_ready_route().is_none());

        let mut failed = creating_main();
        failed.ready = true;
        assert!(failed.finish_creation(false).is_none());
        assert!(!failed.ready && !failed.creating);
        failed.ready = true;
        assert!(failed.take_ready_route().is_none());
    }
}
