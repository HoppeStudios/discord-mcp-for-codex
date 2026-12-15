"""Guarded Windows native input for Discord's UIA-identified Slate editor.

UIA Value.SetValue bypasses Slate's model and must never be used for drafts.
Native Unicode input generates actual editor events. No clipboard or mouse input.
"""
import contextlib
import ctypes
from ctypes import wintypes
import time

KEYUP = 0x0002
UNICODE = 0x0004
VK_RETURN, VK_SHIFT, VK_CONTROL, VK_BACK, VK_A = 13, 16, 17, 8, 65
MODIFIERS = (16, 17, 18, 91, 92)


def text_events(text):
    """UTF-16 packets preserve Unicode; Shift+Enter inserts lines, never bare Enter."""
    events = []
    for char in text:
        if char == '\n':
            events += [(VK_SHIFT, 0, 0), (VK_RETURN, 0, 0), (VK_RETURN, 0, KEYUP), (VK_SHIFT, 0, KEYUP)]
        else:
            raw = char.encode('utf-16-le')
            for i in range(0, len(raw), 2):
                unit = int.from_bytes(raw[i:i+2], 'little')
                events += [(0, unit, UNICODE), (0, unit, UNICODE | KEYUP)]
    return events


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('mouseData', wintypes.DWORD),
                ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class INPUT_UNION(ctypes.Union):
    _fields_ = [('ki', KEYBDINPUT), ('mi', MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('data', INPUT_UNION)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]


class NativeEditorInput:
    def __init__(self, ui, checkpoint, idle_seconds=1.5):
        import win32gui
        import win32api
        self.ui, self.checkpoint = ui, checkpoint
        self.gui, self.api = win32gui, win32api
        self.idle_seconds = idle_seconds
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
        self.user32.GetLastInputInfo.restype = wintypes.BOOL

    def wait_idle(self):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.checkpoint()
            info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
            if not self.user32.GetLastInputInfo(ctypes.byref(info)):
                raise RuntimeError('input_state_unavailable: no keyboard input was attempted.')
            idle_ms = (self.api.GetTickCount() - info.dwTime) & 0xffffffff
            held = any(self.api.GetAsyncKeyState(key) & 0x8000 for key in MODIFIERS)
            if idle_ms >= self.idle_seconds * 1000 and not held:
                return
            time.sleep(.1)
        raise RuntimeError('user_input_busy: user input was left untouched; retry later with the same request ID.')

    def send(self, events):
        self.checkpoint()
        if not events:
            return
        values = (INPUT * len(events))()
        for item, (vk, scan, flags) in zip(values, events):
            item.type = 1
            item.data.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
        sent = self.user32.SendInput(len(events), values, ctypes.sizeof(INPUT))
        if sent != len(events):
            # Release only keys accepted in this batch. Never repeat text or key-down.
            held = {}
            for vk, scan, flags in events[:sent]:
                key = (vk, scan, flags & UNICODE)
                if flags & KEYUP:
                    held.pop(key, None)
                else:
                    held[key] = (vk, scan, flags | KEYUP)
            if held:
                releases = (INPUT * len(held))()
                for item, (vk, scan, flags) in zip(releases, reversed(list(held.values()))):
                    item.type = 1
                    item.data.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
                self.user32.SendInput(len(releases), releases, ctypes.sizeof(INPUT))
            raise RuntimeError('native_input_incomplete: inspect the draft/receipt; input was not repeated.')

    @contextlib.contextmanager
    def focused(self, editor, state):
        self.wait_idle()
        self.ui.assert_current(state)
        minimized = bool(self.gui.IsIconic(self.ui.hwnd))
        if not editor.IsEnabled or (editor.IsOffscreen and not minimized):
            raise RuntimeError('editor_unavailable: make the Discord editor visible before input.')
        before = self.gui.GetForegroundWindow()
        try:
            # Use Windows' supported application activation by the verified PID,
            # not keyboard shortcuts or an input-thread attachment workaround.
            if minimized or self.gui.GetForegroundWindow() != self.ui.hwnd:
                self.ui.activate_window()
            if editor.IsOffscreen:
                raise RuntimeError('editor_unavailable: restored editor is still offscreen; no input was attempted.')
            self.ui.root.SetFocus()
            editor.SetFocus()
            # Allow the app to settle, then independently verify real foreground.
            time.sleep(.15)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                self.checkpoint()
                if self.gui.GetForegroundWindow() == self.ui.hwnd and editor.HasKeyboardFocus:
                    break
                time.sleep(.05)
            if self.gui.GetForegroundWindow() != self.ui.hwnd or not editor.HasKeyboardFocus:
                raise RuntimeError('editor_focus_unconfirmed: leave the verified Discord window foreground; no text or submit input was attempted.')
            self.ui.assert_current(state)
            self.checkpoint()
            yield
        finally:
            # Restore only our own transient activation, never a user's switch. A mouse
            # move is not a switch, so it must not keep Discord in front of the owner.
            current = self.gui.GetForegroundWindow()
            if current == self.ui.hwnd and before and before != self.ui.hwnd and self.gui.IsWindow(before):
                try:
                    self.gui.SetForegroundWindow(before)
                except Exception:
                    pass  # Windows may refuse; the owner keeps whatever window they see.
            if minimized and not self.gui.IsIconic(self.ui.hwnd):
                self.ui.minimize_window()

    def type_text(self, editor, text, state):
        with self.focused(editor, state):
            if not self.ui.is_empty(self.ui.value(editor)):
                raise RuntimeError('draft_present: existing draft was preserved.')
            self.send(text_events(text))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                self.checkpoint()
                if self.ui.value(editor) == text:
                    return
                time.sleep(.05)
            raise RuntimeError('draft_unconfirmed: native editor input did not match (observed_utf16_units=' + str(len(self.ui.value(editor).encode('utf-16-le')) // 2) + ', foreground=' + str(self.gui.GetForegroundWindow() == self.ui.hwnd) + ', editor_focus=' + str(bool(editor.HasKeyboardFocus)) + '); no submission was attempted.')
    def clear_editor(self, editor, state):
        """Select all and delete so a preserved draft no longer blocks a send."""
        with self.focused(editor, state):
            self.send([(VK_CONTROL, 0, 0), (VK_A, 0, 0), (VK_A, 0, KEYUP), (VK_CONTROL, 0, KEYUP)])
            self.send([(VK_BACK, 0, 0), (VK_BACK, 0, KEYUP)])
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                self.checkpoint()
                if self.ui.is_empty(self.ui.value(editor)):
                    return
                time.sleep(.05)
            raise RuntimeError('draft_clear_unconfirmed: the preserved draft was not cleared; no submission was attempted.')

    def button(self, editor, content, state, invoke):
        with self.focused(editor, state):
            if self.ui.value(editor) != content:
                raise RuntimeError('draft_changed: Send was not invoked.')
            self.checkpoint()
            invoke()  # One invocation only, after the durable pending receipt.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not self.ui.is_empty(self.ui.value(editor)):
                self.checkpoint()
                time.sleep(.05)

    def enter(self, editor, content, state):
        with self.focused(editor, state):
            if self.ui.value(editor) != content:
                raise RuntimeError('draft_changed: Enter was not sent.')
            # Both events are submitted once in one native batch, after a durable pending receipt.
            self.send([(VK_RETURN, 0, 0), (VK_RETURN, 0, KEYUP)])
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not self.ui.is_empty(self.ui.value(editor)):
                self.checkpoint()
                time.sleep(.05)
