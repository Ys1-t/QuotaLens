use std::ffi::{OsStr, OsString};
use std::os::windows::ffi::OsStringExt;
use std::path::Path;
use std::ptr::{null, null_mut};
use windows_sys::core::w;
use windows_sys::Win32::{
    Foundation::{CloseHandle, HWND},
    System::Threading::{
        OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32,
        PROCESS_QUERY_LIMITED_INFORMATION,
    },
    UI::WindowsAndMessaging::{
        FindWindowExW, GetWindowTextW, GetWindowThreadProcessId, MessageBoxW, IDRETRY,
        MB_ICONINFORMATION, MB_RETRYCANCEL,
    },
};

const OLD_TITLE: &str = "余量 · QuotaLens";
const FIRST_STANDALONE: &str = "余量 · QuotaLens 独立版";
const OLD_TITLES: [&str; 18] = [
    OLD_TITLE,
    FIRST_STANDALONE,
    "余量 · QuotaLens 独立版 2.0",
    "余量 · QuotaLens 独立版 2.1",
    "余量 · QuotaLens 独立版 2.2",
    "余量 · QuotaLens 独立版 2.3",
    "余量 · QuotaLens 独立版 2.4",
    "余量 · QuotaLens 独立版 2.5",
    "余量 · QuotaLens 独立版 2.6",
    "余量 · QuotaLens 独立版 2.7",
    "余量 · QuotaLens 独立版 2.8",
    "余量 · QuotaLens 独立版 2.9",
    "余量 · QuotaLens 独立版 3.0",
    "余量 · QuotaLens 独立版 3.0.1",
    "余量 · QuotaLens 独立版 3.0.2",
    "余量 · QuotaLens 独立版 3.0.3",
    "余量 · QuotaLens 独立版 3.1.0",
    "余量 · QuotaLens 独立版 3.1.1",
];

fn exact_old_title(title: &[u16]) -> bool {
    OLD_TITLES.iter().any(|s| title.iter().copied().eq(s.encode_utf16()))
}

fn is_quotalens(path: &Path) -> bool {
    // An in-place upgrade can leave an old window running at the same path.
    path.is_absolute()
        && path
            .file_name()
            .and_then(OsStr::to_str)
            .is_some_and(|name| name.eq_ignore_ascii_case("QuotaLens.exe"))
}

fn old_window_running() -> bool {
    OLD_TITLES.into_iter().any(find_older_edition)
}

fn find_older_edition(caption: &str) -> bool {
    let wanted: Vec<u16> = caption.encode_utf16().chain([0]).collect();
    // Explorer can own a proxy with the same caption ahead of the application.
    // Walk every matching top-level window, including ones hidden in the tray.
    let mut after = null_mut();
    let mut seen = Vec::new();
    loop {
        // SAFETY: wanted is NUL-terminated. The previous HWND is only a search cursor.
        let hwnd = unsafe { FindWindowExW(null_mut(), after, null(), wanted.as_ptr()) };
        if hwnd.is_null() || seen.contains(&hwnd) {
            return false;
        }
        if matches_old_window(hwnd) {
            return true;
        }
        seen.push(hwnd);
        after = hwnd;
    }
}

fn matches_old_window(hwnd: HWND) -> bool {
    // SAFETY: All buffers live through their calls. Only the process owning the
    // matching window is opened, with query-only access. No handles are retained.
    unsafe {
        // FindWindowExW ignores case. Verify the exact caption before querying the process.
        let mut title = [0u16; 64];
        let n = GetWindowTextW(hwnd, title.as_mut_ptr(), title.len() as i32);
        if n <= 0 || !exact_old_title(&title[..n as usize]) {
            return false;
        }
        let mut pid = 0;
        if GetWindowThreadProcessId(hwnd, &mut pid) == 0 || pid == 0 || pid == std::process::id() {
            return false;
        }
        let mut image = vec![0u16; 32768];
        let mut len = image.len() as u32;
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if process.is_null() {
            return false;
        }
        let ok = QueryFullProcessImageNameW(process, PROCESS_NAME_WIN32, image.as_mut_ptr(), &mut len);
        CloseHandle(process);
        if ok == 0 || len == 0 || len as usize > image.len() {
            return false;
        }
        let path = OsString::from_wide(&image[..len as usize]);
        let mut owner = 0;
        is_quotalens(Path::new(&path))
            && GetWindowThreadProcessId(hwnd, &mut owner) != 0
            && owner == pid
    }
}

