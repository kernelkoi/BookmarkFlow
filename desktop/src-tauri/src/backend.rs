use crate::config::{app_data_root, validate_local_proxy_url, DesktopConfig};
use serde::{Deserialize, Serialize};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter};
use tauri_plugin_notification::NotificationExt;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const MAX_AUTO_RESTARTS: u32 = 3;

#[derive(Debug, Clone, Serialize)]
pub struct BackendStatus {
    pub state: String,
    pub port: u16,
    pub api_base: String,
    pub mcp_url: String,
    pub data_dir: String,
    pub restart_count: u32,
    pub last_error: Option<String>,
}

#[derive(Debug, Deserialize)]
struct BackendHealth {
    status: String,
    schema_version: u32,
}

#[derive(Debug, Deserialize)]
struct UnreadPage {
    items: Vec<UnreadNotification>,
}

#[derive(Debug, Deserialize)]
struct UnreadNotification {
    id: i64,
    title: String,
    body: String,
    task_name: String,
}

pub struct BackendManager {
    status: Arc<Mutex<BackendStatus>>,
    child: Arc<Mutex<Option<Child>>>,
    stop_flag: Arc<AtomicBool>,
    restart_flag: Arc<AtomicBool>,
    config: Arc<Mutex<DesktopConfig>>,
}

impl BackendManager {
    pub fn new(config: Arc<Mutex<DesktopConfig>>) -> Self {
        let port = pick_loopback_port(8000);
        let data_dir = app_data_root().join("data-v4");
        let _ = std::fs::create_dir_all(&data_dir);
        let status = BackendStatus {
            state: "starting".to_string(),
            port,
            api_base: format!("http://127.0.0.1:{port}"),
            mcp_url: format!("http://127.0.0.1:{port}/agent/mcp"),
            data_dir: data_dir.to_string_lossy().to_string(),
            restart_count: 0,
            last_error: None,
        };
        Self {
            status: Arc::new(Mutex::new(status)),
            child: Arc::new(Mutex::new(None)),
            stop_flag: Arc::new(AtomicBool::new(false)),
            restart_flag: Arc::new(AtomicBool::new(false)),
            config,
        }
    }

    pub fn status(&self) -> BackendStatus {
        self.status
            .lock()
            .map(|s| s.clone())
            .unwrap_or_else(|_| BackendStatus {
                state: "crashed".to_string(),
                port: 8000,
                api_base: "http://127.0.0.1:8000".to_string(),
                mcp_url: "http://127.0.0.1:8000/agent/mcp".to_string(),
                data_dir: String::new(),
                restart_count: 0,
                last_error: Some("状态锁异常".to_string()),
            })
    }

    pub fn request_restart(&self) {
        // The supervisor owns the restart. Never report the old process as ready
        // while a restart is pending, even if its last health probe is in flight.
        if let Ok(mut st) = self.status.lock() {
            st.state = "restarting".to_string();
            self.restart_flag.store(true, Ordering::SeqCst);
        }
    }

    pub fn stop(&self) {
        self.stop_flag.store(true, Ordering::SeqCst);
        Self::kill_child(&self.child);
        if let Ok(mut st) = self.status.lock() {
            st.state = "stopped".to_string();
        }
    }

    fn kill_child(child: &Mutex<Option<Child>>) {
        if let Ok(mut guard) = child.lock() {
            if let Some(ref mut proc) = *guard {
                #[cfg(windows)]
                {
                    let pid = proc.id();
                    let mut tk = Command::new("taskkill");
                    tk.args(["/F", "/T", "/PID", &pid.to_string()])
                        .stdin(Stdio::null())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .creation_flags(CREATE_NO_WINDOW);
                    let _ = tk.status();
                }
                let _ = proc.kill();
                let _ = proc.wait();
            }
            *guard = None;
        }
    }

