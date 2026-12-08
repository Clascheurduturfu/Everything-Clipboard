"""Cross-platform system tray wrapper for ClipSync.

On Windows and macOS this re-exports ``pystray`` directly.
On Linux it prefers :mod:`linux_tray` (D-Bus StatusNotifierItem) when a
``StatusNotifierWatcher`` is active (GNOME with AppIndicator, KDE Plasma,
XFCE, Sway/Waybar, etc.), and falls back safely to ``pystray`` (avoiding
pystray's uncaught ``ValueError`` when ``gi`` lacks AppIndicator typelibs).
"""

from __future__ import annotations

import os
import platform

_SYSTEM = platform.system()

if _SYSTEM != "Linux":
    import pystray

    Icon = pystray.Icon
    Menu = pystray.Menu
    MenuItem = pystray.MenuItem
else:
    import linux_tray

    Menu = linux_tray.Menu
    MenuItem = linux_tray.MenuItem

    def _select_pystray_backend():
        if "PYSTRAY_BACKEND" in os.environ:
            return
        try:
            import gi

            for namespace in ("AppIndicator3", "AyatanaAppIndicator3"):
                try:
                    gi.require_version(namespace, "0.1")
                    os.environ["PYSTRAY_BACKEND"] = "appindicator"
                    return
                except ValueError:
                    pass
            if os.environ.get("DISPLAY"):
                try:
                    gi.require_version("Gtk", "3.0")
                    os.environ["PYSTRAY_BACKEND"] = "gtk"
                    return
                except ValueError:
                    pass
        except ImportError:
            pass
        if os.environ.get("DISPLAY"):
            os.environ["PYSTRAY_BACKEND"] = "xorg"
        else:
            os.environ["PYSTRAY_BACKEND"] = "dummy"

    def _to_pystray_menu(pystray_mod, menu: Menu | None):
        if menu is None:
            return None
        converted = []
        for entry in menu.items:
            if entry is Menu.SEPARATOR:
                converted.append(pystray_mod.Menu.SEPARATOR)
                continue
            action = _to_pystray_menu(pystray_mod, entry.action) if isinstance(entry.action, Menu) else entry.action
            converted.append(
                pystray_mod.MenuItem(
                    entry.text,
                    action,
                    checked=entry.checked,
                    enabled=entry.enabled,
                    default=entry.default,
                    visible=entry.visible,
                )
            )
        return pystray_mod.Menu(*converted)

    class _PystrayLinuxAdapter:
        """Wraps pystray.Icon so ClipSync's Menu/MenuItem descriptors work identically."""

        def __init__(self, pystray_mod, name: str, icon=None, title: str = "", menu: Menu | None = None):
            self._pystray = pystray_mod
            self._inner = pystray_mod.Icon(name, icon=icon, title=title)
            self._menu = menu
            if menu is not None:
                self._inner.menu = _to_pystray_menu(pystray_mod, menu)

        @property
        def icon(self):
            return self._inner.icon

        @icon.setter
        def icon(self, value):
            self._inner.icon = value

        @property
        def title(self):
            return self._inner.title

        @title.setter
        def title(self, value):
            self._inner.title = value

        @property
        def visible(self):
            return self._inner.visible

        @visible.setter
        def visible(self, value):
            self._inner.visible = value

        @property
        def menu(self):
            return self._menu

        @menu.setter
        def menu(self, value: Menu | None):
            self._menu = value
            self._inner.menu = _to_pystray_menu(self._pystray, value)

        def stop(self):
            self._inner.stop()

        def run(self, setup=None):
            if setup is None:
                self._inner.run()
            else:
                self._inner.run(setup=lambda _raw: setup(self))

    def Icon(name: str, icon=None, title: str = "", menu: Menu | None = None):
        if linux_tray.watcher_available():
            return linux_tray.StatusNotifierTrayIcon(name, icon=icon, title=title, menu=menu)
        _select_pystray_backend()
        import pystray

        return _PystrayLinuxAdapter(pystray, name, icon=icon, title=title, menu=menu)
