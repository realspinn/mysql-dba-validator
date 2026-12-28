//! MySQL DBA Validator's Windows desktop window.
//!
//! The engine is the existing Python backend, run from the Console executable beside this
//! one (`--desktop-backend`, release/launcher.py). It listens on a loopback port it picks
//! itself and answers only requests carrying this run's token. The window shows
//! http://mdv.localhost/, a scheme handled here: each request is forwarded to the backend
//! with the token added, so the page never sees the token, its origin (and so its saved
//! settings) stays the same whatever the port is, and no cross-origin access is needed.
//! The page is given no Tauri capability and there are no commands.
#![cfg_attr(not(test), windows_subsystem = "windows")]

use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::window::Color;
use tauri::{http, AppHandle, Manager, WebviewUrl, WebviewWindowBuilder, WindowEvent};

mod win;

const TITLE: &str = "MySQL DBA Validator";
const ENGINE: &str = "MySQL-DBA-Validator Console.exe";
const PAGE_ORIGIN: &str = "http://mdv.localhost";
const TOKEN_HEADER: &str = "x-mdv-token";
const START_TIMEOUT: Duration = Duration::from_secs(60);
const AFTER_UPDATE_WAIT: Duration = Duration::from_secs(30);
/// The start-up screen stays at least this long, so it never only flashes by.
const SPLASH_AT_LEAST: Duration = Duration::from_millis(1800);
const PAGE: &str = "http://mdv.localhost/";
/// How long the window has to ask for its page before it is sent there again, and how often.
const PAGE_WAIT: Duration = Duration::from_secs(5);
const PAGE_ATTEMPTS: u32 = 4;
const SPLASH: &str = include_str!("splash.html");

#[derive(Clone)]
enum State {
    Starting,
    Ready(u16),
    Failed(String),
}

struct Backend {
    state: Mutex<State>,
    token: String,
    agent: ureq::Agent,
    log: PathBuf,
    /// The window has been given its page: the application, or the error.
    served: AtomicBool,
}

impl Backend {
    fn state(&self) -> State {
        self.state.lock().unwrap().clone()
    }

    fn set(&self, state: State) {
        *self.state.lock().unwrap() = state;
    }
}

fn new_agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        // Never through a proxy from the environment: requests carry the token, the
        // submitted SQL and any MySQL password, and go to this computer only.
        .proxy(None)
        .max_redirects(0)
        .http_status_as_error(false)
        .build()
        .into()
}

fn new_token() -> String {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).expect("the system random source");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn data_dir() -> Option<PathBuf> {
    std::env::var_os("LOCALAPPDATA").map(|base| PathBuf::from(base).join("MySQLDBAValidator"))
}