    pub fn start_supervisor(&self, app: AppHandle) {
        let status = Arc::clone(&self.status);
        let child_slot = Arc::clone(&self.child);
        let stop_flag = Arc::clone(&self.stop_flag);
        let restart_flag = Arc::clone(&self.restart_flag);
        let config = Arc::clone(&self.config);

        thread::Builder::new()
            .name("bookmarkflow-backend-supervisor".to_string())
            .spawn(move || {
                let http = reqwest::blocking::Client::builder()
                    .timeout(Duration::from_secs(3))
                    .redirect(reqwest::redirect::Policy::none())
                    .no_proxy()
                    .build()
                    .ok();
                let mut max_seen_id: i64 = 0;
                let mut seeded_notifs = false;
                let mut consecutive_crashes: u32 = 0;

                while !stop_flag.load(Ordering::SeqCst) {
                    let (port, data_dir) = {
                        let st = status.lock().unwrap();
                        (st.port, PathBuf::from(&st.data_dir))
                    };

                    let proxy_url = config
                        .lock()
                        .map(|c| c.fetch_proxy_url.clone())
                        .unwrap_or_default();
                    update_state(&app, &status, "starting", None);
                    // stop() must either prevent the spawn or see the new child to reap it.
                    let spawned = {
                        let mut slot = child_slot.lock().unwrap();
                        if stop_flag.load(Ordering::SeqCst) {
                            break;
                        }
                        spawn_backend_process(port, &data_dir, &proxy_url)
                            .map(|proc| *slot = Some(proc))
                    };
                    if let Err(err) = spawned {
                        consecutive_crashes += 1;
                        if consecutive_crashes > MAX_AUTO_RESTARTS {
                            update_state(&app, &status, "crashed", Some(err));
                            wait_for_manual_restart(&stop_flag, &restart_flag);
                            consecutive_crashes = 0;
                            continue;
                        }
                        update_state(&app, &status, "restarting", Some(err));
                        sleep_interruptible(&stop_flag, 2000);
                        continue;
                    }

                    // Monitor child process health and poll for native notifications.
                    let mut became_healthy = false;
                    let mut ticks: u32 = 0;
                    loop {
                        if stop_flag.load(Ordering::SeqCst) {
                            break;
                        }
                        if restart_flag.swap(false, Ordering::SeqCst) {
                            consecutive_crashes = 0;
                            update_state(&app, &status, "restarting", None);
                            Self::kill_child(&child_slot);
                            break;
                        }

                        // Check if child exited unexpectedly.
                        let exited = {
                            let mut guard = child_slot.lock().unwrap();
                            match guard.as_mut() {
                                Some(proc) => match proc.try_wait() {
                                    Ok(Some(code)) => {
                                        *guard = None;
                                        Some(format!("后端进程异常退出（退出码：{code}）"))
                                    }
                                    Ok(None) => None,
                                    Err(e) => Some(format!("检测后端进程失败：{e}")),
                                },
                                None => Some("后端进程句柄已丢失".to_string()),
                            }
                        };

                        if let Some(reason) = exited {
                            consecutive_crashes += 1;
                            if let Ok(mut st) = status.lock() {
                                st.restart_count += 1;
                            }
                            if consecutive_crashes <= MAX_AUTO_RESTARTS {
                                update_state(&app, &status, "restarting", Some(reason));
                                let backoff_ms = 1000 * (1u64 << (consecutive_crashes - 1));
                                sleep_interruptible(&stop_flag, backoff_ms);
                            } else {
                                update_state(&app, &status, "crashed", Some(reason));
                                wait_for_manual_restart(&stop_flag, &restart_flag);
                                consecutive_crashes = 0;
                            }
                            break;
                        }

                        // Poll /api/health until ready, then poll notifications every ~10s.
                        if let Some(ref client) = http {
                            if !became_healthy {
                                let health_url = format!("http://127.0.0.1:{port}/api/health");
                                let ready = client.get(&health_url).send().is_ok_and(|resp| {
                                    resp.status().is_success()
                                        && resp.json::<BackendHealth>().is_ok_and(|health| {
                                            health.status == "ok" && health.schema_version == 4
                                        })
                                });
                                if ready && update_state(&app, &status, "running", None) {
                                    became_healthy = true;
                                    consecutive_crashes = 0;
                                }
                            } else if ticks % 10 == 0 {
                                let enabled = config
                                    .lock()
                                    .map(|c| c.native_notifications)
                                    .unwrap_or(true);
                                if enabled {
                                    poll_native_notifications(
                                        &app,
                                        client,
                                        port,
                                        &mut max_seen_id,
                                        &mut seeded_notifs,
                                    );
                                }
                            }
                        }

                        ticks = ticks.wrapping_add(1);
                        sleep_interruptible(&stop_flag, 1000);
                    }
                }
            })
            .ok();
    }
}

fn update_state(
    app: &AppHandle,
    status: &Arc<Mutex<BackendStatus>>,
    new_state: &str,
    last_error: Option<String>,
) -> bool {
    let snapshot = {
        let mut st = status.lock().unwrap();
        if new_state == "running" && st.state != "starting" {
            return false;
        }
        st.state = new_state.to_string();
        st.last_error = last_error;
        st.clone()
    };
    let _ = app.emit("backend-status-changed", snapshot);
    true
}

fn poll_native_notifications(
    app: &AppHandle,
    client: &reqwest::blocking::Client,
    port: u16,
    max_seen_id: &mut i64,
    seeded: &mut bool,
) {
    let url =
        format!("http://127.0.0.1:{port}/api/insights/notifications?unread_only=true&limit=5");
    let Ok(resp) = client.get(&url).send() else {
        return;
    };
    if !resp.status().is_success() {
        return;
    }
    let Ok(page) = resp.json::<UnreadPage>() else {
        return;
    };
    if !*seeded {
        for item in &page.items {
            if item.id > *max_seen_id {
                *max_seen_id = item.id;
            }
        }
        *seeded = true;
        return;
    }
    for item in page.items.iter().rev() {
        if item.id > *max_seen_id {
            *max_seen_id = item.id;
            let summary = if item.body.is_empty() {
                item.task_name.clone()
            } else {
                format!("{} · {}", item.task_name, item.body)
            };
            let _ = app
                .notification()
                .builder()
                .title(&item.title)
                .body(&summary)
                .show();
        }
    }
}