fn prompt_retry() -> bool {
    // SAFETY: Both literals are null-terminated UTF-16, with no owner window.
    unsafe {
        MessageBoxW(
            null_mut(),
            w!("旧版 QuotaLens 仍在运行。\n\n请右键单击系统托盘中的 QuotaLens 图标，选择“退出”，再点击“重试”打开独立版。关闭窗口只会将旧版隐藏到托盘。\n\n选择“取消”只会停止本次启动，旧版会继续运行。"),
            w!("QuotaLens 独立版 3.1.2"),
            MB_RETRYCANCEL | MB_ICONINFORMATION,
        ) == IDRETRY
    }
}

fn check_start(
    autostart: bool,
    mut old_running: impl FnMut() -> bool,
    mut retry: impl FnMut() -> bool,
) -> bool {
    if autostart {
        return true;
    }
    while old_running() {
        if !retry() {
            return false;
        }
    }
    true
}

pub fn allow_start() -> bool {
    let autostart = std::env::args_os().skip(1).any(|arg| arg == "--autostart");
    check_start(autostart, old_window_running, prompt_retry)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_exact_old_caption() {
        let matches = |s: &str| exact_old_title(&s.encode_utf16().collect::<Vec<_>>());
        assert!(matches("余量 · QuotaLens"));
        assert!(matches("余量 · QuotaLens 独立版"));
        assert!(matches("余量 · QuotaLens 独立版 2.0"));
        assert!(matches("余量 · QuotaLens 独立版 2.1"));
        assert!(matches("余量 · QuotaLens 独立版 2.2"));
        assert!(matches("余量 · QuotaLens 独立版 2.3"));
        assert!(matches("余量 · QuotaLens 独立版 2.4"));
        assert!(matches("余量 · QuotaLens 独立版 2.5"));
        assert!(matches("余量 · QuotaLens 独立版 2.6"));
        assert!(matches("余量 · QuotaLens 独立版 2.7"));
        assert!(matches("余量 · QuotaLens 独立版 2.8"));
        assert!(matches("余量 · QuotaLens 独立版 2.9"));
        assert!(matches("余量 · QuotaLens 独立版 3.0"));
        assert!(matches("余量 · QuotaLens 独立版 3.0.1"));
        assert!(matches("余量 · QuotaLens 独立版 3.0.2"));
        assert!(matches("余量 · QuotaLens 独立版 3.0.3"));
        assert!(matches("余量 · QuotaLens 独立版 3.1.0"));
        assert!(matches("余量 · QuotaLens 独立版 3.1.1"));
        assert!(!matches("余量 · QuotaLens 独立版 3.1.2"));
        assert!(!matches("余量 · quotalens"));
        assert!(!matches("QuotaLens"));
    }

    #[test]
    fn accepts_any_install_location_but_requires_exact_executable_name() {
        assert!(is_quotalens(Path::new(r"D:\ExampleApps\QuotaLens-Calendar\QuotaLens.exe")));
        assert!(is_quotalens(Path::new(r"C:\工具\QUOTALENS.EXE")));
        assert!(!is_quotalens(Path::new(r"QuotaLens.exe")));
        assert!(!is_quotalens(Path::new(r"D:\QuotaLens.exe\Other.exe")));
        assert!(!is_quotalens(Path::new(r"D:\QuotaLens.exe.bak")));
    }

    #[test]
    fn autostart_skips_check_and_manual_launch_without_conflict_is_silent() {
        assert!(check_start(true, || panic!(), || panic!()));
        assert!(check_start(false, || false, || panic!()));
    }

    #[test]
    fn retry_rechecks_until_old_window_is_gone() {
        let mut checks = [true, true, false].into_iter();
        let mut prompts = 0;
        assert!(check_start(false, || checks.next().unwrap(), || {
            prompts += 1;
            true
        }));
        assert_eq!(prompts, 2);
    }

    #[test]
    fn cancel_aborts_new_launch() {
        assert!(!check_start(false, || true, || false));
    }
}
