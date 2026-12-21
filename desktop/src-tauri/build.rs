fn main() {
    // 图标变更时强制重新生成 Windows 资源，避免沿用旧的内嵌图标。
    println!("cargo:rerun-if-changed=icons");
    tauri_build::build()
}
