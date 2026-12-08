"""Native GTK 3 Preferences dialog for ClipSync on Linux.

Runs either in-process (when PyGObject/GTK 3 is available in the active
Python) or as a short-lived subprocess via system python3 from inside a
frozen PyInstaller bundle. Uses only the Python standard library + gi.Gtk 3.0.
"""

from __future__ import annotations

import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading

DEFAULT_HOST_PORT = 8000
DEFAULT_RELAY_URL = "wss://serv.everything-clipboard.com"
CONFIG_DIR = os.path.expanduser("~/.clipsync")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

PALETTE = {
    "bg": "#101827",
    "panel": "#182234",
    "panel_border": "#26354C",
    "status_bg": "#102A3D",
    "status_border": "#1C6F94",
    "text": "#E7EEF8",
    "text_secondary": "#95A3B8",
    "label": "#B8C3D4",
    "blue": "#4A90D9",
    "blue_hover": "#3B7BC0",
    "teal": "#00A6A6",
    "green": "#34D399",
    "orange": "#FBBF24",
    "red": "#F87171",
}

STATUS_DOT_COLORS = {
    "green": PALETTE["green"],
    "blue": PALETTE["blue"],
    "orange": PALETTE["orange"],
    "red": PALETTE["red"],
    "gray": PALETTE["text_secondary"],
}

DEFAULT_CONFIG = {
    "device_name": platform.node() or "Desktop",
    "server_url": "",
    "normal_server_url": "",
    "custom_server_url": False,
    "secret_key": "",
    "host_mode": False,
    "use_ngrok_with_host": False,
    "host_port": DEFAULT_HOST_PORT,
    "ngrok_public_url": "",
    "start_on_login": False,
    "hide_dock_icon": True,
    "sync_images": True,
    "check_updates": True,
    "update_channel": "main",
}


def has_gtk() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # noqa: F401

        return True
    except Exception:
        return False


def _host_port(config: dict) -> int:
    try:
        port = int(config.get("host_port") or DEFAULT_HOST_PORT)
    except (TypeError, ValueError):
        return DEFAULT_HOST_PORT
    return port if 1024 <= port <= 65535 else DEFAULT_HOST_PORT


def _local_relay_url(config: dict) -> str:
    return f"ws://127.0.0.1:{_host_port(config)}"


def _remote_relay_url(config: dict) -> str:
    return (
        (config.get("normal_server_url") or config.get("server_url", ""))
        if config.get("custom_server_url", False)
        else DEFAULT_RELAY_URL
    )


def _preferences_values(
    device: str,
    server_url: str,
    secret: str,
    startup: bool,
    host: bool,
    ngrok: bool,
    hide_dock: bool,
    port,
    sync_images: bool = True,
    check_updates: bool = True,
    preview_channel: bool = False,
    custom_server: bool = True,
) -> dict:
    values = {
        "sync_images": bool(sync_images),
        "check_updates": bool(check_updates),
        "update_channel": "preview" if preview_channel else "main",
        "device_name": device.strip() or "Desktop",
        "normal_server_url": server_url.strip(),
        "custom_server_url": bool(custom_server),
        "secret_key": secret.strip(),
        "start_on_login": bool(startup),
        "host_mode": bool(host),
        "use_ngrok_with_host": bool(ngrok),
        "hide_dock_icon": bool(hide_dock),
        "ngrok_public_url": "",
    }
    values["host_port"] = _host_port({"host_port": port})
    values["server_url"] = _local_relay_url(values) if host else _remote_relay_url(values)
    return values