fn main() {
    let version = env!("MDV_APP_VERSION");
    let after_update = std::env::args().any(|a| a == "--after-update"); // every version must accept it
    let Some(data) = data_dir() else {
        return win::error(TITLE, "This computer has no local application data folder (LOCALAPPDATA).");
    };

    let running_file = data.join("desktop-version.txt");
    if !win::single_instance(after_update.then_some(AFTER_UPDATE_WAIT)) {
        let running = std::fs::read_to_string(&running_file).unwrap_or_default();
        if after_update || (!running.is_empty() && running != version) {
            win::error(TITLE, &format!(
                "{TITLE} {running} is still running, so version {version} cannot start yet.\n\nClose that window first, then open this copy again."
            ));
        } else {
            win::focus(TITLE);
        }
        return;
    }

    if tauri::webview_version().is_err() {
        return win::error(TITLE, &format!(
            "{TITLE} needs the Microsoft Edge WebView2 Runtime, which is part of Windows 11 and of up to date Windows 10.\n\nInstall it from https://developer.microsoft.com/microsoft-edge/webview2/ and open the app again."
        ));
    }
    let engine = match std::env::current_exe().map(|exe| exe.with_file_name(ENGINE)) {
        Ok(path) if path.is_file() => path,
        _ => return win::error(TITLE, &format!(
            "{TITLE} {version} cannot start: {ENGINE} is missing from the program folder. Run the setup file again to repair it."
        )),
    };
    if let Err(error) = std::fs::create_dir_all(data.join("logs")) {
        return win::error(TITLE, &format!("Cannot write to {}: {error}", data.display()));
    }
    let _ = std::fs::write(&running_file, version);
    let _ = std::fs::remove_file(data.join("logs").join("window.log")); // this run's only

    let backend = Arc::new(Backend {
        state: Mutex::new(State::Starting),
        token: new_token(),
        agent: new_agent(),
        log: data.join("logs").join("desktop.log"),
        served: AtomicBool::new(false),
    });
    let proxy = backend.clone();
    let webview_data = data.join("webview");

    let run = tauri::Builder::default()
        .register_asynchronous_uri_scheme_protocol("mdv", move |_, request, responder| {
            let backend = proxy.clone();
            std::thread::spawn(move || responder.respond(answer(&backend, request)));
        })
        .setup(move |app| {
            let started = Instant::now();
            // The start-up screen, shown while the main window loads out of sight.
            let splash = WebviewWindowBuilder::new(app, "splash", WebviewUrl::CustomProtocol("mdv://localhost/splash".parse()?))
                .title(TITLE)
                .inner_size(520.0, 320.0)
                .center()
                .decorations(false)
                .resizable(false)
                .background_color(Color(16, 20, 24, 255))
                .data_directory(webview_data.clone())
                .build();
            match &splash {
                Ok(splash) => {
                    let handle = app.handle().clone();
                    // Closed by the user (Alt+F4): quit, rather than go on out of sight.
                    splash.on_window_event(move |event| {
                        if matches!(event, WindowEvent::CloseRequested { .. }) {
                            handle.exit(0);
                        }
                    });
                }
                Err(error) => {
                    win::error(TITLE, &format!("{TITLE} could not open its window: {error}"));
                    std::process::exit(1);
                }
            }
            let url: tauri::Url = "mdv://localhost/".parse()?;
            let loaded = backend.clone();
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::CustomProtocol(url))
                .title(TITLE)
                .inner_size(1280.0, 860.0)
                .min_inner_size(900.0, 600.0)
                .data_directory(webview_data)
                // Keep nothing typed into the form (WebView2 does not save passwords by default).
                .general_autofill_enabled(false)
                // Ctrl+plus, Ctrl+minus and Ctrl+wheel, as in the browser.
                .zoom_hotkeys_enabled(true)
                .visible(false)
                .background_color(Color(16, 20, 24, 255))
                .on_page_load(move |window, payload| {
                    if payload.event() == PageLoadEvent::Finished && loaded.served.load(Ordering::SeqCst) {
                        let app = window.app_handle().clone();
                        std::thread::spawn(move || {
                            std::thread::sleep(SPLASH_AT_LEAST.saturating_sub(started.elapsed()));
                            reveal(&app);
                        });
                    }
                })
                // The app stays on its own page; https links go to the default browser.
                .on_navigation(|url| {
                    let own = url.scheme() == "mdv" || (url.scheme() == "http" && url.host_str() == Some("mdv.localhost"));
                    if !own && url.scheme() == "https" {
                        win::open(url.as_str());
                    }
                    own
                })
                .on_new_window(|url, _| {
                    if url.scheme() == "https" {
                        win::open(url.as_str());
                    }
                    NewWindowResponse::Deny
                })
                .build();
            // An error returned from setup panics, which in this program ends it silently.
            if let Err(error) = window {
                win::error(TITLE, &format!("{TITLE} could not open its window: {error}"));
                std::process::exit(1);
            }
            let handle = app.handle().clone();
            let backend = backend.clone();
            std::thread::spawn(move || run_engine(&engine, &data, &backend, &handle));
            Ok(())
        })
        .run(tauri::generate_context!());
    if let Err(error) = run {
        win::error(TITLE, &format!("{TITLE} could not start: {error}"));
    }
}

/// Replace the start-up screen with the main window (once: the screen is then gone).
fn reveal(app: &AppHandle) {
    let Some(splash) = app.get_webview_window("splash") else { return };
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
    let _ = splash.destroy(); // destroy: not a close request, which would quit
}

/// Make `state` current and send the window to its page. A window that does not ask for
/// the page is sent again, and each time that happens is written to window.log: in one
/// early build the page was once never requested, and the cause is not known. In the end
/// the main window is shown whatever happened, never left behind the start-up screen.
fn show_state(app: &AppHandle, backend: &Arc<Backend>, state: State) {
    backend.served.store(false, Ordering::SeqCst);
    backend.set(state);
    let (app, backend) = (app.clone(), backend.clone());
    std::thread::spawn(move || {
        for attempt in 1..=PAGE_ATTEMPTS {
            if attempt > 1 {
                if backend.served.load(Ordering::SeqCst) {
                    break;
                }
                note(&backend, &format!("page not requested, loading it again (attempt {attempt})"));
            }
            if let (Some(window), Ok(url)) = (app.get_webview_window("main"), PAGE.parse()) {
                let _ = window.navigate(url);
            }
            std::thread::sleep(PAGE_WAIT);
        }
        reveal(&app);
    });
}

