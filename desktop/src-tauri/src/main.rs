#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod config;
mod export;

use backend::{BackendManager, BackendStatus};
use base64::Engine as _;
use config::{
    load_config, save_config, validate_export_dir, validate_local_proxy_url, DesktopConfig,
};
use export::SavedExport;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State, WindowEvent};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_notification::NotificationExt;

struct AppState {
    backend: BackendManager,
    config: Arc<Mutex<DesktopConfig>>,
}

#[tauri::command]
fn get_backend_status(state: State<'_, AppState>) -> BackendStatus {
    state.backend.status()
}

#[tauri::command]
fn restart_backend(state: State<'_, AppState>) -> BackendStatus {
    state.backend.request_restart();
    state.backend.status()
}

#[tauri::command]
fn get_desktop_config(state: State<'_, AppState>) -> DesktopConfig {
    state.config.lock().map(|c| c.clone()).unwrap_or_default()
}

#[tauri::command]
fn set_desktop_config(
    app: AppHandle,
    state: State<'_, AppState>,
    mut next: DesktopConfig,
) -> Result<DesktopConfig, String> {
    next.fetch_proxy_url = validate_local_proxy_url(&next.fetch_proxy_url)?;
    next.export_dir = validate_export_dir(&next.export_dir)?;
    let autostart_mgr = app.autolaunch();
    if next.autostart {
        let _ = autostart_mgr.enable();
    } else {
        let _ = autostart_mgr.disable();
    }
    save_config(&next)?;
    if let Ok(mut guard) = state.config.lock() {
        *guard = next.clone();
    }
    Ok(next)
}

fn system_download_dir(app: &AppHandle) -> PathBuf {
    if let Ok(dir) = app.path().download_dir() {
        return dir;
    }
    if let Ok(home) = app.path().home_dir() {
        return home.join("Downloads");
    }
    std::env::temp_dir()
}

#[tauri::command]
fn get_default_export_dir(app: AppHandle) -> String {
    system_download_dir(&app).to_string_lossy().to_string()
}

#[tauri::command]
async fn pick_export_dir(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Option<String>, String> {
    let current = state
        .config
        .lock()
        .map(|c| c.export_dir.clone())
        .unwrap_or_default();
    let mut dialog = app.dialog().file().set_title("选择导出默认文件夹");
    if !current.is_empty() {
        dialog = dialog.set_directory(&current);
    }
    let picked = dialog.blocking_pick_folder();
    Ok(picked
        .and_then(|folder| folder.into_path().ok())
        .map(|path| path.to_string_lossy().to_string()))
}

#[tauri::command]
fn save_export_file(
    app: AppHandle,
    state: State<'_, AppState>,
    filename: String,
    contents_base64: String,
) -> Result<SavedExport, String> {
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(contents_base64.as_bytes())
        .map_err(|_| "导出内容编码无效，请重试".to_string())?;
    let configured = state
        .config
        .lock()
        .map(|c| c.export_dir.clone())
        .unwrap_or_default();
    let dir = if configured.trim().is_empty() {
        system_download_dir(&app)
    } else {
        PathBuf::from(configured.trim())
    };
    export::save_file(&dir, &filename, &bytes)
}

#[tauri::command]
fn send_test_notification(app: AppHandle) -> Result<(), String> {
    app.notification()
        .builder()
        .title("BookmarkFlow 桌面通知")
        .body("Windows 原生通知通道工作正常，网站监控变化将自动推送到此。")
        .show()
        .map_err(|e| format!("发送原生通知失败：{e}"))
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn main() {
    let initial_config = Arc::new(Mutex::new(load_config()));
    let backend = BackendManager::new(Arc::clone(&initial_config));
    let app_state = AppState {
        backend,
        config: Arc::clone(&initial_config),
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            None,
        ))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            get_backend_status,
            restart_backend,
            get_desktop_config,
            set_desktop_config,
            get_default_export_dir,
            pick_export_dir,
            save_export_file,
            send_test_notification,
        ])
        .setup(|app| {
            let handle = app.handle().clone();
            let state = app.state::<AppState>();
            state.backend.start_supervisor(handle.clone());

            let open_item =
                MenuItem::with_id(app, "open", "打开 BookmarkFlow", true, None::<&str>)?;
            let restart_item =
                MenuItem::with_id(app, "restart", "重启后端服务", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出应用", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_item, &restart_item, &quit_item])?;

            let mut tray_builder = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("BookmarkFlow · 智能书签与网站监控")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "open" => show_main_window(app),
                    "restart" => {
                        let st = app.state::<AppState>();
                        st.backend.request_restart();
                    }
                    "quit" => {
                        let st = app.state::<AppState>();
                        st.backend.stop();
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                });

            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            tray_builder.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<AppState>();
                let close_to_tray = state.config.lock().map(|c| c.close_to_tray).unwrap_or(true);
                if close_to_tray {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("BookmarkFlow 桌面端初始化失败");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            let state = app_handle.state::<AppState>();
            state.backend.stop();
        }
    });
}
