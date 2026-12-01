"""Open approved apps and type into Notepad. Windows only."""
import ctypes
import os
import re
import time
from ctypes import wintypes

from appstore import load_apps

NAME = "PC control"
EXAMPLES = ["open Notepad", "type hello Boss", "open Notepad and type hello Boss"]

# Typing is allowed only while one of these is the active window.
# Don't add terminals, browsers, or chat apps: typed text could run or be sent.
TYPING_ALLOWED = {"notepad.exe"}


def active_program() -> str:
    """File name of the program that owns the active window."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # read basic info only
    if not process:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value.rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(process)


def open_app(name: str) -> str:
    apps = load_apps()   # reread each time, so control panel changes apply at once
    if name not in apps:
        return f"{name} isn't in my app list, so I didn't open anything."
    os.startfile(apps[name])
    return f"Opening {name}, Boss."


def type_text(content: str) -> str:
    from pynput.keyboard import Controller

    content = " ".join(content.split())  # no new lines or tabs, so Enter is never pressed
    if len(content) > 500:
        return "That's too long, so I didn't type it."
    keyboard = Controller()
    for i, char in enumerate(content):
        # Checked before every character, so typing stops if you switch windows.
        if active_program() not in TYPING_ALLOWED:
            if i == 0:
                return "Notepad isn't the active window, so I typed nothing. Click inside Notepad and try again."
            return "You switched windows, so I stopped typing."
        keyboard.type(char)
        time.sleep(0.01)
    return "I typed it, Boss."


def handle(text: str) -> str | None:
    both = re.fullmatch(r"open (?:the )?note ?pad,? (?:and|then),? (?:type|write)[,:]? (.+)", text, re.I)
    if both:
        if "notepad" not in load_apps():
            return "Notepad isn't in my app list, so I did nothing."
        open_app("notepad")
        for _ in range(30):               # wait up to 3 seconds for Notepad
            if active_program() == "notepad.exe":
                break
            time.sleep(0.1)
        time.sleep(0.3)
        return type_text(both.group(1))

    match = re.fullmatch(r"(?:open|launch)\b[,\s]*(?:the |my )?(.*)", text, re.I)
    if match:
        name = match.group(1).lower().strip(" ,.")
        name = " ".join(name.split())
        name = {"note pad": "notepad"}.get(name, name)
        apps = load_apps()
        if name not in apps:
            return f"I can only open {', '.join(apps) or 'apps you add in the control panel'}. I didn't open anything."
        return open_app(name)

    match = re.fullmatch(r"type\b[,:\s]+(.+)", text, re.I)
    if match:
        return type_text(match.group(1))
    return None
