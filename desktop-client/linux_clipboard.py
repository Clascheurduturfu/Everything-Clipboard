"""Linux clipboard access for ClipSync across X11, XWayland, and Wayland.

Design notes
------------
Linux desktop sessions vary widely in how background clipboard access works:

1. **Wayland compositors with data-control (KDE Plasma, Sway, Hyprland, ...):**
   When ``WAYLAND_DISPLAY`` is set and ``wl-paste`` / ``wl-copy`` succeed,
   ``wl-clipboard`` speaks natively to the compositor without requiring focus.
2. **X11 and GNOME Wayland (via XWayland):**
   GNOME Mutter intentionally omits ``wlr-data-control`` (so ``wl-paste`` fails
   on GNOME Wayland), while bridging the session clipboard to XWayland.
   An in-process X11 client (``python-xlib`` + ``XFixes``) provides:

   * Instant OS change notifications via ``XFixesSelectSelectionInput``
     (``clipboard_change_token``), avoiding repeated subprocess spawns.
   * Full ``INCR`` incremental transfer support for both reading and writing
     large images (up to 16+ MB), because X11's single-request limit is ~256 KiB.
   * File-copy detection via ``x-special/gnome-copied-files``,
     ``application/x-kde-cutselection``, and ``file://`` entries in ``text/uri-list``.
3. **CLI fallback (``xclip`` / ``xsel``):**
   Used only if neither ``wl-clipboard`` nor ``python-xlib`` is available.
"""

from __future__ import annotations

import atexit
import io
import logging
import os
import queue
import select
import shutil
import subprocess
import threading
import time
from typing import Any

logger = logging.getLogger("clipsync")

_FILE_TARGET_NAMES = (
    "x-special/gnome-copied-files",
    "x-special/KDE-copied-files",
    "x-special/mate-copied-files",
    "application/x-kde-cutselection",
)
_URI_LIST_TARGET = "text/uri-list"
_TEXT_TARGET_NAMES = (
    "UTF8_STRING",
    "text/plain;charset=utf-8",
    "text/plain",
    "STRING",
    "TEXT",
)
_IMAGE_TARGET_NAMES = (
    "image/png",
    "image/x-png",
    "image/webp",
    "image/jpeg",
    "image/bmp",
    "image/tiff",
    "image/gif",
)

_MAX_INCR_BYTES = 48 * 1024 * 1024
_X11_CHUNK_BYTES = 128 * 1024
_X11_READ_TIMEOUT = 3.0
_X11_INCR_TIMEOUT = 15.0


def _looks_like_file_uris(raw: bytes) -> bool:
    text = raw.decode("utf-8", errors="replace")
    return any(line.strip().startswith("file://") for line in text.splitlines() if line.strip() and not line.startswith("#"))


def _decode_text_bytes(raw: bytes, target_name: str) -> str:
    if not raw:
        return ""
    # Strip trailing NUL that some X11 apps include in STRING/TEXT.
    raw = raw.rstrip(b"\x00")
    if target_name in ("UTF8_STRING", "text/plain;charset=utf-8", "text/plain"):
        return raw.decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _open_pil_image(raw: bytes):
    from PIL import Image

    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


# --------------------------------------------------------------------------
# Wayland (wl-clipboard) backend
# --------------------------------------------------------------------------


