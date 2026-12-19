"""Live input injection on Windows via SendInput (ctypes, no new dependencies).

Every event carries OUR_TAG in dwExtraInfo so the low-level input hook can
tell agent input from real user input, like kCGEventSourceUserData on macOS.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from .._win32 import OUR_TAG, ensure_dpi_aware
from .events import OSEvent

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def normalize_absolute(x: float, y: float, left: int, top: int, width: int, height: int) -> tuple[int, int]:
    """Virtual-screen pixel -> SendInput ABSOLUTE 0..65535 coordinates."""

    def axis(value: float, origin: int, span: int) -> int:
        if span <= 1:
            return 0
        scaled = round((value - origin) * 65535 / (span - 1))
        return max(0, min(65535, int(scaled)))

    return axis(x, left, width), axis(y, top, height)


# Canonical key names from act/keys.py -> Windows virtual-key codes.
VK_NAMES: dict[str, int] = {}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_NAMES[_ch] = ord(_ch.upper())
for _ch in "0123456789":
    VK_NAMES[_ch] = ord(_ch)
VK_NAMES.update(
    {
        "=": 0xBB,
        "+": 0xBB,
        "-": 0xBD,
        "[": 0xDB,
        "]": 0xDD,
        "'": 0xDE,
        ";": 0xBA,
        "\\": 0xDC,
        ",": 0xBC,
        "/": 0xBF,
        ".": 0xBE,
        "`": 0xC0,
        "return": 0x0D,
        "tab": 0x09,
        "space": 0x20,
        "delete": 0x08,
        "escape": 0x1B,
        "forwarddelete": 0x2E,
        "home": 0x24,
        "end": 0x23,
        "pageup": 0x21,
        "pagedown": 0x22,
        "left": 0x25,
        "up": 0x26,
        "right": 0x27,
        "down": 0x28,
        "help": 0x2F,
        "capslock": 0x14,
        "f1": 0x70,
        "f2": 0x71,
        "f3": 0x72,
        "f4": 0x73,
        "f5": 0x74,
        "f6": 0x75,
        "f7": 0x76,
        "f8": 0x77,
        "f9": 0x78,
        "f10": 0x79,
        "f11": 0x7A,
        "f12": 0x7B,
        "volumeup": 0xAF,
        "volumedown": 0xAE,
        "mute": 0xAD,
        # Meta/Super is called cmd in the shared grammar; option is Alt.
        "cmd": 0x5B,
        "shift": 0xA0,
        "option": 0xA4,
        "control": 0xA2,
        "rightcmd": 0x5C,
        "rightshift": 0xA1,
        "rightoption": 0xA5,
        "rightcontrol": 0xA3,
    }
)

EXTENDED_VKS = frozenset(
    {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x90, 0x2C, 0x91, 0x5B, 0x5C, 0xA3, 0xA5}
)

BUTTON_DOWN = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}
BUTTON_UP = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}


class WindowsBackend:
    name = "sendinput"

    def __init__(self) -> None:
        ensure_dpi_aware()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self._user32.SendInput.restype = wintypes.UINT

    def _dispatch(self, inputs: list[INPUT]) -> None:
        if not inputs:
            return
        array = (INPUT * len(inputs))(*inputs)
        sent = self._user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
        if sent != len(inputs):
            err = ctypes.get_last_error()
            raise OSError(
                err or 1,
                f"SendInput failed ({sent}/{len(inputs)} events); the target window may be elevated (UIPI)",
            )

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        metrics = self._user32.GetSystemMetrics
        return (
            metrics(SM_XVIRTUALSCREEN),
            metrics(SM_YVIRTUALSCREEN),
            metrics(SM_CXVIRTUALSCREEN),
            metrics(SM_CYVIRTUALSCREEN),
        )

    def _move_inputs(self, x: float, y: float) -> list[INPUT]:
        left, top, width, height = self._virtual_screen()
        nx, ny = normalize_absolute(x, y, left, top, width, height)
        return [_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)]

    def _vk_inputs(self, vk: int, up: bool) -> list[INPUT]:
        scan = int(self._user32.MapVirtualKeyW(vk, 0)) & 0xFF  # MAPVK_VK_TO_VSC
        flags = KEYEVENTF_KEYUP if up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        return [_key_input(vk=vk, scan=scan, flags=flags)]

    def post(self, e: OSEvent) -> None:
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
            return
        if e.kind in {"mouse_move", "mouse_drag", "mouse_down", "mouse_up", "scroll"}:
            inputs: list[INPUT] = []
            # Mouse down/up and scroll act at the cursor: position it first when
            # the event carries coordinates, matching QuartzBackend's placement.
            if e.x is not None and e.y is not None:
                inputs += self._move_inputs(e.x, e.y)
            if e.kind == "mouse_down":
                if e.button not in BUTTON_DOWN:
                    raise ValueError(f"unknown mouse button {e.button!r}")
                inputs.append(_mouse_input(BUTTON_DOWN[e.button]))
            elif e.kind == "mouse_up":
                if e.button not in BUTTON_UP:
                    raise ValueError(f"unknown mouse button {e.button!r}")
                inputs.append(_mouse_input(BUTTON_UP[e.button]))
            elif e.kind == "scroll":
                # OSEvent scroll deltas are CGEvent line units: vertical negative
                # = down (Windows wheel negative = down), horizontal positive =
                # left (Windows HWHEEL positive = right).
                if e.dy:
                    inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=e.dy * WHEEL_DELTA))
                if e.dx:
                    inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=-e.dx * WHEEL_DELTA))
            self._dispatch(inputs)
            return
        if e.kind in {"key_down", "key_up"}:
            vk = VK_NAMES.get(e.key or "")  # already canonicalized by the parser
            if vk is None:
                raise ValueError(f"unavailable key on Windows: {e.key!r}")
            self._dispatch(self._vk_inputs(vk, up=e.kind == "key_up"))
            return
        if e.kind == "unicode":
            # Line breaks and tabs go as VK_RETURN / VK_TAB: most Windows controls
            # ignore a KEYEVENTF_UNICODE LF or TAB. Everything else is UTF-16 units.
            text = (e.text or "").replace("\r\n", "\n")
            inputs = []
            for ch in text:
                vk = VK_NAMES["return"] if ch in ("\n", "\r") else VK_NAMES["tab"] if ch == "\t" else None
                if vk is not None:
                    inputs.extend(self._vk_inputs(vk, up=False))
                    inputs.extend(self._vk_inputs(vk, up=True))
                    continue
                units = ch.encode("utf-16-le")
                for i in range(0, len(units), 2):
                    code_unit = units[i] | (units[i + 1] << 8)
                    inputs.append(_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE))
                    inputs.append(_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            self._dispatch(inputs)
            if inputs:
                time.sleep(0.004)
            return
        raise ValueError(f"unknown event kind {e.kind}")


_WIN_ALIASES: dict[str, str] = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "system settings": "ms-settings:",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
}
_WIN_FOLDERS = frozenset({"downloads", "desktop", "documents", "pictures", "music", "videos"})


def _app_paths_lookup(exe_name: str) -> str | None:
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "")
                if isinstance(val, str) and val.strip():
                    return val.strip().strip('"')
        except OSError:
            continue
    return None


def _start_menu_shortcut(query: str) -> str | None:
    import os
    from pathlib import Path

    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    q = query.lower().removesuffix(".lnk").removesuffix(".exe").strip()
    if not q:
        return None
    exact: list[Path] = []
    partial: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == q:
                exact.append(lnk)
            elif q in stem:
                partial.append(lnk)
    if len(exact) == 1:
        return str(exact[0])
    if not exact and len(partial) == 1:
        return str(partial[0])
    return None


def open_target_windows(name: str) -> tuple[str | None, str | None]:
    """Open a safe URL, standard user folder, or installed Windows app.

    Returns (opened_name, error_message). Never executes arbitrary shell text.
    """
    import os
    import shutil
    import subprocess
    import webbrowser
    from pathlib import Path

    from ..open_links import SCHEME, link_error

    target = name.strip()
    if not target:
        return None, "open target is empty"
    if SCHEME.match(target):
        if err := link_error(target):
            return None, err
        webbrowser.open(target)
        return target, None
    if target.lower() in _WIN_FOLDERS:
        folder = Path.home() / target.capitalize()
        if folder.is_dir():
            os.startfile(str(folder))
            return target, None
    if target.startswith(("~/", "~\\")):
        candidate = (Path.home() / target[2:]).resolve()
        try:
            candidate.relative_to(Path.home().resolve())
        except ValueError:
            return None, f"open path {name!r} is outside home folder"
        if candidate.exists():
            os.startfile(str(candidate))
            return str(candidate), None

    low = target.lower()
    mapped = _WIN_ALIASES.get(low)
    if mapped == "ms-settings:":
        os.startfile("ms-settings:")
        return "Settings", None
    exe_name = mapped or (target if low.endswith(".exe") else f"{target}.exe")
    if app_path := _app_paths_lookup(exe_name):
        subprocess.Popen(
            [app_path],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return target, None
    if lnk := _start_menu_shortcut(target):
        os.startfile(lnk)
        return target, None
    for cand in ([mapped] if mapped else []) + [target, exe_name]:
        if resolved := shutil.which(cand):
            subprocess.Popen(
                [resolved],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return target, None
    return None, f"could not find Windows app or folder {name!r}"
