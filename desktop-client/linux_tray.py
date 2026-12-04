"""Linux system tray icon via StatusNotifierItem + com.canonical.dbusmenu.

Works across GNOME (with AppIndicator extension, e.g. Zorin OS / Ubuntu /
Pop!_OS), KDE Plasma, XFCE, Cinnamon, MATE, Sway/Waybar, and Hyprland on both
Wayland and X11 without requiring PyGObject/GIR typelibs.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Any, Callable

from PIL import Image

logger = logging.getLogger("clipsync")


class _SeparatorSentinel:
    pass


SEPARATOR = _SeparatorSentinel()


class MenuItem:
    """Tray menu item descriptor compatible with pystray.MenuItem."""

    def __init__(
        self,
        text: str | Callable[[Any], str],
        action: Any,
        checked: bool | Callable[[Any], bool] | None = None,
        enabled: bool | Callable[[Any], bool] = True,
        default: bool = False,
        visible: bool | Callable[[Any], bool] = True,
    ):
        self.text = text
        self.action = action
        self.checked = checked
        self.enabled = enabled
        self.default = default
        self.visible = visible


class Menu:
    """Tray menu descriptor compatible with pystray.Menu."""

    SEPARATOR = SEPARATOR

    def __init__(self, *items: MenuItem | _SeparatorSentinel):
        self.items = list(items)


def _eval_attr(value, item):
    return value(item) if callable(value) else value


def _pil_to_sni_pixmap(image: Image.Image | None) -> list[list[Any]]:
    if image is None:
        return []
    rgba = image.convert("RGBA")
    r, g, b, a = rgba.split()
    # StatusNotifierItem IconPixmap uses ARGB32 in network (big-endian) byte order.
    argb = Image.merge("RGBA", (a, r, g, b)).tobytes()
    return [[rgba.width, rgba.height, argb]]


def watcher_available(timeout: float = 1.0) -> bool:
    """Return True if a session D-Bus StatusNotifierWatcher is currently active."""
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        # Even when unset, standard XDG_RUNTIME_DIR/bus may exist; let dbus_fast check.
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
        if not runtime_dir or not os.path.exists(os.path.join(runtime_dir, "bus")):
            return False
    try:
        from dbus_fast.aio import MessageBus
    except ImportError:
        return False

    async def _probe() -> bool:
        bus = await MessageBus().connect()
        try:
            intro = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
            proxy = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", intro)
            iface = proxy.get_interface("org.freedesktop.DBus")
            return bool(await iface.call_name_has_owner("org.kde.StatusNotifierWatcher"))
        finally:
            bus.disconnect()

    try:
        return bool(asyncio.run(asyncio.wait_for(_probe(), timeout=timeout)))
    except Exception:
        return False


class StatusNotifierTrayIcon:
    """pystray.Icon-compatible tray icon backed by D-Bus StatusNotifierItem."""

    def __init__(self, name: str, icon: Image.Image | None = None, title: str = "", menu: Menu | None = None):
        self.name = name
        self._icon_image: Image.Image | None = icon
        self._pixmap: list[list[Any]] = _pil_to_sni_pixmap(icon)
        self._title: str = title or name
        self._visible: bool = False
        self._menu: Menu | None = menu
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._sni_iface = None
        self._menu_iface = None
        self._bus = None
        self._owner = None
        self._stop_requested = False

    @property
    def icon(self) -> Image.Image | None:
        return self._icon_image

    @icon.setter
    def icon(self, value: Image.Image | None):
        self._icon_image = value
        pixmap = _pil_to_sni_pixmap(value)
        self._pixmap = pixmap
        if self._loop and self._sni_iface:
            self._loop.call_soon_threadsafe(self._apply_icon, pixmap)

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str):
        self._title = value
        if self._loop and self._sni_iface:
            self._loop.call_soon_threadsafe(self._apply_title, value)

    @property
    def visible(self) -> bool:
        return self._visible

    @visible.setter
    def visible(self, value: bool):
        self._visible = bool(value)
        if self._loop and self._sni_iface:
            self._loop.call_soon_threadsafe(self._apply_visible, self._visible)

    @property
    def menu(self) -> Menu | None:
        return self._menu

    @menu.setter
    def menu(self, value: Menu | None):
        self._menu = value
        if self._loop and self._menu_iface:
            self._loop.call_soon_threadsafe(self._apply_menu, value)

    def _apply_icon(self, pixmap: list[list[Any]]):
        if not self._sni_iface:
            return
        self._sni_iface._pixmap = pixmap
        self._sni_iface.NewIcon()
        self._sni_iface.emit_properties_changed({"IconPixmap": pixmap})

    def _apply_title(self, title: str):
        if not self._sni_iface:
            return
        self._sni_iface._title = title
        self._sni_iface.NewTitle()
        self._sni_iface.NewToolTip()
        self._sni_iface.emit_properties_changed(
            {"Title": title, "ToolTip": ["", [], title, ""]}
        )

    def _apply_visible(self, visible: bool):
        if not self._sni_iface:
            return
        status = "Active" if visible else "Passive"
        self._sni_iface._status = status
        self._sni_iface.NewStatus(status)
        self._sni_iface.emit_properties_changed({"Status": status})

    def _apply_menu(self, menu: Menu | None):
        if not self._menu_iface:
            return
        rev = self._menu_iface.set_menu(menu)
        self._menu_iface.LayoutUpdated(rev, 0)

    def _activate_fallback(self):
        if not self._menu_iface:
            return
        cb, item = self._menu_iface.default_or_preferences_action()
        if cb:
            threading.Thread(target=cb, args=(self, item), daemon=True).start()

    def stop(self):
        self._stop_requested = True
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    def run(self, setup: Callable[["StatusNotifierTrayIcon"], None] | None = None):
        asyncio.run(self._run_async(setup))

    async def _run_async(self, setup):
        from dbus_fast import PropertyAccess, Variant
        from dbus_fast.aio import MessageBus
        from dbus_fast.service import ServiceInterface, dbus_property, method, signal

        tray = self

        class _SNI(ServiceInterface):
            def __init__(self):
                super().__init__("org.kde.StatusNotifierItem")
                self._pixmap = tray._pixmap
                self._title = tray._title
                self._status = "Active" if tray._visible else "Passive"

            @dbus_property(access=PropertyAccess.READ)
            def Category(self) -> "s":
                return "ApplicationStatus"

            @dbus_property(access=PropertyAccess.READ)
            def Id(self) -> "s":
                return tray.name

            @dbus_property(access=PropertyAccess.READ)
            def Title(self) -> "s":
                return self._title

            @dbus_property(access=PropertyAccess.READ)
            def Status(self) -> "s":
                return self._status

            @dbus_property(access=PropertyAccess.READ)
            def WindowId(self) -> "u":
                return 0

            @dbus_property(access=PropertyAccess.READ)
            def IconName(self) -> "s":
                return ""

            @dbus_property(access=PropertyAccess.READ)
            def IconPixmap(self) -> "a(iiay)":
                return self._pixmap

            @dbus_property(access=PropertyAccess.READ)
            def OverlayIconName(self) -> "s":
                return ""

            @dbus_property(access=PropertyAccess.READ)
            def OverlayIconPixmap(self) -> "a(iiay)":
                return []

            @dbus_property(access=PropertyAccess.READ)
            def AttentionIconName(self) -> "s":
                return ""

            @dbus_property(access=PropertyAccess.READ)
            def AttentionIconPixmap(self) -> "a(iiay)":
                return []

            @dbus_property(access=PropertyAccess.READ)
            def AttentionMovieName(self) -> "s":
                return ""

            @dbus_property(access=PropertyAccess.READ)
            def ToolTip(self) -> "(sa(iiay)ss)":
                return ["", [], self._title, ""]

            @dbus_property(access=PropertyAccess.READ)
            def ItemIsMenu(self) -> "b":
                return True

            @dbus_property(access=PropertyAccess.READ)
            def Menu(self) -> "o":
                return "/MenuBar"

            @method()
            def ContextMenu(self, x: "i", y: "i"):
                pass

            @method()
            def Activate(self, x: "i", y: "i"):
                tray._activate_fallback()

            @method()
            def SecondaryActivate(self, x: "i", y: "i"):
                pass

            @method()
            def Scroll(self, delta: "i", orientation: "s"):
                pass

            @signal()
            def NewTitle(self):
                pass

            @signal()
            def NewIcon(self):
                pass

            @signal()
            def NewAttentionIcon(self):
                pass

            @signal()
            def NewOverlayIcon(self):
                pass

            @signal()
            def NewToolTip(self):
                pass

            @signal()
            def NewStatus(self, status: "s") -> "s":
                return status

        class _DBusMenu(ServiceInterface):
            def __init__(self, initial_menu: Menu | None):
                super().__init__("com.canonical.dbusmenu")
                self._revision = 1
                self._nodes: dict[int, dict[str, Any]] = {}
                self._children: dict[int, list[int]] = {}
                self._actions: dict[int, tuple[Any, MenuItem]] = {}
                self._build_tree(initial_menu)

            def _build_tree(self, menu: Menu | None):
                self._nodes = {0: {"children-display": Variant("s", "submenu")}}
                self._children = {0: []}
                self._actions = {}
                next_id = [1]

                def add_items(parent_id: int, items: list[Any]):
                    for entry in items:
                        nid = next_id[0]
                        next_id[0] += 1
                        self._children[parent_id].append(nid)
                        if entry is SEPARATOR:
                            self._nodes[nid] = {
                                "type": Variant("s", "separator"),
                                "visible": Variant("b", True),
                            }
                            self._children[nid] = []
                            continue

                        label = str(_eval_attr(entry.text, entry))
                        # Escape single underscores so GTK/AppIndicator does not
                        # consume them as mnemonic accelerators.
                        props: dict[str, Variant] = {
                            "label": Variant("s", label.replace("_", "__")),
                            "enabled": Variant("b", bool(_eval_attr(entry.enabled, entry))),
                            "visible": Variant("b", bool(_eval_attr(entry.visible, entry))),
                        }
                        if entry.checked is not None:
                            props["toggle-type"] = Variant("s", "checkmark")
                            props["toggle-state"] = Variant("i", 1 if _eval_attr(entry.checked, entry) else 0)
                        if isinstance(entry.action, Menu):
                            props["children-display"] = Variant("s", "submenu")
                            self._nodes[nid] = props
                            self._children[nid] = []
                            add_items(nid, entry.action.items)
                        else:
                            self._nodes[nid] = props
                            self._children[nid] = []
                            if callable(entry.action):
                                self._actions[nid] = (entry.action, entry)

                if menu is not None:
                    add_items(0, menu.items)

            def set_menu(self, menu: Menu | None) -> int:
                self._revision += 1
                self._build_tree(menu)
                return self._revision

            def default_or_preferences_action(self):
                for _nid, (cb, item) in self._actions.items():
                    if getattr(item, "default", False):
                        return cb, item
                for _nid, (cb, item) in self._actions.items():
                    if str(_eval_attr(item.text, item)).startswith("Preferences"):
                        return cb, item
                return None, None

            def _filter_props(self, node_id: int, property_names: list[str]) -> dict[str, Variant]:
                props = self._nodes.get(node_id, {})
                if not property_names:
                    return props
                allowed = set(property_names)
                return {k: v for k, v in props.items() if k in allowed}

            def _serialize_node(self, node_id: int, depth: int, property_names: list[str]) -> list[Any]:
                props = self._filter_props(node_id, property_names)
                children: list[Variant] = []
                if depth != 0:
                    next_depth = depth - 1 if depth > 0 else -1
                    for cid in self._children.get(node_id, []):
                        children.append(
                            Variant("(ia{sv}av)", self._serialize_node(cid, next_depth, property_names))
                        )
                return [node_id, props, children]

            @dbus_property(access=PropertyAccess.READ)
            def Version(self) -> "u":
                return 3

            @dbus_property(access=PropertyAccess.READ)
            def TextDirection(self) -> "s":
                return "ltr"

            @dbus_property(access=PropertyAccess.READ)
            def Status(self) -> "s":
                return "normal"

            @dbus_property(access=PropertyAccess.READ)
            def IconThemePath(self) -> "as":
                return []

            @method()
            def GetLayout(self, parentId: "i", recursionDepth: "i", propertyNames: "as") -> "u(ia{sv}av)":
                if parentId not in self._nodes:
                    return [self._revision, [parentId, {}, []]]
                return [self._revision, self._serialize_node(parentId, recursionDepth, propertyNames)]

            @method()
            def GetGroupProperties(self, ids: "ai", propertyNames: "as") -> "a(ia{sv})":
                return [[nid, self._filter_props(nid, propertyNames)] for nid in ids if nid in self._nodes]

            @method()
            def GetProperty(self, id: "i", name: "s") -> "v":
                props = self._nodes.get(id, {})
                return props.get(name, Variant("s", ""))

            @method()
            def Event(self, id: "i", eventId: "s", data: "v", timestamp: "u"):
                if eventId == "clicked" and id in self._actions:
                    cb, item = self._actions[id]
                    if bool(_eval_attr(item.enabled, item)):
                        threading.Thread(target=cb, args=(tray, item), daemon=True).start()

            @method()
            def EventGroup(self, events: "a(isvu)") -> "ai":
                errors = []
                for nid, event_id, _data, _ts in events:
                    if nid not in self._nodes:
                        errors.append(nid)
                        continue
                    if event_id == "clicked" and nid in self._actions:
                        cb, item = self._actions[nid]
                        if bool(_eval_attr(item.enabled, item)):
                            threading.Thread(target=cb, args=(tray, item), daemon=True).start()
                return errors

            @method()
            def AboutToShow(self, id: "i") -> "b":
                if id == 0 and tray._menu is not None:
                    self._build_tree(tray._menu)
                return False

            @method()
            def AboutToShowGroup(self, ids: "ai") -> "aiai":
                if 0 in ids and tray._menu is not None:
                    self._build_tree(tray._menu)
                return [[], []]

            @signal()
            def ItemsPropertiesUpdated(self, updatedProps: "a(ia{sv})", removedProps: "a(ias)") -> "a(ia{sv})a(ias)":
                return [updatedProps, removedProps]

            @signal()
            def LayoutUpdated(self, revision: "u", parent: "i") -> "ui":
                return [revision, parent]

            @signal()
            def ItemActivationRequested(self, id: "i", timestamp: "u") -> "iu":
                return [id, timestamp]

        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()

        bus = await MessageBus().connect()
        self._bus = bus
        self._sni_iface = _SNI()
        self._menu_iface = _DBusMenu(self._menu)
        bus.export("/StatusNotifierItem", self._sni_iface)
        bus.export("/MenuBar", self._menu_iface)

        service_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        await bus.request_name(service_name)

        async def register_with_watcher():
            try:
                intro = await bus.introspect("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher")
                proxy = bus.get_proxy_object("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher", intro)
                watcher = proxy.get_interface("org.kde.StatusNotifierWatcher")
                await watcher.call_register_status_notifier_item(service_name)
                logger.info("Registered tray icon with StatusNotifierWatcher (%s)", service_name)
            except Exception as exc:
                logger.warning("Could not register StatusNotifierItem: %s", exc)

        await register_with_watcher()

        # Re-register automatically if the desktop shell restarts StatusNotifierWatcher.
        try:
            dbus_intro = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
            dbus_proxy = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", dbus_intro)
            dbus_iface = dbus_proxy.get_interface("org.freedesktop.DBus")

            def _on_owner_changed(name: str, _old_owner: str, new_owner: str):
                if name == "org.kde.StatusNotifierWatcher" and new_owner:
                    asyncio.create_task(register_with_watcher())

            dbus_iface.on_name_owner_changed(_on_owner_changed)
        except Exception:
            pass

        if setup is not None:
            threading.Thread(target=setup, args=(self,), daemon=True).start()

        try:
            await self._stop_event.wait()
        finally:
            try:
                bus.disconnect()
            except Exception:
                pass
            self._bus = None
            self._sni_iface = None
            self._menu_iface = None
            self._loop = None
