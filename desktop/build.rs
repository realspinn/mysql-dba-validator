fn main() {
    // release/build_windows.py passes the one version (backend/version.py).
    println!("cargo:rerun-if-env-changed=MDV_APP_VERSION");
    let version = std::env::var("MDV_APP_VERSION").unwrap_or_else(|_| "0.0.0".into());
    println!("cargo:rustc-env=MDV_APP_VERSION={version}");
    tauri_build::build()
}