fn pick_loopback_port(preferred: u16) -> u16 {
    if TcpListener::bind(("127.0.0.1", preferred)).is_ok() {
        return preferred;
    }
    TcpListener::bind(("127.0.0.1", 0))
        .and_then(|l| l.local_addr())
        .map(|a| a.port())
        .unwrap_or(preferred)
}

fn spawn_backend_process(port: u16, data_dir: &Path, proxy_url: &str) -> Result<Child, String> {
    let mut cmd = resolve_sidecar_command(port)?;
    cmd.env("BOOKMARKFLOW_HOST", "127.0.0.1")
        .env("BOOKMARKFLOW_PORT", port.to_string())
        .env("BOOKMARKFLOW_DATA_DIR", data_dir)
        .env("BOOKMARKFLOW_INSIGHTS_ENABLED", "true")
        .env("BOOKMARKFLOW_MONITOR_SCHEDULER_ENABLED", "true")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    if let Ok(valid_proxy) = validate_local_proxy_url(proxy_url) {
        if !valid_proxy.is_empty() {
            cmd.env("BOOKMARKFLOW_FETCH_PROXY", valid_proxy);
        } else {
            cmd.env_remove("BOOKMARKFLOW_FETCH_PROXY");
        }
    } else {
        cmd.env_remove("BOOKMARKFLOW_FETCH_PROXY");
    }

    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    cmd.spawn()
        .map_err(|e| format!("无法启动 BookmarkFlow 后端进程：{e}"))
}

fn resolve_sidecar_command(port: u16) -> Result<Command, String> {
    // 1. Packaged sidecar binary adjacent to the desktop executable.
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            for candidate in [
                dir.join("bookmarkflow-backend.exe"),
                dir.join("binaries").join("bookmarkflow-backend.exe"),
            ] {
                if candidate.is_file() {
                    let mut cmd = Command::new(candidate);
                    cmd.args(["--host", "127.0.0.1", "--port", &port.to_string()]);
                    return Ok(cmd);
                }
            }
        }
    }

    // 2. Development fallback: run backend via `uv run --directory backend python -m app`.
    let mut cmd = Command::new("uv");
    cmd.args([
        "run",
        "--directory",
        "backend",
        "python",
        "-m",
        "app",
        "--host",
        "127.0.0.1",
        "--port",
        &port.to_string(),
    ]);
    Ok(cmd)
}

fn sleep_interruptible(stop: &AtomicBool, total_ms: u64) {
    let step = 100u64;
    let mut elapsed = 0u64;
    while elapsed < total_ms && !stop.load(Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(step.min(total_ms - elapsed)));
        elapsed += step;
    }
}

fn wait_for_manual_restart(stop: &AtomicBool, restart: &AtomicBool) {
    while !stop.load(Ordering::SeqCst) && !restart.swap(false, Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(250));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn pick_loopback_port_falls_back_when_preferred_is_busy() {
        let occupied = TcpListener::bind(("127.0.0.1", 0)).expect("bind ephemeral port");
        let busy_port = occupied.local_addr().expect("local addr").port();

        let picked = pick_loopback_port(busy_port);
        assert_ne!(picked, busy_port);
        assert!(picked > 0);
        drop(occupied);
    }

    #[test]
    fn request_restart_and_stop_update_status_and_flags() {
        let manager = BackendManager {
            status: Arc::new(Mutex::new(BackendStatus {
                state: "starting".to_string(),
                port: 18080,
                api_base: "http://127.0.0.1:18080".to_string(),
                mcp_url: "http://127.0.0.1:18080/agent/mcp".to_string(),
                data_dir: String::new(),
                restart_count: 0,
                last_error: None,
            })),
            child: Arc::new(Mutex::new(None)),
            stop_flag: Arc::new(AtomicBool::new(false)),
            restart_flag: Arc::new(AtomicBool::new(false)),
            config: Arc::new(Mutex::new(DesktopConfig::default())),
        };

        assert_eq!(manager.status().state, "starting");
        manager.request_restart();
        assert_eq!(manager.status().state, "restarting");
        assert!(manager.restart_flag.load(Ordering::SeqCst));

        manager.stop();
        assert_eq!(manager.status().state, "stopped");
        assert!(manager.stop_flag.load(Ordering::SeqCst));
    }

    #[test]
    fn sleep_interruptible_exits_immediately_when_stopped() {
        let stop = AtomicBool::new(true);
        let started = Instant::now();
        sleep_interruptible(&stop, 5_000);
        assert!(started.elapsed() < Duration::from_millis(200));
    }

    #[test]
    fn wait_for_manual_restart_consumes_restart_flag_and_exits() {
        let stop = AtomicBool::new(false);
        let restart = AtomicBool::new(true);
        let started = Instant::now();
        wait_for_manual_restart(&stop, &restart);
        assert!(started.elapsed() < Duration::from_millis(200));
        assert!(!restart.load(Ordering::SeqCst));
    }
}