class _WaylandClipboardBackend:
    """Clipboard via wl-copy / wl-paste when compositor supports data-control."""

    def __init__(self, wl_paste: str, wl_copy: str):
        self._wl_paste = wl_paste
        self._wl_copy = wl_copy

    def _list_types(self) -> list[str]:
        try:
            res = subprocess.run(
                [self._wl_paste, "--list-types"],
                capture_output=True,
                timeout=1.5,
            )
            if res.returncode != 0:
                return []
            return [line.strip() for line in res.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
        except Exception:
            return []

    def change_token(self) -> int | None:
        return None

    def has_files(self) -> bool:
        types = set(self._list_types())
        if any(name in types for name in _FILE_TARGET_NAMES):
            return True
        if _URI_LIST_TARGET in types:
            try:
                res = subprocess.run(
                    [self._wl_paste, "--type", _URI_LIST_TARGET],
                    capture_output=True,
                    timeout=1.5,
                )
                if res.returncode == 0 and _looks_like_file_uris(res.stdout):
                    return True
            except Exception:
                pass
        return False

    def get_text(self) -> str:
        types = self._list_types()
        type_set = set(types)
        for target in _TEXT_TARGET_NAMES:
            if target in type_set:
                try:
                    res = subprocess.run(
                        [self._wl_paste, "--no-newline", "--type", target],
                        capture_output=True,
                        timeout=2.0,
                    )
                    if res.returncode == 0:
                        return _decode_text_bytes(res.stdout, target)
                except Exception:
                    return ""
        return ""

    def set_text(self, text: str) -> None:
        # wl-copy forks into background to serve selection requests; never pipe stdout/stderr.
        proc = subprocess.Popen(
            [self._wl_copy],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.communicate(text.encode("utf-8"), timeout=2.0)

    def has_image(self) -> bool:
        types = set(self._list_types())
        return any(name in types for name in _IMAGE_TARGET_NAMES)

    def get_image(self):
        types = set(self._list_types())
        for target in _IMAGE_TARGET_NAMES:
            if target in types:
                try:
                    res = subprocess.run(
                        [self._wl_paste, "--type", target],
                        capture_output=True,
                        timeout=10.0,
                    )
                    if res.returncode == 0 and res.stdout:
                        return _open_pil_image(res.stdout)
                except Exception:
                    return None
        return None

    def set_image(self, png: bytes, image) -> None:
        proc = subprocess.Popen(
            [self._wl_copy, "--type", "image/png"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.communicate(png, timeout=5.0)


# --------------------------------------------------------------------------
# X11 in-process backend (python-xlib + XFixes + INCR)
# --------------------------------------------------------------------------


class _X11ClipboardBackend:
    """In-process X11 clipboard client supporting XFixes and INCR transfers."""

    def __init__(self):
        from Xlib import X, Xatom, display
        from Xlib.ext import xfixes

        self._X = X
        self._Xatom = Xatom
        self._xfixes = xfixes

        self._display = display.Display()
        screen = self._display.screen()
        self._window = screen.root.create_window(
            0, 0, 1, 1, 0, X.CopyFromParent, event_mask=X.PropertyChangeMask
        )

        self._clipboard = self._display.get_atom("CLIPBOARD")
        self._targets_atom = self._display.get_atom("TARGETS")
        self._timestamp_atom = self._display.get_atom("TIMESTAMP")
        self._multiple_atom = self._display.get_atom("MULTIPLE")
        self._incr_atom = self._display.get_atom("INCR")
        self._recv_prop = self._display.get_atom("CLIPSYNC_CLIP_DATA")
        self._time_prop = self._display.get_atom("CLIPSYNC_TIMESTAMP")

        self._text_atoms = [(name, self._display.get_atom(name)) for name in _TEXT_TARGET_NAMES]
        self._utf8_atom = self._text_atoms[0][1]
        self._text_target_atom = self._text_atoms[-1][1]
        self._image_atoms = [(name, self._display.get_atom(name)) for name in _IMAGE_TARGET_NAMES]
        self._file_atoms = [(name, self._display.get_atom(name)) for name in _FILE_TARGET_NAMES]
        self._uri_list_atom = self._display.get_atom(_URI_LIST_TARGET)
        self._atom_to_name: dict[int, str] = {}
        for name, atom in self._text_atoms + self._image_atoms + self._file_atoms:
            self._atom_to_name[atom] = name
        self._atom_to_name[self._uri_list_atom] = _URI_LIST_TARGET

        self._has_xfixes = bool(self._display.has_extension("XFIXES"))
        if self._has_xfixes:
            xfixes.query_version(self._display)
            mask = (
                xfixes.XFixesSetSelectionOwnerNotifyMask
                | xfixes.XFixesSelectionWindowDestroyNotifyMask
                | xfixes.XFixesSelectionClientCloseNotifyMask
            )
            self._display.xfixes_select_selection_input(self._window, self._clipboard, mask)
        self._display.flush()

        self._token_lock = threading.Lock()
        self._change_token = 1

        self._owned_kind: str | None = None  # "text" | "image" | None
        self._owned_text: str = ""
        self._owned_text_bytes: bytes = b""
        self._owned_image_png: bytes = b""
        self._ownership_time: int = X.CurrentTime
        self._incr_sends: dict[tuple[int, int], dict[str, Any]] = {}

        self._cached_targets_token: int = -1
        self._cached_targets: list[int] | None = None

        self._requests: queue.Queue = queue.Queue()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        self._closed = False
        self._thread = threading.Thread(target=self._event_loop, name="clipsync-x11-clip", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def _bump_token(self) -> int:
        with self._token_lock:
            self._change_token += 1
            return self._change_token

    def change_token(self) -> int | None:
        if not self._has_xfixes or self._closed:
            return None
        with self._token_lock:
            return self._change_token

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            os.write(self._wake_w, b"q")
        except OSError:
            pass
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.5)
        for fd in (self._wake_r, self._wake_w):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            self._display.close()
        except Exception:
            pass

    def _call(self, op: str, *args, timeout: float = 4.0):
        if self._closed or not self._thread.is_alive():
            return None
        done = threading.Event()
        box: list[Any] = [None, None]
        self._requests.put((op, args, done, box))
        try:
            os.write(self._wake_w, b"x")
        except OSError:
            return None
        if not done.wait(timeout=timeout):
            logger.debug("X11 clipboard request %s timed out", op)
            return None
        if box[1] is not None:
            raise box[1]
        return box[0]

    def _event_loop(self):
        xf = self._xfixes
        X = self._X
        while not self._closed:
            try:
                while self._display.pending_events():
                    ev = self._display.next_event()
                    self._handle_event(ev)
                self._drain_requests()
                self._expire_incr_sends()

                if self._closed:
                    break

                # If events arrived while draining requests, process before sleeping.
                if self._display.pending_events():
                    continue

                x_fd = self._display.fileno()
                rlist, _, _ = select.select([x_fd, self._wake_r], [], [], 1.0)
                if self._wake_r in rlist:
                    try:
                        while os.read(self._wake_r, 256):
                            pass
                    except BlockingIOError:
                        pass
            except Exception as exc:
                if not self._closed:
                    logger.debug("X11 clipboard loop error: %s", exc)
                    time.sleep(0.1)

    def _drain_requests(self):
        while True:
            try:
                op, args, done, box = self._requests.get_nowait()
            except queue.Empty:
                break
            try:
                box[0] = self._dispatch(op, *args)
            except Exception as exc:
                box[1] = exc
            finally:
                done.set()

    def _dispatch(self, op: str, *args):
        if op == "get_text":
            return self._do_get_text()
        if op == "set_text":
            return self._do_set_text(args[0])
        if op == "has_files":
            return self._do_has_files()
        if op == "has_image":
            return self._do_has_image()
        if op == "get_image":
            return self._do_get_image()
        if op == "set_image":
            return self._do_set_image(args[0])
        return None

    def _handle_event(self, ev):
        X = self._X
        xf = self._xfixes
        if isinstance(
            ev,
            (
                xf.SetSelectionOwnerNotify,
                xf.SelectionWindowDestroyNotify,
                xf.SelectionClientCloseNotify,
            ),
        ):
            if ev.selection == self._clipboard:
                if ev.owner != self._window.id:
                    self._owned_kind = None
                self._cached_targets = None
                self._bump_token()
            return

        if ev.type == X.SelectionClear and ev.atom == self._clipboard:
            self._owned_kind = None
            self._owned_text = ""
            self._owned_text_bytes = b""
            self._owned_image_png = b""
            self._cached_targets = None
            self._bump_token()
            return

        if ev.type == X.SelectionRequest and ev.selection == self._clipboard:
            self._handle_selection_request(ev)
            return

        if ev.type == X.PropertyNotify and ev.state == X.PropertyDelete:
            key = (ev.window.id, ev.atom)
            if key in self._incr_sends:
                self._advance_incr_send(key)

    def _server_timestamp(self) -> int:
        X = self._X
        self._window.change_property(self._time_prop, self._Xatom.STRING, 8, b"")
        self._display.flush()
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            while self._display.pending_events():
                ev = self._display.next_event()
                if ev.type == X.PropertyNotify and ev.window.id == self._window.id and ev.atom == self._time_prop:
                    return ev.time
                self._handle_event(ev)
            rlist, _, _ = select.select([self._display.fileno()], [], [], 0.05)
            if not rlist:
                continue
        return X.CurrentTime

    def _owned_targets(self) -> list[int]:
        base = [self._targets_atom, self._timestamp_atom, self._multiple_atom]
        if self._owned_kind == "text":
            return base + [atom for _, atom in self._text_atoms]
        if self._owned_kind == "image":
            return base + [self._image_atoms[0][1], self._image_atoms[1][1]]
        return []

    def _serve_single_target(self, requestor, target: int, prop: int) -> bool:
        X = self._X
        Xatom = self._Xatom
        if self._owned_kind is None:
            return False

        if target == self._targets_atom:
            requestor.change_property(prop, Xatom.ATOM, 32, self._owned_targets())
            return True

        if target == self._timestamp_atom:
            requestor.change_property(prop, Xatom.INTEGER, 32, [self._ownership_time])
            return True

        payload: bytes | None = None
        prop_type = target
        if self._owned_kind == "text":
            text_atom_map = {atom: name for name, atom in self._text_atoms}
            if target in text_atom_map:
                if target == Xatom.STRING:
                    payload = self._owned_text.encode("latin-1", errors="replace")
                else:
                    payload = self._owned_text_bytes
                    if target == self._text_target_atom:
                        prop_type = self._utf8_atom
        elif self._owned_kind == "image":
            if target in (self._image_atoms[0][1], self._image_atoms[1][1]):
                payload = self._owned_image_png

        if payload is None:
            return False

        if len(payload) > _X11_CHUNK_BYTES:
            try:
                requestor.change_attributes(event_mask=X.PropertyChangeMask)
            except Exception:
                pass
            requestor.change_property(prop, self._incr_atom, 32, [len(payload)])
            self._incr_sends[(requestor.id, prop)] = {
                "window": requestor,
                "prop": prop,
                "type": prop_type,
                "data": payload,
                "offset": 0,
                "expires": time.monotonic() + 30.0,
            }
            return True

        requestor.change_property(prop, prop_type, 8, payload)
        return True

    def _advance_incr_send(self, key: tuple[int, int]):
        state = self._incr_sends.get(key)
        if state is None:
            return
        data = state["data"]
        offset = state["offset"]
        win = state["window"]
        prop = state["prop"]
        prop_type = state["type"]
        try:
            if offset >= len(data):
                win.change_property(prop, prop_type, 8, b"")
                del self._incr_sends[key]
            else:
                chunk = data[offset : offset + _X11_CHUNK_BYTES]
                state["offset"] = offset + len(chunk)
                state["expires"] = time.monotonic() + 30.0
                win.change_property(prop, prop_type, 8, chunk)
            self._display.flush()
        except Exception:
            self._incr_sends.pop(key, None)

    def _expire_incr_sends(self):
        if not self._incr_sends:
            return
        now = time.monotonic()
        expired = [k for k, v in self._incr_sends.items() if now > v["expires"]]
        for k in expired:
            self._incr_sends.pop(k, None)

    def _handle_selection_request(self, ev):
        X = self._X
        from Xlib.protocol import event as xevent

        prop = ev.property if ev.property != X.NONE else ev.target
        ok = False
        try:
            if ev.target == self._multiple_atom and ev.property != X.NONE:
                prop_val = ev.requestor.get_full_property(ev.property, self._Xatom.ATOM, sizehint=256)
                if prop_val and prop_val.format == 32:
                    pairs = list(prop_val.value)
                    out_pairs = []
                    for i in range(0, len(pairs) - 1, 2):
                        t_atom, p_atom = pairs[i], pairs[i + 1]
                        if p_atom != X.NONE and self._serve_single_target(ev.requestor, t_atom, p_atom):
                            out_pairs.extend((t_atom, p_atom))
                        else:
                            out_pairs.extend((t_atom, X.NONE))
                    ev.requestor.change_property(ev.property, self._Xatom.ATOM, 32, out_pairs)
                    ok = True
            else:
                ok = self._serve_single_target(ev.requestor, ev.target, prop)
        except Exception:
            ok = False

        reply = xevent.SelectionNotify(
            time=ev.time,
            requestor=ev.requestor,
            selection=ev.selection,
            target=ev.target,
            property=prop if ok else X.NONE,
        )
        try:
            ev.requestor.send_event(reply, propagate=False)
            self._display.flush()
        except Exception:
            pass

    def _read_property_bytes(self) -> tuple[int, int, bytes] | None:
        X = self._X
        prop = self._window.get_property(self._recv_prop, X.AnyPropertyType, 0, 65536, delete=False)
        if not prop or prop.property_type == X.NONE:
            return None
        val = prop.value
        if prop.bytes_after:
            rest = self._window.get_property(self._recv_prop, X.AnyPropertyType, 65536, prop.bytes_after // 4 + 1, delete=False)
            if rest:
                val = val + rest.value
        self._window.delete_property(self._recv_prop)
        self._display.flush()
        return prop.property_type, prop.format, val

    def _read_selection_target(self, target_atom: int, timeout: float = _X11_READ_TIMEOUT) -> tuple[int, Any] | None:
        X = self._X
        owner = self._display.get_selection_owner(self._clipboard)
        if owner == X.NONE:
            return None

        self._window.delete_property(self._recv_prop)
        self._window.convert_selection(self._clipboard, target_atom, self._recv_prop, X.CurrentTime)
        self._display.flush()

        deadline = time.monotonic() + timeout
        got_notify = False
        while time.monotonic() < deadline:
            while self._display.pending_events():
                ev = self._display.next_event()
                if ev.type == X.SelectionNotify and ev.selection == self._clipboard and ev.target == target_atom:
                    if ev.property == X.NONE:
                        return None
                    got_notify = True
                    break
                self._handle_event(ev)
            if got_notify:
                break
            remaining = max(0.01, min(0.1, deadline - time.monotonic()))
            select.select([self._display.fileno()], [], [], remaining)

        if not got_notify:
            return None

        prop_info = self._read_property_bytes()
        if prop_info is None:
            return None
        prop_type, prop_format, val = prop_info
        if prop_type != self._incr_atom:
            return prop_format, bytes(val) if prop_format == 8 else list(val)

        # INCR transfer: deleting _recv_prop (already done in _read_property_bytes)
        # triggers the owner to write sequential chunks until a zero-length write.
        chunks = bytearray()
        incr_deadline = time.monotonic() + _X11_INCR_TIMEOUT
        while time.monotonic() < incr_deadline:
            got_chunk = False
            while self._display.pending_events():
                ev = self._display.next_event()
                if (
                    ev.type == X.PropertyNotify
                    and ev.window.id == self._window.id
                    and ev.atom == self._recv_prop
                    and ev.state == X.PropertyNewValue
                ):
                    got_chunk = True
                    break
                self._handle_event(ev)
            if not got_chunk:
                remaining = max(0.01, min(0.1, incr_deadline - time.monotonic()))
                select.select([self._display.fileno()], [], [], remaining)
                continue

            chunk_info = self._read_property_bytes()
            if chunk_info is None:
                break
            _, chunk_fmt, chunk_val = chunk_info
            if not chunk_val:
                return chunk_fmt, bytes(chunks)
            if chunk_fmt == 8:
                if len(chunks) + len(chunk_val) > _MAX_INCR_BYTES:
                    logger.warning("X11 INCR clipboard payload exceeded %d bytes; aborting", _MAX_INCR_BYTES)
                    return None
                chunks.extend(chunk_val)
                incr_deadline = time.monotonic() + _X11_INCR_TIMEOUT
        return None

    def _get_targets(self) -> list[int]:
        if self._owned_kind is not None:
            return self._owned_targets()
        with self._token_lock:
            tok = self._change_token
        if self._cached_targets is not None and self._cached_targets_token == tok:
            return self._cached_targets
        res = self._read_selection_target(self._targets_atom, timeout=1.5)
        if not res or res[0] != 32:
            return []
        targets = list(res[1])
        self._cached_targets = targets
        self._cached_targets_token = tok
        return targets

    def _do_set_text(self, text: str):
        ts = self._server_timestamp()
        self._owned_kind = "text"
        self._owned_text = text
        self._owned_text_bytes = text.encode("utf-8")
        self._owned_image_png = b""
        self._ownership_time = ts
        self._incr_sends.clear()
        self._cached_targets = None
        self._window.set_selection_owner(self._clipboard, ts)
        self._display.flush()
        self._bump_token()

    def _do_set_image(self, png: bytes):
        ts = self._server_timestamp()
        self._owned_kind = "image"
        self._owned_text = ""
        self._owned_text_bytes = b""
        self._owned_image_png = png
        self._ownership_time = ts
        self._incr_sends.clear()
        self._cached_targets = None
        self._window.set_selection_owner(self._clipboard, ts)
        self._display.flush()
        self._bump_token()

    def _do_has_files(self) -> bool:
        if self._owned_kind is not None:
            return False
        targets = set(self._get_targets())
        if any(atom in targets for _, atom in self._file_atoms):
            return True
        if self._uri_list_atom in targets:
            res = self._read_selection_target(self._uri_list_atom, timeout=1.5)
            if res and res[0] == 8 and _looks_like_file_uris(res[1]):
                return True
        return False

    def _do_get_text(self) -> str:
        if self._owned_kind == "text":
            return self._owned_text
        if self._owned_kind == "image":
            return ""
        targets = set(self._get_targets())
        for name, atom in self._text_atoms:
            if not targets or atom in targets:
                res = self._read_selection_target(atom, timeout=2.0)
                if res and res[0] == 8:
                    return _decode_text_bytes(res[1], name)
                if targets:
                    continue
        return ""

    def _do_has_image(self) -> bool:
        if self._owned_kind == "image":
            return True
        if self._owned_kind == "text":
            return False
        targets = set(self._get_targets())
        return any(atom in targets for _, atom in self._image_atoms)

    def _do_get_image(self):
        if self._owned_kind == "image":
            return _open_pil_image(self._owned_image_png)
        if self._owned_kind == "text":
            return None
        targets = set(self._get_targets())
        for _, atom in self._image_atoms:
            if atom in targets:
                res = self._read_selection_target(atom, timeout=_X11_INCR_TIMEOUT)
                if res and res[0] == 8 and res[1]:
                    return _open_pil_image(res[1])
        return None

    def get_text(self) -> str:
        return self._call("get_text", timeout=3.0) or ""

    def set_text(self, text: str) -> None:
        self._call("set_text", text, timeout=3.0)

    def has_files(self) -> bool:
        return bool(self._call("has_files", timeout=3.0))

    def has_image(self) -> bool:
        return bool(self._call("has_image", timeout=3.0))

    def get_image(self):
        return self._call("get_image", timeout=_X11_INCR_TIMEOUT + 1.0)

    def set_image(self, png: bytes, image) -> None:
        self._call("set_image", png, timeout=3.0)


# --------------------------------------------------------------------------
# CLI fallback (xclip / xsel)
# --------------------------------------------------------------------------


class _CliClipboardBackend:
    """Fallback when neither wl-clipboard nor python-xlib is usable."""

    def __init__(self, xclip: str | None, xsel: str | None):
        self._xclip = xclip
        self._xsel = xsel

    def change_token(self) -> int | None:
        return None

    def _xclip_targets(self) -> set[str]:
        if not self._xclip:
            return set()
        try:
            res = subprocess.run(
                [self._xclip, "-selection", "clipboard", "-o", "-t", "TARGETS"],
                capture_output=True,
                timeout=1.5,
            )
            if res.returncode != 0:
                return set()
            return {line.strip() for line in res.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()}
        except Exception:
            return set()

    def has_files(self) -> bool:
        targets = self._xclip_targets()
        if any(name in targets for name in _FILE_TARGET_NAMES):
            return True
        if _URI_LIST_TARGET in targets and self._xclip:
            try:
                res = subprocess.run(
                    [self._xclip, "-selection", "clipboard", "-o", "-t", _URI_LIST_TARGET],
                    capture_output=True,
                    timeout=1.5,
                )
                return res.returncode == 0 and _looks_like_file_uris(res.stdout)
            except Exception:
                pass
        return False

    def get_text(self) -> str:
        if self._xclip:
            res = subprocess.run(
                [self._xclip, "-selection", "clipboard", "-o"],
                capture_output=True,
                timeout=2,
            )
            if res.returncode == 0:
                return res.stdout.decode("utf-8", errors="replace")
            return ""
        if self._xsel:
            res = subprocess.run(
                [self._xsel, "--clipboard", "--output"],
                capture_output=True,
                timeout=2,
            )
            if res.returncode == 0:
                return res.stdout.decode("utf-8", errors="replace")
        return ""

    def set_text(self, text: str) -> None:
        if self._xclip:
            proc = subprocess.Popen(
                [self._xclip, "-selection", "clipboard"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            proc.communicate(text.encode("utf-8"), timeout=2)
        elif self._xsel:
            proc = subprocess.Popen(
                [self._xsel, "--clipboard", "--input"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            proc.communicate(text.encode("utf-8"), timeout=2)

    def has_image(self) -> bool:
        targets = self._xclip_targets()
        return any(name in targets for name in _IMAGE_TARGET_NAMES)

    def get_image(self):
        if not self._xclip:
            return None
        targets = self._xclip_targets()
        for target in _IMAGE_TARGET_NAMES:
            if target in targets:
                res = subprocess.run(
                    [self._xclip, "-selection", "clipboard", "-o", "-t", target],
                    capture_output=True,
                    timeout=10,
                )
                if res.returncode == 0 and res.stdout:
                    return _open_pil_image(res.stdout)
        return None

    def set_image(self, png: bytes, image) -> None:
        if not self._xclip:
            return
        proc = subprocess.Popen(
            [self._xclip, "-selection", "clipboard", "-i", "-t", "image/png"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.communicate(png, timeout=5)


# --------------------------------------------------------------------------
# Backend selection
# --------------------------------------------------------------------------

_backend_lock = threading.Lock()
_backend = None


def _wl_data_control_works(wl_paste: str) -> bool:
    try:
        res = subprocess.run(
            [wl_paste, "--list-types"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode == 0:
            return True
        err = (res.stderr or "").lower()
        # Exit code 1 with "Nothing is copied" means data-control IS working!
        if "nothing is copied" in err:
            return True
        return False
    except Exception:
        return False


def _select_backend():
    if os.environ.get("WAYLAND_DISPLAY"):
        wl_paste = shutil.which("wl-paste")
        wl_copy = shutil.which("wl-copy")
        if wl_paste and wl_copy and _wl_data_control_works(wl_paste):
            logger.info("Linux clipboard backend: Wayland (wl-clipboard)")
            return _WaylandClipboardBackend(wl_paste, wl_copy)

    if os.environ.get("DISPLAY"):
        try:
            backend = _X11ClipboardBackend()
            logger.info("Linux clipboard backend: X11 (in-process XFixes/INCR)")
            return backend
        except Exception as exc:
            logger.warning("X11 in-process clipboard unavailable (%s); falling back to CLI", exc)

    xclip = shutil.which("xclip")
    xsel = shutil.which("xsel")
    if xclip or xsel:
        logger.info("Linux clipboard backend: CLI (%s)", "xclip" if xclip else "xsel")
    else:
        logger.warning("No usable Linux clipboard backend found (install xclip/wl-clipboard or run under X11/XWayland)")
    return _CliClipboardBackend(xclip, xsel)


def _get_backend():
    global _backend
    if _backend is not None:
        return _backend
    with _backend_lock:
        if _backend is None:
            _backend = _select_backend()
        return _backend


def get_clipboard() -> str:
    return _get_backend().get_text()


def set_clipboard(text: str) -> None:
    _get_backend().set_text(text)


def clipboard_has_files() -> bool:
    return _get_backend().has_files()


def clipboard_has_image() -> bool:
    return _get_backend().has_image()


def get_clipboard_image():
    return _get_backend().get_image()


def set_clipboard_image(png: bytes, image) -> None:
    _get_backend().set_image(png, image)


def clipboard_change_token() -> int | None:
    return _get_backend().change_token()
