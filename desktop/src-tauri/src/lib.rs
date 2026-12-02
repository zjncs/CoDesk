use std::env;
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, LogicalSize, Manager, Size, WebviewWindow,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

const DEFAULT_BACKEND_URL: &str = "http://127.0.0.1:8895";
const MAIN_WINDOW_LABEL: &str = "main";

/// Toggle click-through transparency on the desktop pet window.
/// When `ignore` is true, mouse events pass through transparent areas to underlying apps.
#[tauri::command]
fn set_ignore_cursor_events(window: WebviewWindow, ignore: bool) -> Result<(), String> {
    window
        .set_ignore_cursor_events(ignore)
        .map_err(|err| format!("failed to update cursor passthrough: {err}"))
}

/// Switch between compact pet bubble (`pet` / `orb`) and expanded workspace drawer (`drawer`).
#[tauri::command]
fn set_window_mode(window: WebviewWindow, mode: String) -> Result<(), String> {
    let (width, height, disable_passthrough) = match mode.as_str() {
        "drawer" | "expanded" | "workspace" => (980.0, 680.0, true),
        "orb" | "mini" => (210.0, 240.0, false),
        _ => (280.0, 320.0, false),
    };

    window
        .set_size(Size::Logical(LogicalSize::new(width, height)))
        .map_err(|err| format!("failed to resize window for mode '{mode}': {err}"))?;

    if disable_passthrough {
        let _ = window.set_ignore_cursor_events(false);
    }

    let _ = window.emit("codesk://window-mode-changed", mode);
    Ok(())
}

/// Pin or unpin the CoDesk companion window above regular desktop windows.
#[tauri::command]
fn set_always_on_top(window: WebviewWindow, enabled: bool) -> Result<(), String> {
    window
        .set_always_on_top(enabled)
        .map_err(|err| format!("failed to update always-on-top: {err}"))
}

/// Return the local Python CoDesk backend URL (overrideable via `CODESK_BACKEND_URL`).
#[tauri::command]
fn get_backend_url() -> String {
    env::var("CODESK_BACKEND_URL")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_BACKEND_URL.to_string())
}

fn reveal_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW_LABEL) {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn toggle_pet_visibility(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW_LABEL) {
        let visible = window.is_visible().unwrap_or(true);
        if visible {
            let _ = window.hide();
        } else {
            let _ = window.show();
            let _ = window.unminimize();
            let _ = window.set_focus();
        }
    }
}

fn emit_drawer_toggle(app: &AppHandle) {
    reveal_main_window(app);
    let _ = app.emit("codesk://toggle-drawer", ());
}

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let show_hide = MenuItem::with_id(app, "toggle_pet", "Show/Hide Pet", true, None::<&str>)?;
    let toggle_drawer = MenuItem::with_id(
        app,
        "toggle_drawer",
        "Toggle Drawer",
        true,
        Some("CmdOrCtrl+Shift+Space"),
    )?;
    let toggle_session = MenuItem::with_id(
        app,
        "toggle_session",
        "Pause/Resume Session",
        true,
        None::<&str>,
    )?;
    let open_report = MenuItem::with_id(
        app,
        "open_daily_report",
        "Open Daily Report",
        true,
        None::<&str>,
    )?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "Quit CoDesk", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &show_hide,
            &toggle_drawer,
            &toggle_session,
            &open_report,
            &sep,
            &quit,
        ],
    )?;

    let mut tray_builder = TrayIconBuilder::with_id("codesk-tray")
        .menu(&menu)
        .tooltip("CoDesk — Desktop Companion")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "toggle_pet" => toggle_pet_visibility(app),
            "toggle_drawer" => emit_drawer_toggle(app),
            "toggle_session" => {
                reveal_main_window(app);
                let _ = app.emit("codesk://toggle-session", ());
            }
            "open_daily_report" => {
                reveal_main_window(app);
                let _ = app.emit("codesk://open-daily-report", ());
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                toggle_pet_visibility(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon().cloned() {
        tray_builder = tray_builder.icon(icon);
    }

    tray_builder.build(app)?;
    Ok(())
}

fn setup_global_shortcut(app: &AppHandle) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let modifiers = Modifiers::SUPER | Modifiers::SHIFT;
    #[cfg(not(target_os = "macos"))]
    let modifiers = Modifiers::CONTROL | Modifiers::SHIFT;

    let shortcut = Shortcut::new(Some(modifiers), Code::Space);
    app.global_shortcut()
        .on_shortcut(shortcut, |app_handle, _shortcut, event| {
            if event.state == ShortcutState::Pressed {
                emit_drawer_toggle(app_handle);
            }
        })
        .map_err(|err| format!("failed to register CmdOrCtrl+Shift+Space shortcut: {err}"))?;

    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            set_ignore_cursor_events,
            set_window_mode,
            set_always_on_top,
            get_backend_url,
        ])
        .setup(|app| {
            setup_tray(app.handle())?;
            if let Err(err) = setup_global_shortcut(app.handle()) {
                eprintln!("[CoDesk] Global shortcut registration skipped: {err}");
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running CoDesk Tauri application");
}