/// A line in logs\window.log, the window's own log (the engine writes desktop.log).
fn note(backend: &Backend, line: &str) {
    let path = backend.log.with_file_name("window.log");
    if let Ok(mut file) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

/// Start the backend, wait until it answers, then watch it until it exits.
fn run_engine(engine: &Path, data: &Path, backend: &Arc<Backend>, app: &AppHandle) {
    let mut child = match start(engine, data, &backend.token) {
        Ok(child) => child,
        Err(error) => {
            let why = format!("The analysis engine could not be started: {error}");
            return show_state(app, backend, State::Failed(why));
        }
    };
    match ready(&mut child, backend) {
        Ok(port) => show_state(app, backend, State::Ready(port)),
        Err(error) => {
            let _ = child.kill();
            return show_state(app, backend, State::Failed(error));
        }
    }
    match child.wait() {
        // The backend stops itself only after an update has been started.
        Ok(status) if status.success() => app.exit(0),
        result => {
            let code = result.ok().and_then(|s| s.code()).unwrap_or(-1);
            let why = format!("The analysis engine stopped unexpectedly (exit code {code}).");
            show_state(app, backend, State::Failed(why));
        }
    }
}

/// Suspended, put in a job that ends it with this process, then resumed: the backend
/// cannot outlive the window, however the window ends. What it starts for an update
/// (Setup, the new version) breaks away from the job and survives.
fn start(engine: &Path, data: &Path, token: &str) -> std::io::Result<Child> {
    use std::os::windows::process::CommandExt;
    let mut command = Command::new(engine);
    command
        .arg("--desktop-backend")
        .current_dir(data)
        .env("MDV_DESKTOP_TOKEN", token)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(win::SUSPENDED_WITHOUT_WINDOW);
    let mut child = command.spawn()?;
    if let Err(error) = win::bind_to_this_process(&child).and_then(|()| win::resume(child.id())) {
        let _ = child.kill();
        return Err(error);
    }
    Ok(child)
}

/// The port the backend printed, once /api/health answers on it with this run's token.
fn ready(child: &mut Child, backend: &Backend) -> Result<u16, String> {
    let deadline = Instant::now() + START_TIMEOUT;
    let output = child.stdout.take().ok_or("no output from the analysis engine")?;
    let (send, receive) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut line = String::new();
        let _ = BufReader::new(output).read_line(&mut line);
        let _ = send.send(line);
    });
    let line = receive.recv_timeout(START_TIMEOUT).map_err(|_| "The analysis engine did not start in time.")?;
    let port: u16 = line.trim().strip_prefix("MDV_PORT=").and_then(|p| p.parse().ok())
        .ok_or("The analysis engine did not start.")?;
    let health = format!("http://127.0.0.1:{port}/api/health");
    while Instant::now() < deadline {
        if child.try_wait().ok().flatten().is_some() {
            return Err("The analysis engine stopped while starting.".into());
        }
        if let Ok(response) = backend.agent.get(&health).header(TOKEN_HEADER, &backend.token).call() {
            if response.status() == 200 {
                return Ok(port);
            }
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    Err("The analysis engine did not answer in time.".into())
}

fn answer(backend: &Backend, request: http::Request<Vec<u8>>) -> http::Response<Vec<u8>> {
    let path = request.uri().path();
    if path == "/splash" {
        let html = SPLASH.replace("@VERSION@", env!("MDV_APP_VERSION"));
        return plain(200, "text/html; charset=utf-8", html.into_bytes());
    }
    let api = path.starts_with("/api/");
    let state = backend.state();
    if path == "/" && !matches!(state, State::Starting) {
        backend.served.store(true, Ordering::SeqCst);
    }
    match state {
        State::Ready(port) => forward(backend, port, request).unwrap_or_else(|error| {
            // The reason names no request content: it is the transport's own message.
            let why = error.to_string().replace(['"', '\\'], "'");
            plain(502, "application/json", format!(r#"{{"detail":"The analysis engine did not answer ({why})."}}"#).into_bytes())
        }),
        State::Starting if !api => page(200, "<meta http-equiv=\"refresh\" content=\"1\">", "Starting…", ""),
        State::Failed(why) if !api => page(200, "", &why, &format!(
            "Close this window and open {TITLE} again. Details are in {}", backend.log.display()
        )),
        _ => plain(503, "application/json", r#"{"detail":"The analysis engine is not running."}"#.into()),
    }
}

/// The request's headers as the backend should see them. The page's own origin becomes
/// the backend's (backend.main accepts some requests only from its own page); any other
/// origin is passed on unchanged, so it is refused, and none is ever added.
fn forwarded_headers(headers: &http::HeaderMap, port: u16, token: &str) -> http::HeaderMap {
    let mut out = http::HeaderMap::new();
    for (name, value) in headers {
        if matches!(name.as_str(), "host" | "origin" | "connection" | "content-length" | TOKEN_HEADER) {
            continue;
        }
        out.append(name.clone(), value.clone());
    }
    let own = format!("127.0.0.1:{port}");
    if let Some(origin) = headers.get(http::header::ORIGIN) {
        let value = if origin == PAGE_ORIGIN {
            http::HeaderValue::from_str(&format!("http://{own}")).expect("an address is a valid header")
        } else {
            origin.clone()
        };
        out.insert(http::header::ORIGIN, value);
    }
    out.insert(http::header::HOST, http::HeaderValue::from_str(&own).expect("an address is a valid header"));
    out.insert(TOKEN_HEADER, http::HeaderValue::from_str(token).expect("a hex token is a valid header"));
    out
}

fn forward(backend: &Backend, port: u16, request: http::Request<Vec<u8>>) -> Result<http::Response<Vec<u8>>, ureq::Error> {
    let (parts, body) = request.into_parts();
    let path = parts.uri.path_and_query().map_or("/", |p| p.as_str());
    let mut out = http::Request::new(body);
    *out.method_mut() = parts.method.clone();
    *out.uri_mut() = format!("http://127.0.0.1:{port}{path}").parse().map_err(http::Error::from)?;
    *out.headers_mut() = forwarded_headers(&parts.headers, port, &backend.token);
    let response = if matches!(parts.method, http::Method::GET | http::Method::HEAD) {
        backend.agent.run(out.map(|_| ()))?
    } else {
        backend.agent.run(out)?
    };
    let (parts, mut body) = response.into_parts();
    let bytes = body.with_config().limit(u64::MAX).read_to_vec()?;
    let mut answer = http::Response::new(bytes);
    *answer.status_mut() = parts.status;
    for (name, value) in &parts.headers {
        if !matches!(name.as_str(), "connection" | "transfer-encoding" | "content-length") {
            answer.headers_mut().append(name.clone(), value.clone());
        }
    }
    Ok(answer)
}

fn plain(status: u16, kind: &str, body: Vec<u8>) -> http::Response<Vec<u8>> {
    http::Response::builder()
        .status(status)
        .header("content-type", kind)
        .header("cache-control", "no-store")
        .body(body)
        .expect("a fixed response")
}

/// The starting and error pages: this program's own text only, escaped.
fn page(status: u16, head: &str, title: &str, detail: &str) -> http::Response<Vec<u8>> {
    let escape = |text: &str| text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    let html = format!(
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">{head}<title>{TITLE}</title>\
         <style>:root{{color-scheme:light dark}}body{{margin:0;height:100vh;display:grid;place-content:center;\
         text-align:center;font:15px/1.6 'Segoe UI',sans-serif;background:Canvas;color:CanvasText;padding:0 32px}}\
         h1{{font-size:18px;margin:0 0 8px}}p{{margin:0;opacity:.75;max-width:60ch}}</style>\
         <main role=\"status\"><h1>{}</h1><p>{}</p></main></html>",
        escape(title), escape(detail)
    );
    plain(status, "text/html; charset=utf-8", html.into_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn headers(pairs: &[(&'static str, &'static str)]) -> http::HeaderMap {
        pairs.iter().map(|(n, v)| (http::HeaderName::from_static(n), http::HeaderValue::from_static(v))).collect()
    }

    #[test]
    fn only_the_pages_own_origin_is_rewritten_and_none_is_added() {
        let own = forwarded_headers(&headers(&[("origin", PAGE_ORIGIN)]), 50000, "t");
        assert_eq!(own["origin"], "http://127.0.0.1:50000");
        let foreign = forwarded_headers(&headers(&[("origin", "http://evil.example")]), 50000, "t");
        assert_eq!(foreign["origin"], "http://evil.example");
        assert!(!forwarded_headers(&headers(&[]), 50000, "t").contains_key("origin"));
    }

    #[test]
    fn the_page_cannot_supply_the_token_or_the_host() {
        let out = forwarded_headers(&headers(&[("x-mdv-token", "forged"), ("host", "evil.example")]), 50000, "real");
        assert_eq!(out.get_all(TOKEN_HEADER).iter().collect::<Vec<_>>(), vec!["real"]);
        assert_eq!(out["host"], "127.0.0.1:50000");
    }

    #[test]
    fn error_text_is_escaped() {
        let body = String::from_utf8(page(200, "", "<script>", "a&b").into_body()).unwrap();
        assert!(body.contains("&lt;script&gt;") && body.contains("a&amp;b"));
    }
}
