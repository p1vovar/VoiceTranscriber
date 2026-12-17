from __future__ import annotations

import ctypes
import os
import traceback
from pathlib import Path

# Register NVIDIA CUDA 12 DLLs before importing ctranslate2 / faster-whisper
from app.transcriber import register_cuda_dlls

register_cuda_dlls()

import webview
from webview.dom import DOMEventHandler

from app.api import TranscriberAPI
from app.config import ensure_directories

APP_DIR = Path(__file__).resolve().parent
BASE_DIR = APP_DIR.parent
WEB_DIR = APP_DIR / "web"
ICON_PATH = APP_DIR / "assets" / "icon.ico"
EXE_PATH = BASE_DIR / "VoiceTranscriber.exe"
APP_USER_MODEL_ID = "MaxP.VoiceTranscriber.App.1"


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _configure_taskbar_relaunch(hwnd: int) -> None:
    """Tell Windows Taskbar to pin VoiceTranscriber.exe + custom icon instead of pythonw.exe."""
    if os.name != "nt" or not hwnd or not EXE_PATH.exists():
        return
    try:
        from ctypes import POINTER, Structure, byref, c_void_p, c_wchar_p, cast, windll
        from ctypes.wintypes import DWORD, LONG, WORD

        class GUID(Structure):
            _fields_ = [
                ("Data1", DWORD),
                ("Data2", WORD),
                ("Data3", WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            @classmethod
            def from_str(cls, s: str) -> "GUID":
                import uuid

                u = uuid.UUID(s)
                b = u.bytes_le
                return cls.from_buffer_copy(b)

        class PROPERTYKEY(Structure):
            _fields_ = [("fmtid", GUID), ("pid", DWORD)]

        class PROPVARIANT(Structure):
            _fields_ = [
                ("vt", WORD),
                ("wReserved1", WORD),
                ("wReserved2", WORD),
                ("wReserved3", WORD),
                ("pwszVal", c_wchar_p),
                ("pad", c_void_p),
            ]

        IID_IPropertyStore = GUID.from_str("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
        FMTID_AppUserModel = GUID.from_str("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")

        # Property IDs in System.AppUserModel.*
        PKEY_ID = PROPERTYKEY(FMTID_AppUserModel, 5)
        PKEY_RELAUNCH_CMD = PROPERTYKEY(FMTID_AppUserModel, 2)
        PKEY_RELAUNCH_ICON = PROPERTYKEY(FMTID_AppUserModel, 3)
        PKEY_RELAUNCH_NAME = PROPERTYKEY(FMTID_AppUserModel, 4)

        shell32 = windll.shell32
        store_ptr = c_void_p()

        hr = shell32.SHGetPropertyStoreForWindow(
            c_void_p(hwnd), byref(IID_IPropertyStore), byref(store_ptr)
        )
        if hr != 0 or not store_ptr.value:
            return

        # IPropertyStore vtable: 0=QI, 1=AddRef, 2=Release, 6=SetValue, 7=Commit
        vtable = cast(store_ptr, POINTER(POINTER(c_void_p))).contents
        SetValue = ctypes.WINFUNCTYPE(LONG, c_void_p, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(vtable[6])
        Commit = ctypes.WINFUNCTYPE(LONG, c_void_p)(vtable[7])
        Release = ctypes.WINFUNCTYPE(DWORD, c_void_p)(vtable[2])

        def _set_str(pkey: PROPERTYKEY, value: str) -> None:
            pv = PROPVARIANT()
            pv.vt = 31  # VT_LPWSTR
            pv.pwszVal = c_wchar_p(value)
            SetValue(store_ptr, byref(pkey), byref(pv))

        _set_str(PKEY_ID, APP_USER_MODEL_ID)
        _set_str(PKEY_RELAUNCH_CMD, f'"{EXE_PATH}"')
        _set_str(PKEY_RELAUNCH_NAME, "Voice Transcriber")
        if ICON_PATH.exists():
            _set_str(PKEY_RELAUNCH_ICON, f"{ICON_PATH},0")

        Commit(store_ptr)
        Release(store_ptr)
    except Exception:
        pass


_ICON_APPLIED_WINDOWS: set[tuple[int, int]] = set()


def apply_window_icon(window: webview.Window, title: str) -> None:
    if os.name != "nt" or not ICON_PATH.exists():
        return
    try:
        native = getattr(window, "native", None)
        if native is not None:
            import System.Drawing  # type: ignore

            icon_obj = System.Drawing.Icon(str(ICON_PATH))

            def _set_icon() -> None:
                native.Icon = icon_obj

            if getattr(native, "InvokeRequired", False):
                import System  # type: ignore

                native.Invoke(System.Action(_set_icon))
            else:
                _set_icon()
    except Exception:
        pass

    try:
        from ctypes import c_int, c_uint, c_void_p, c_wchar_p
        from ctypes.wintypes import HWND, LPARAM, WPARAM

        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [c_wchar_p, c_wchar_p]
        user32.FindWindowW.restype = HWND
        user32.LoadImageW.argtypes = [c_void_p, c_wchar_p, c_uint, c_int, c_int, c_uint]
        user32.LoadImageW.restype = c_void_p
        user32.SendMessageW.argtypes = [HWND, c_uint, WPARAM, LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        hwnd = user32.FindWindowW(None, title)
        win_key = (id(window), int(hwnd)) if hwnd else None
        if hwnd and win_key not in _ICON_APPLIED_WINDOWS:
            _ICON_APPLIED_WINDOWS.add(win_key)
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040
            WM_SETICON = 0x0080
            hicon_big = user32.LoadImageW(
                None, str(ICON_PATH), IMAGE_ICON, 48, 48, LR_LOADFROMFILE
            )
            hicon_small = user32.LoadImageW(
                None, str(ICON_PATH), IMAGE_ICON, 16, 16, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
            if title == "Voice Transcriber":
                _configure_taskbar_relaunch(hwnd)
    except Exception:
        pass


def _bind_drag_and_drop(window: webview.Window, api: TranscriberAPI) -> None:
    def on_dragover(e: dict) -> None:
        pass

    def on_drop(e: dict) -> None:
        files = (e.get("dataTransfer") or {}).get("files") or []
        for f in files:
            full_path = f.get("pywebviewFullPath")
            if full_path:
                res = api.transcribe_file_path(full_path)
                if not res.get("ok") and res.get("error"):
                    api._emit("transcribe_error", {"error": res["error"]})
                break

    try:
        window.dom.document.events.dragover += DOMEventHandler(
            on_dragover, prevent_default=True, stop_propagation=False
        )
        window.dom.document.events.drop += DOMEventHandler(
            on_drop, prevent_default=True, stop_propagation=False
        )
    except Exception:
        pass


def main() -> None:
    _set_windows_app_id()
    ensure_directories()
    api = TranscriberAPI()
    index_url = (WEB_DIR / "index.html").resolve().as_uri()
    api.set_web_url(index_url)

    window = webview.create_window(
        title="Voice Transcriber",
        url=index_url,
        js_api=api,
        width=1240,
        height=820,
        min_size=(920, 620),
        background_color="#080c14",
        text_select=True,
    )
    api.bind_window(window)

    def on_shown() -> None:
        apply_window_icon(window, "Voice Transcriber")

    def on_loaded() -> None:
        apply_window_icon(window, "Voice Transcriber")
        _bind_drag_and_drop(window, api)

    def on_closed() -> None:
        api.shutdown()

    window.events.shown += on_shown
    window.events.loaded += on_loaded
    window.events.closed += on_closed

    debug_mode = os.environ.get("TRANSCRIBER_DEBUG", "0") == "1"
    start_kwargs: dict = {"debug": debug_mode}
    if ICON_PATH.exists():
        start_kwargs["icon"] = str(ICON_PATH)
    webview.start(**start_kwargs)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        err_text = traceback.format_exc()
        try:
            log_dir = BASE_DIR / "data"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "crash.log").write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        if os.name == "nt":
            try:
                ctypes.windll.user32.MessageBoxW(
                    None,
                    f"Ошибка запуска Voice Transcriber:\n{exc}\n\nПодробности в data\\crash.log",
                    "Voice Transcriber",
                    0x10,
                )
            except Exception:
                pass
        raise
