// Prevents additional console window on Windows in release, DO NOT REMOVE!!
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(windows)]
mod edition_guard;

fn main() {
    // Check before the single-instance plugin can forward this launch to an older build.
    #[cfg(windows)]
    if !edition_guard::allow_start() {
        return;
    }
    tokei_lib::run()
}
