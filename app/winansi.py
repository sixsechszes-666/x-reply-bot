"""winansi.py — enable ANSI/VT colour + screen-clear escape codes on Windows.

A fresh Windows Sandbox (and the classic conhost.exe) starts with Virtual
Terminal processing DISABLED, so escape sequences like \x1b[32m or \x1b[2J get
printed literally (e.g. the menu shows raw  ←[2J←[H  garbage) instead of being
applied. Importing this module once at startup flips the flag on, with no extra
pip dependency. colorama is used as a secondary fallback if it happens to be
installed.

Usage:  import winansi   # side effect: VT enabled
"""
from __future__ import annotations

import sys


def enable() -> None:
    if sys.platform != "win32":
        return
    # 1) primary: colorama (in requirements; also wraps redirected output)
    try:
        import colorama

        colorama.just_fix_windows_console()
        return
    except Exception:
        pass
    # 2) fallback (no dependency): turn on ENABLE_VIRTUAL_TERMINAL_PROCESSING
    #    directly, in case colorama isn't installed yet.
    try:
        import ctypes

        k = ctypes.windll.kernel32
        for std in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            h = k.GetStdHandle(std)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)
    except Exception:
        pass


enable()
