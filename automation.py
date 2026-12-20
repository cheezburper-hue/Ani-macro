"""Sending input to Roblox. Every hunting input passes through Game._guard()."""
import ctypes
import ctypes.wintypes as wt
import logging
import time

import requests

import vision
from vision import HANDLE, WindowLost, user32

log = logging.getLogger("hunter")
GAME_INFO = "https://games.roblox.com/v1/games?universeIds=9936837729"      # Animon, public page data
SCANCODES = {"w": 0x11, "a": 0x1E, "s": 0x1F, "d": 0x20, "e": 0x12, "o": 0x18,
             "left": 0x4B, "right": 0x4D}
EXTENDED = {"left", "right"}             # arrow keys need the extended-key flag
BUTTON_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010)}
DRAG_FROM = (960, 330)       # open world above the character: a right click there does nothing

user32.IsIconic.argtypes = [HANDLE]
user32.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
user32.GetForegroundWindow.restype = HANDLE
user32.SetForegroundWindow.argtypes = [HANDLE]
user32.GetWindowThreadProcessId.argtypes = [HANDLE, HANDLE]
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.WindowFromPoint.restype = HANDLE
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.GetAncestor.restype = HANDLE
user32.GetAncestor.argtypes = [HANDLE, wt.UINT]


class InputLocked(Exception):
    """A hunting input was attempted after Goku's encounter was locked."""


class InputBlocked(Exception):
    """Roblox could not be brought to the front, or something covers the click point."""


class Game:
    """What the hunter needs from a game. The simulator implements the same interface.

    click(), move() and hold() are hunting input and refuse to work once `locked` is set. Nothing
    ever clears `locked`: a new hunt builds a new Game. afk_move() and afk_click() are the
    only inputs left after that, and only AfkManager calls them.
    """

    def __init__(self):
        self.locked = False

    def _guard(self):
        if self.locked:
            raise InputLocked("hunting input is locked")

    def published(self):
        """When the developers last published the game, or None when that is unknown."""
        return None

    def click(self, point, times=1):
        self._guard()
        self._click(point, times=times)

    def move(self, point):
        self._guard()
        self._move(point)

    def hold(self, key, seconds, wait):
        """Hold a key. `wait` sleeps and may raise to abort; the key is always released."""
        self._guard()
        self._key(key, True)
        try:
            wait(seconds)
        finally:
            self._key(key, False)

    def drag(self, dx, dy, wait):
        """Hold the right mouse button and move the mouse by (dx, dy) pixels: turns the camera
        right (dx > 0) or left, and tilts it to look down (dy > 0) or up. `wait` sleeps and may
        raise to abort; the button is always let go."""
        self._guard()
        self._drag(dx, dy, wait)

    def _drag(self, dx, dy, wait):
        pass                                      # the simulator has no camera

    def afk_move(self, point):
        self._move(point)

    def afk_click(self, point, button):
        self._click(point, button)


class _KeyInput(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    class _Union(ctypes.Union):
        _fields_ = [("ki", _KeyInput), ("mi", _MouseInput)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _Union)]


def _send(item):
    if user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_Input)) != 1:
        raise InputBlocked("Windows rejected the input")


def _mouse(flags, dx=0, dy=0):
    _send(_Input(type=0, mi=_MouseInput(dx, dy, 0, flags, 0, 0)))


def key_pressed(vk):
    """True while a key is down, whichever window has focus."""
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def keep_awake(on):
    """Stop Windows from sleeping or turning the display off during a hunt."""
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000003 if on else 0x80000000)


class RobloxGame(Game):
    def __init__(self, hwnd=None):
        super().__init__()
        self.hwnd = hwnd
        self.view = None
        self.seen_at = time.monotonic()

    def attach(self):
        self.hwnd = vision.find_window()
        if not self.hwnd:
            raise WindowLost("Roblox is not running")

    def published(self):
        try:
            game = requests.get(GAME_INFO, timeout=3).json()["data"][0]
            return game["updated"][:19]                  # ISO time, so a later one sorts higher
        except (requests.RequestException, ValueError, LookupError, TypeError) as error:
            log.warning("Could not check for a game update (%s)", type(error).__name__)
            return None

    def raw(self):
        # A minimised window cannot be seen. While a Goku is held you may keep it minimised, but
        # it must come back now and then for the keep-alive click.
        if user32.IsIconic(self.hwnd) and (not self.locked or time.monotonic() - self.seen_at > 240):
            log.info("Roblox was minimised: bringing it back")
            user32.ShowWindow(self.hwnd, 9)      # SW_RESTORE, maximised again if it was before
            time.sleep(0.7)
        image = vision.capture(self.hwnd)
        self.seen_at = time.monotonic()
        return image

    def frame(self):
        image = self.raw()
        self.view = vision.View(image.shape[1], image.shape[0])
        return self.view.normalise(image)

    def _focus(self):
        if user32.GetForegroundWindow() == self.hwnd:
            return
        # Windows only lets the foreground thread hand focus over, so join it briefly.
        me = ctypes.windll.kernel32.GetCurrentThreadId()
        other = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        user32.AttachThreadInput(me, other, True)
        user32.SetForegroundWindow(self.hwnd)
        user32.AttachThreadInput(me, other, False)
        time.sleep(0.15)
        if user32.GetForegroundWindow() != self.hwnd:
            raise InputBlocked("could not bring Roblox to the front")

    def _key(self, key, down):
        if down:
            self._focus()
        # Scan codes: games ignore virtual-key-only input. 8 = scan code, 2 = key up.
        _send(_Input(type=1, ki=_KeyInput(0, SCANCODES[key], (8 if down else 10) | (key in EXTENDED), 0, 0)))

    def _move(self, point, again=True):
        """`again=False` skips the movement when the pointer is already there."""
        self._focus()
        width, height = vision.client_size(self.hwnd)
        x, y = vision.View(width, height).to_client(point)
        x, y = min(max(x, 2), width - 3), min(max(y, 2), height - 3)
        left, top = vision.client_origin(self.hwnd)
        x, y = x + left, y + top
        under = user32.GetAncestor(user32.WindowFromPoint(wt.POINT(x, y)), 2)
        if under != self.hwnd:
            raise InputBlocked("another window covers Roblox")
        now = wt.POINT()
        user32.GetCursorPos(ctypes.byref(now))
        if not again and (now.x, now.y) == (x, y):
            return
        user32.SetCursorPos(x, y)
        # Roblox only notices the pointer after real mouse movement.
        _mouse(0x0001, 1, 0)
        time.sleep(0.03)
        _mouse(0x0001, -1, 0)
        time.sleep(0.05)

    def _drag(self, dx, dy, wait):
        self._move(DRAG_FROM)
        down, up = BUTTON_FLAGS["right"]
        _mouse(down)
        try:
            steps = max(abs(dx), abs(dy)) // 8 or 1
            for i in range(steps):               # small steps, as a hand would, so Roblox sees them all
                _mouse(0x0001, dx * (i + 1) // steps - dx * i // steps,
                       dy * (i + 1) // steps - dy * i // steps)
                wait(0.01)
        finally:
            _mouse(up)

    def _click(self, point, button="left", times=1):
        self._move(point, again=times == 1)
        down, up = BUTTON_FLAGS[button]
        for _ in range(times):
            _mouse(down)
            time.sleep(0.05 if times == 1 else 0.001)
            _mouse(up)
            if times > 1:
                time.sleep(0.001)
