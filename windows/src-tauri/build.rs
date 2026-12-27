fn main() {
    // The Windows resource compiler embeds the ICO in the executable. A branding
    // change alone must invalidate its output, even when tauri.conf.json is unchanged.
    println!("cargo:rerun-if-changed=icons-ql/icon.ico");
    tauri_build::build()
}