def _load_config() -> dict:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config = {**DEFAULT_CONFIG, **json.load(f)}
                if not config.get("host_mode"):
                    config["server_url"] = _remote_relay_url(config)
                return config
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def _save_config(config: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


def _lan_address() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def _find_executable(name: str) -> str | None:
    path = shutil.which(name)
    if path:
        return path
    for candidate in (
        os.path.expanduser(f"~/.local/bin/{name}"),
        f"/usr/local/bin/{name}",
        f"/snap/bin/{name}",
        f"/usr/bin/{name}",
        f"/bin/{name}",
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _ngrok_status() -> dict:
    path = _find_executable("ngrok")
    status = {"installed": bool(path), "version": "", "authenticated": False}
    if not path:
        return status
    try:
        res = subprocess.run([path, "version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        status["version"] = res.stdout.strip().replace("ngrok version ", "")
    except Exception:
        pass
    if os.environ.get("NGROK_AUTHTOKEN"):
        status["authenticated"] = True
        return status
    try:
        output = subprocess.run([path, "config", "check"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout
        match = re.search(r"configuration file at (.+)$", output.strip(), re.MULTILINE)
        if match:
            with open(match.group(1).strip(), encoding="utf-8") as f:
                status["authenticated"] = any(re.match(r"\s*authtoken\s*:\s*\S+", line) for line in f)
    except Exception:
        pass
    return status


def _ngrok_add_authtoken(token: str) -> tuple[bool, str]:
    path = _find_executable("ngrok")
    if not path:
        return False, "ngrok is not installed"
    try:
        res = subprocess.run(
            [path, "config", "add-authtoken", token.strip()],
            capture_output=True,
            text=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
    except Exception as exc:
        return False, str(exc)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout).strip()[:200] or "ngrok rejected the token"
    return True, "Authtoken saved"


_CSS = f"""
window.clipsync-window, dialog.clipsync-dialog {{
    background-color: {PALETTE['bg']};
    color: {PALETTE['text']};
}}
headerbar.cs-headerbar {{
    background-image: none;
    background-color: {PALETTE['bg']};
    color: {PALETTE['text_secondary']};
    border-bottom: 1px solid {PALETTE['panel_border']};
    box-shadow: none;
    min-height: 36px;
    padding: 0 10px;
}}
headerbar.cs-headerbar .title {{
    color: {PALETTE['text']};
    font-size: 13px;
    font-weight: 600;
}}
headerbar.cs-headerbar button.titlebutton {{
    color: {PALETTE['text_secondary']};
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
}}
headerbar.cs-headerbar button.titlebutton:hover {{
    color: {PALETTE['text']};
    background-color: {PALETTE['panel']};
}}
.cs-title {{
    font-size: 24px;
    font-weight: 700;
    color: {PALETTE['text']};
}}
.cs-subtitle {{
    font-size: 13px;
    color: {PALETTE['text_secondary']};
}}
.cs-status-card {{
    background-color: {PALETTE['status_bg']};
    border: 1px solid {PALETTE['status_border']};
    border-radius: 12px;
    padding: 12px 16px;
}}
.cs-status-text {{
    font-size: 14px;
    font-weight: 700;
    color: {PALETTE['text']};
}}
.cs-card {{
    background-color: {PALETTE['panel']};
    border: 1px solid {PALETTE['panel_border']};
    border-radius: 12px;
    padding: 16px;
}}
.cs-tab-bar {{
    background-color: {PALETTE['bg']};
    border: 1px solid {PALETTE['panel_border']};
    border-radius: 10px;
    padding: 3px;
}}
button.cs-tab-btn {{
    background-image: none;
    background-color: transparent;
    border: none;
    border-radius: 7px;
    padding: 7px 18px;
    font-size: 13px;
    font-weight: 600;
    color: {PALETTE['text_secondary']};
    box-shadow: none;
}}
button.cs-tab-btn:hover {{
    background-color: {PALETTE['panel_border']};
    color: {PALETTE['text']};
}}
button.cs-tab-btn.active {{
    background-color: {PALETTE['blue']};
    color: #FFFFFF;
}}
button.cs-tab-btn.active:hover {{
    background-color: {PALETTE['blue_hover']};
}}
.cs-field-label {{
    font-size: 12px;
    font-weight: 600;
    color: {PALETTE['label']};
}}
.cs-hint {{
    font-size: 12px;
    color: {PALETTE['text_secondary']};
}}
.cs-green {{
    color: {PALETTE['green']};
}}
.cs-orange {{
    color: {PALETTE['orange']};
}}
.cs-red {{
    color: {PALETTE['red']};
}}
.cs-switch-label {{
    font-size: 13px;
    color: {PALETTE['text']};
}}
entry.cs-entry {{
    background-image: none;
    background-color: {PALETTE['bg']};
    color: {PALETTE['text']};
    border: 1px solid {PALETTE['panel_border']};
    border-radius: 8px;
    padding: 7px 10px;
    min-height: 20px;
    box-shadow: none;
}}
entry.cs-entry:focus {{
    border-color: {PALETTE['blue']};
}}
entry.cs-entry:disabled {{
    color: {PALETTE['text_secondary']};
    opacity: 0.7;
}}
switch.cs-switch {{
    background-image: none;
    background-color: {PALETTE['panel_border']};
    border: none;
    border-radius: 14px;
    min-width: 44px;
    min-height: 24px;
}}
switch.cs-switch:checked {{
    background-color: {PALETTE['teal']};
}}
switch.cs-switch slider {{
    background-image: none;
    background-color: {PALETTE['text']};
    border-radius: 12px;
    margin: 2px;
    min-width: 20px;
    min-height: 20px;
}}
button.cs-btn-secondary {{
    background-image: none;
    background-color: {PALETTE['panel_border']};
    color: {PALETTE['text']};
    border: none;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: none;
}}
button.cs-btn-secondary:hover {{
    background-color: {PALETTE['status_border']};
}}
button.cs-btn-ghost {{
    background-image: none;
    background-color: transparent;
    color: {PALETTE['text_secondary']};
    border: 1px solid {PALETTE['panel_border']};
    border-radius: 10px;
    padding: 8px 18px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: none;
}}
button.cs-btn-ghost:hover {{
    background-color: {PALETTE['panel']};
    color: {PALETTE['text']};
}}
button.cs-btn-primary {{
    background-image: none;
    background-color: {PALETTE['blue']};
    color: #FFFFFF;
    border: none;
    border-radius: 10px;
    padding: 8px 22px;
    font-size: 13px;
    font-weight: 700;
    box-shadow: none;
}}
button.cs-btn-primary:hover {{
    background-color: {PALETTE['blue_hover']};
}}
"""


def show_preferences_dialog(
    status_color: str = "gray",
    status_text: str = "",
    app_version: str = "2.0",
    app_exe: str = "",
    app_script: str = "",
    icon_path: str = "",
    auto_check_updates: bool = False,
) -> bool:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    GLib.set_prgname("ClipSync")
    GLib.set_application_name("ClipSync")

    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", True)

    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS.encode("utf-8"))
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    config = _load_config()
    saved = {"value": False}

    win = Gtk.Window(title="ClipSync Preferences")
    hb = Gtk.HeaderBar()
    hb.set_show_close_button(True)
    hb.set_title("ClipSync Preferences")
    hb.get_style_context().add_class("cs-headerbar")
    win.set_titlebar(hb)
    win.set_default_size(530, -1)
    win.set_resizable(False)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_wmclass("ClipSync", "ClipSync")
    win.get_style_context().add_class("clipsync-window")
    if icon_path and os.path.exists(icon_path):
        try:
            win.set_icon_from_file(icon_path)
        except Exception:
            pass

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    outer.set_margin_top(20)
    outer.set_margin_bottom(20)
    outer.set_margin_start(24)
    outer.set_margin_end(24)
    win.add(outer)

    # Header
    header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    title_lbl = Gtk.Label(label="ClipSync")
    title_lbl.get_style_context().add_class("cs-title")
    subtitle_lbl = Gtk.Label(label=f"Clipboard sync  ·  v{app_version}")
    subtitle_lbl.get_style_context().add_class("cs-subtitle")
    header.pack_start(title_lbl, False, False, 0)
    header.pack_start(subtitle_lbl, False, False, 0)
    outer.pack_start(header, False, False, 0)

    # Status card
    status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    status_box.get_style_context().add_class("cs-status-card")
    dot_hex = STATUS_DOT_COLORS.get(status_color, PALETTE["text_secondary"])
    dot_lbl = Gtk.Label()
    dot_lbl.set_markup(f'<span foreground="{dot_hex}" size="large">●</span>')
    status_lbl = Gtk.Label(label=status_text or "Not connected")
    status_lbl.set_xalign(0)
    status_lbl.get_style_context().add_class("cs-status-text")
    status_box.pack_start(dot_lbl, False, False, 0)
    status_box.pack_start(status_lbl, True, True, 0)
    outer.pack_start(status_box, False, False, 0)

    # Tabbed card
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    card.get_style_context().add_class("cs-card")
    outer.pack_start(card, True, True, 0)

    tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
    tab_bar.get_style_context().add_class("cs-tab-bar")
    tab_bar.set_halign(Gtk.Align.CENTER)
    card.pack_start(tab_bar, False, False, 0)

    stack = Gtk.Stack()
    stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    stack.set_transition_duration(120)
    stack.set_vhomogeneous(False)
    card.pack_start(stack, True, True, 0)

    tab_buttons: dict[str, Gtk.Button] = {}

    def select_tab(tab_name: str):
        stack.set_visible_child_name(tab_name)
        for name, btn in tab_buttons.items():
            ctx = btn.get_style_context()
            if name == tab_name:
                ctx.add_class("active")
            else:
                ctx.remove_class("active")

    for name in ("Connection", "Hosting", "General"):
        btn = Gtk.Button(label=name)
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.get_style_context().add_class("cs-tab-btn")
        btn.connect("clicked", lambda _w, n=name: select_tab(n))
        tab_bar.pack_start(btn, False, False, 0)
        tab_buttons[name] = btn

    def make_label(text: str, css_class: str = "cs-field-label", wrap: bool = False) -> Gtk.Label:
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0)
        if wrap:
            lbl.set_line_wrap(True)
            lbl.set_max_width_chars(56)
        lbl.get_style_context().add_class(css_class)
        return lbl

    def make_entry(value: str, placeholder: str, secret: bool = False) -> Gtk.Entry:
        entry = Gtk.Entry()
        entry.get_style_context().add_class("cs-entry")
        entry.set_placeholder_text(placeholder)
        if value:
            entry.set_text(str(value))
        if secret:
            entry.set_visibility(False)
        return entry

    def make_switch_row(parent: Gtk.Box, text: str, active: bool) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        sw = Gtk.Switch()
        sw.set_active(bool(active))
        sw.set_valign(Gtk.Align.CENTER)
        sw.get_style_context().add_class("cs-switch")
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("cs-switch-label")
        row.pack_start(sw, False, False, 0)
        row.pack_start(lbl, True, True, 0)
        parent.pack_start(row, False, False, 0)
        return sw

    # --- Connection tab ---
    conn_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    conn_page.pack_start(make_label("Device name"), False, False, 0)
    device_entry = make_entry(config.get("device_name", "Desktop"), "My Linux desktop")
    conn_page.pack_start(device_entry, False, False, 0)

    server_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    server_box.pack_start(make_label("Server URL"), False, False, 0)
    server_entry = make_entry(
        config.get("normal_server_url") or config.get("server_url") or DEFAULT_RELAY_URL,
        DEFAULT_RELAY_URL,
    )
    server_box.pack_start(server_entry, False, False, 0)
    conn_page.pack_start(server_box, False, False, 0)

    server_hint = make_label(
        "Hosting is on: this computer connects to its own relay (Hosting tab).",
        "cs-hint",
        wrap=True,
    )
    conn_page.pack_start(server_hint, False, False, 0)

    conn_page.pack_start(make_label("Secret key"), False, False, 0)
    secret_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    secret_entry = make_entry(config.get("secret_key", ""), "Shared secret", secret=True)
    secret_row.pack_start(secret_entry, True, True, 0)

    reveal_btn = Gtk.Button(label="Show")
    reveal_btn.set_relief(Gtk.ReliefStyle.NONE)
    reveal_btn.get_style_context().add_class("cs-btn-secondary")

    def on_toggle_secret(_w):
        vis = not secret_entry.get_visibility()
        secret_entry.set_visibility(vis)
        reveal_btn.set_label("Hide" if vis else "Show")

    reveal_btn.connect("clicked", on_toggle_secret)
    secret_row.pack_start(reveal_btn, False, False, 0)

    gen_btn = Gtk.Button(label="Generate")
    gen_btn.set_relief(Gtk.ReliefStyle.NONE)
    gen_btn.get_style_context().add_class("cs-btn-secondary")
    secret_row.pack_start(gen_btn, False, False, 0)
    conn_page.pack_start(secret_row, False, False, 0)

    key_hint = make_label("Use the same secret key on all your devices.", "cs-hint", wrap=True)
    conn_page.pack_start(key_hint, False, False, 0)

    def on_generate_key(_w):
        if secret_entry.get_text():
            dlg = Gtk.MessageDialog(
                transient_for=win,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text="Generate a new key?",
            )
            dlg.format_secondary_text(
                "Replace the key in this form? Share the new key with your other devices before saving."
            )
            dlg.get_style_context().add_class("clipsync-dialog")
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.YES:
                return
        secret_entry.set_text(secrets.token_urlsafe(48))
        key_hint.set_text(
            "New key ready. Use the same key on your other devices, then Save & Close."
        )

    gen_btn.connect("clicked", on_generate_key)
    stack.add_named(conn_page, "Connection")

    # --- Hosting tab ---
    host_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    host_page.pack_start(
        make_label(
            "Run the relay on this computer instead of a server. Your other devices connect to it.",
            "cs-hint",
            wrap=True,
        ),
        False,
        False,
        0,
    )
    host_sw = make_switch_row(host_page, "Host the relay on this computer", bool(config.get("host_mode")))
    custom_sw = make_switch_row(host_page, "Custom server URL", bool(config.get("custom_server_url", False)))
    host_page.pack_start(
        make_label(
            "Turn off to use the default ClipSync relay. Your custom address is kept.",
            "cs-hint",
            wrap=True,
        ),
        False,
        False,
        0,
    )

    details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    reach_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    reach_row.pack_start(make_label("Reachable from"), False, False, 0)

    exposure_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
    exposure_bar.get_style_context().add_class("cs-tab-bar")
    use_ngrok = {"value": bool(config.get("use_ngrok_with_host"))}
    lan_btn = Gtk.Button(label="Local network")
    ngrok_btn = Gtk.Button(label="ngrok tunnel")
    for b in (lan_btn, ngrok_btn):
        b.set_relief(Gtk.ReliefStyle.NONE)
        b.get_style_context().add_class("cs-tab-btn")
        exposure_bar.pack_start(b, False, False, 0)
    reach_row.pack_start(exposure_bar, False, False, 0)
    details_box.pack_start(reach_row, False, False, 0)

    port_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    port_row.pack_start(make_label("Port"), False, False, 0)
    port_entry = make_entry(str(_host_port(config)), "8000")
    port_entry.set_width_chars(8)
    port_row.pack_start(port_entry, False, False, 0)
    details_box.pack_start(port_row, False, False, 0)

    host_info = make_label("", "cs-field-label", wrap=True)
    details_box.pack_start(host_info, False, False, 0)

    ngrok_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    ngrok_install_lbl = make_label("Checking ngrok...", "cs-hint", wrap=True)
    ngrok_auth_lbl = make_label("", "cs-hint", wrap=True)
    ngrok_box.pack_start(ngrok_install_lbl, False, False, 0)
    ngrok_box.pack_start(ngrok_auth_lbl, False, False, 0)

    token_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    token_entry = make_entry("", "ngrok authtoken (dashboard.ngrok.com)", secret=True)
    token_row.pack_start(token_entry, True, True, 0)
    save_token_btn = Gtk.Button(label="Save token")
    save_token_btn.set_relief(Gtk.ReliefStyle.NONE)
    save_token_btn.get_style_context().add_class("cs-btn-secondary")
    token_row.pack_start(save_token_btn, False, False, 0)
    ngrok_box.pack_start(token_row, False, False, 0)
    details_box.pack_start(ngrok_box, False, False, 0)
    host_page.pack_start(details_box, False, False, 0)
    stack.add_named(host_page, "Hosting")

    # --- General tab ---
    gen_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    startup_sw = make_switch_row(gen_page, "Start ClipSync on login", bool(config.get("start_on_login")))
    images_sw = make_switch_row(gen_page, "Sync images (up to 16 MB)", bool(config.get("sync_images", True)))
    updates_sw = make_switch_row(
        gen_page, "Check for updates automatically", bool(config.get("check_updates", True))
    )
    preview_sw = make_switch_row(
        gen_page,
        "Developer: preview updates (preview branch)",
        config.get("update_channel", "main") == "preview",
    )

    update_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    update_status_lbl = make_label("", "cs-hint", wrap=True)
    update_spinner = Gtk.Spinner()
    update_row.pack_start(update_status_lbl, True, True, 0)
    update_row.pack_end(update_spinner, False, False, 0)
    gen_page.pack_start(update_row, False, False, 0)

    update_btn = Gtk.Button(label="Check for updates")
    update_btn.set_relief(Gtk.ReliefStyle.NONE)
    update_btn.set_halign(Gtk.Align.START)
    update_btn.get_style_context().add_class("cs-btn-secondary")
    gen_page.pack_start(update_btn, False, False, 0)
    stack.add_named(gen_page, "General")

    # Bottom action bar (outside tabs, visible across all tabs!)
    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    save_status_lbl = make_label("", "cs-hint", wrap=True)
    footer.pack_start(save_status_lbl, True, True, 0)

    close_btn = Gtk.Button(label="Close")
    close_btn.set_relief(Gtk.ReliefStyle.NONE)
    close_btn.get_style_context().add_class("cs-btn-ghost")

    save_btn = Gtk.Button(label="Save")
    save_btn.set_relief(Gtk.ReliefStyle.NONE)
    save_btn.get_style_context().add_class("cs-btn-primary")

    footer.pack_end(save_btn, False, False, 0)
    footer.pack_end(close_btn, False, False, 0)
    outer.pack_start(footer, False, False, 0)

    def set_colored_label(lbl: Gtk.Label, text: str, cls: str):
        ctx = lbl.get_style_context()
        for c in ("cs-hint", "cs-green", "cs-orange", "cs-red"):
            ctx.remove_class(c)
        ctx.add_class(cls)
        lbl.set_text(text)

    def render_ngrok(st: dict, error: str | None = None):
        if not st["installed"]:
            set_colored_label(
                ngrok_install_lbl,
                "✗  ngrok is not installed. Get it from ngrok.com/download, then reopen Preferences.",
                "cs-red",
            )
            ngrok_auth_lbl.set_text("")
            token_row.hide()
            return
        ver = f" ({st['version']})" if st["version"] else ""
        set_colored_label(ngrok_install_lbl, f"✓  ngrok installed{ver}", "cs-green")
        if error:
            set_colored_label(ngrok_auth_lbl, f"✗  {error}", "cs-red")
        elif st["authenticated"]:
            set_colored_label(ngrok_auth_lbl, "✓  Signed in (authtoken set)", "cs-green")
        else:
            set_colored_label(
                ngrok_auth_lbl,
                "✗  No authtoken yet. Paste the one from dashboard.ngrok.com:",
                "cs-orange",
            )
        if st["authenticated"] and not error:
            token_row.hide()
        else:
            token_row.show_all()

    def on_save_token(_w):
        token = token_entry.get_text().strip()
        if not token:
            return
        set_colored_label(ngrok_auth_lbl, "Saving authtoken...", "cs-hint")

        def work():
            ok, msg = _ngrok_add_authtoken(token)
            st = _ngrok_status()

            def apply():
                token_entry.set_text("")
                render_ngrok(st, None if ok else msg)
                return False

            GLib.idle_add(apply)

        threading.Thread(target=work, daemon=True).start()

    save_token_btn.connect("clicked", on_save_token)

    def refresh_hosting():
        hosting_on = host_sw.get_active()
        custom_sw.set_sensitive(not hosting_on)
        if custom_sw.get_active() and not hosting_on:
            server_box.show_all()
        else:
            server_box.hide()

        if hosting_on:
            details_box.show()
            server_entry.set_sensitive(False)
            server_hint.show()
        else:
            details_box.hide()
            server_entry.set_sensitive(True)
            server_hint.hide()

        for btn, is_active in ((lan_btn, not use_ngrok["value"]), (ngrok_btn, use_ngrok["value"])):
            ctx = btn.get_style_context()
            if is_active:
                ctx.add_class("active")
            else:
                ctx.remove_class("active")

        port = _host_port({"host_port": port_entry.get_text()})
        if not use_ngrok["value"]:
            ngrok_box.hide()
            host_info.set_text(
                f"Listens on port {port} of every network interface. No third-party service.\n"
                f"Devices on this network connect to:  ws://{_lan_address()}:{port}\n"
                "Your firewall may ask to allow ClipSync the first time."
            )
        else:
            public = config.get("ngrok_public_url") if config.get("use_ngrok_with_host") else ""
            host_info.set_text(
                f"Listens on 127.0.0.1:{port} only; ngrok publishes it on the internet.\n"
                + (
                    f"Current public address:  {public}"
                    if public
                    else "The public wss:// address is copied to your clipboard when the tunnel is up."
                )
            )
            ngrok_box.show()

    host_sw.connect("notify::active", lambda *_a: refresh_hosting())
    custom_sw.connect("notify::active", lambda *_a: refresh_hosting())
    port_entry.connect("changed", lambda *_a: refresh_hosting())
    lan_btn.connect("clicked", lambda _w: (use_ngrok.__setitem__("value", False), refresh_hosting()))
    ngrok_btn.connect("clicked", lambda _w: (use_ngrok.__setitem__("value", True), refresh_hosting()))

    def check_updates_clicked(_w=None):
        channel = "preview" if preview_sw.get_active() else "main"
        channel_name = "Preview" if channel == "preview" else "Stable"
        update_btn.set_sensitive(False)
        update_btn.set_label("Checking...")
        set_colored_label(update_status_lbl, f"Checking the {channel_name} channel…", "cs-hint")
        update_spinner.show()
        update_spinner.start()

        def work():
            cls = "cs-hint"
            try:
                if app_exe:
                    cmd = [app_exe]
                    if app_script:
                        cmd.append(app_script)
                    cmd.extend(["--check-updates", "--channel", channel])
                    res = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=25,
                    )
                    data = json.loads((res.stdout or "").strip() or "{}")
                    if data.get("status") == "update_available":
                        msg, cls = f"Version {data.get('available_version')} is available.", "cs-green"
                    elif data.get("status") == "up_to_date":
                        msg, cls = f"ClipSync {app_version} is up to date.", "cs-hint"
                    else:
                        msg, cls = data.get("error") or "Update check failed", "cs-orange"
                else:
                    import updater

                    found = updater.check(app_version, channel)
                    if found:
                        msg, cls = f"Version {found['version']} is available.", "cs-green"
                    else:
                        msg, cls = f"ClipSync {app_version} is up to date.", "cs-hint"
            except Exception as exc:
                msg, cls = str(exc), "cs-orange"

            def finish():
                update_spinner.stop()
                update_spinner.hide()
                set_colored_label(update_status_lbl, msg, cls)
                update_btn.set_sensitive(True)
                update_btn.set_label("Check again")
                return False

            GLib.idle_add(finish)

        threading.Thread(target=work, daemon=True).start()

    update_btn.connect("clicked", check_updates_clicked)

    def current_values() -> dict:
        return _preferences_values(
            device_entry.get_text(),
            server_entry.get_text(),
            secret_entry.get_text(),
            startup_sw.get_active(),
            host_sw.get_active(),
            use_ngrok["value"],
            bool(config.get("hide_dock_icon", True)),
            port_entry.get_text(),
            images_sw.get_active(),
            updates_sw.get_active(),
            preview_sw.get_active(),
            custom_sw.get_active(),
        )

    saved_values = current_values()

    def mark_dirty(*_args):
        if current_values() != saved_values:
            set_colored_label(save_status_lbl, "Unsaved changes", "cs-orange")
        elif saved["value"]:
            set_colored_label(save_status_lbl, "Saved. Close to apply changes.", "cs-green")
        else:
            save_status_lbl.set_text("")

    for w in (device_entry, server_entry, secret_entry, port_entry):
        w.connect("changed", mark_dirty)
    for sw in (host_sw, custom_sw, startup_sw, images_sw, updates_sw, preview_sw):
        sw.connect("notify::active", mark_dirty)
    lan_btn.connect("clicked", mark_dirty)
    ngrok_btn.connect("clicked", mark_dirty)

    def save_preferences(close_after: bool = False):
        nonlocal saved_values
        config.update(current_values())
        _save_config(config)
        saved["value"] = True
        saved_values = current_values()
        set_colored_label(save_status_lbl, "Saved. Close to apply changes.", "cs-green")
        if close_after:
            win.destroy()
            Gtk.main_quit()

    def close_preferences(*_args) -> bool:
        if current_values() != saved_values:
            dlg = Gtk.MessageDialog(
                transient_for=win,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.NONE,
                text="Unsaved changes",
            )
            dlg.format_secondary_text("Save your changes before closing?")
            dlg.add_button("Keep editing", Gtk.ResponseType.CANCEL)
            dlg.add_button("Discard changes", Gtk.ResponseType.NO)
            dlg.add_button("Save and close", Gtk.ResponseType.YES)
            dlg.get_style_context().add_class("clipsync-dialog")
            resp = dlg.run()
            dlg.destroy()
            if resp == Gtk.ResponseType.CANCEL or resp == Gtk.ResponseType.DELETE_EVENT:
                return True
            if resp == Gtk.ResponseType.YES:
                save_preferences(close_after=True)
                return True
        win.destroy()
        Gtk.main_quit()
        return True

    save_btn.connect("clicked", lambda _w: save_preferences(close_after=False))
    close_btn.connect("clicked", lambda _w: close_preferences())
    win.connect("delete-event", lambda _w, _e: close_preferences())

    def on_key_press(_w, event):
        if event.keyval == Gdk.KEY_Escape:
            close_preferences()
            return True
        return False

    win.connect("key-press-event", on_key_press)

    win.show_all()
    update_spinner.hide()
    refresh_hosting()
    select_tab("Hosting" if host_sw.get_active() else "Connection")

    threading.Thread(
        target=lambda: (lambda st: GLib.idle_add(lambda: render_ngrok(st) or False))(_ngrok_status()),
        daemon=True,
    ).start()

    if auto_check_updates:
        select_tab("General")
        GLib.timeout_add(150, lambda: (check_updates_clicked(), False)[1])

    Gtk.main()
    return saved["value"]


def _arg_value(flag: str, default: str = "") -> str:
    try:
        return sys.argv[sys.argv.index(flag) + 1]
    except (ValueError, IndexError):
        return default


if __name__ == "__main__":
    ok = show_preferences_dialog(
        status_color=_arg_value("--status-color", "gray"),
        status_text=_arg_value("--status-text", ""),
        app_version=_arg_value("--app-version", "2.0"),
        app_exe=_arg_value("--app-exe", ""),
        app_script=_arg_value("--app-script", ""),
        icon_path=_arg_value("--icon-path", ""),
        auto_check_updates="--check-updates" in sys.argv,
    )
    raise SystemExit(0 if ok else 1)
