"""Seeing the game: window capture, normalisation, OCR and screen-element recognition.

All recognition works on "reference frames": the Roblox client area scaled so it is
REF_H pixels tall and centred in REF_W. View.to_client() maps a reference point back
to real client pixels, so nothing depends on window position or size.
"""
import ctypes
import ctypes.wintypes as wt
import difflib
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import cv2
import numpy as np
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

REF_W, REF_H = 1920, 1009

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, not scaled ones
except OSError:
    pass  # already set by Qt

HANDLE = ctypes.c_void_p
user32.FindWindowW.restype = HANDLE
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.GetDC.restype = HANDLE
user32.GetDC.argtypes = [HANDLE]
user32.ReleaseDC.argtypes = [HANDLE, HANDLE]
user32.PrintWindow.argtypes = [HANDLE, HANDLE, wt.UINT]
user32.GetClientRect.argtypes = [HANDLE, ctypes.POINTER(wt.RECT)]
user32.ClientToScreen.argtypes = [HANDLE, ctypes.POINTER(wt.POINT)]
user32.IsIconic.argtypes = [HANDLE]
user32.IsWindow.argtypes = [HANDLE]
gdi32.CreateCompatibleDC.restype = HANDLE
gdi32.CreateCompatibleDC.argtypes = [HANDLE]
gdi32.CreateCompatibleBitmap.restype = HANDLE
gdi32.CreateCompatibleBitmap.argtypes = [HANDLE, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = HANDLE
gdi32.SelectObject.argtypes = [HANDLE, HANDLE]
gdi32.DeleteObject.argtypes = [HANDLE]
gdi32.DeleteDC.argtypes = [HANDLE]
gdi32.GetDIBits.argtypes = [HANDLE, HANDLE, wt.UINT, wt.UINT, HANDLE, HANDLE, wt.UINT]


class WindowLost(Exception):
    """Roblox is closed, minimised or could not be captured."""


# --- window + capture ---------------------------------------------------------

def find_window():
    """The Roblox player window handle. Class + title, so a browser tab never matches."""
    return user32.FindWindowW("WINDOWSCLIENT", "Roblox")


class View:
    """Maps between reference coordinates and real client pixels."""

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.scale = REF_H / height

    def to_client(self, point):
        x, y = point
        return (round((x - REF_W / 2) / self.scale + self.width / 2), round(y / self.scale))

    def normalise(self, image):
        if image.shape[:2] == (REF_H, REF_W):
            return image
        w = round(self.width * self.scale)
        interp = cv2.INTER_AREA if self.scale < 1 else cv2.INTER_CUBIC
        image = cv2.resize(image, (w, REF_H), interpolation=interp)
        if w >= REF_W:
            left = (w - REF_W) // 2
            return image[:, left:left + REF_W].copy()
        left = (REF_W - w) // 2
        return cv2.copyMakeBorder(image, 0, 0, left, REF_W - w - left, cv2.BORDER_CONSTANT)


def client_size(hwnd):
    rect = wt.RECT()
    if not user32.IsWindow(hwnd) or not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise WindowLost("Roblox window is gone")
    return rect.right, rect.bottom


def client_origin(hwnd):
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def capture(hwnd):
    """BGR image of the Roblox client area, even when other windows cover it."""
    w, h = client_size(hwnd)
    if user32.IsIconic(hwnd) or w < 200 or h < 200:
        raise WindowLost("Roblox window is minimised")
    dc = user32.GetDC(hwnd)
    mem = gdi32.CreateCompatibleDC(dc)
    bmp = gdi32.CreateCompatibleBitmap(dc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        # 3 = PW_CLIENTONLY | PW_RENDERFULLCONTENT
        if not user32.PrintWindow(hwnd, mem, 3):
            raise WindowLost("Windows refused to capture Roblox")
        header = np.zeros(10, np.int32)  # BITMAPINFOHEADER: size, w, -h, planes|bpp
        header[:4] = 40, w, -h, 1 | (32 << 16)
        buf = np.empty((h, w, 4), np.uint8)
        gdi32.SelectObject(mem, old)  # GetDIBits needs the bitmap deselected
        if gdi32.GetDIBits(dc, bmp, 0, h, buf.ctypes.data, header.ctypes.data, 0) != h:
            raise WindowLost("Windows returned an incomplete capture")
        return buf[:, :, :3].copy()
    finally:
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, dc)


# --- OCR ------------------------------------------------------------------------

_ocr = None
# Windows refuses to wait for OCR on a GUI thread, so every read runs on this one.
_ocr_thread = ThreadPoolExecutor(1, "ocr")


def ocr(image):
    """Text in a BGR image, through the OCR engine built into Windows."""
    return _ocr_thread.submit(_read_text, image).result(timeout=10)


def _read_text(image):
    global _ocr
    if _ocr is None:
        _ocr = OcrEngine.try_create_from_language(Language("en-US")) \
            or OcrEngine.try_create_from_user_profile_languages()
        if _ocr is None:
            raise RuntimeError("Windows OCR has no language installed "
                               "(Settings > Time & language > Language > English)")
    bgra = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    h, w = bgra.shape[:2]
    writer = DataWriter()
    writer.write_bytes(bgra.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)
    return " ".join(line.text for line in _ocr.recognize_async(bitmap).get().lines)


def plain(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def similarity(a, b):
    """0..1 likeness of two texts, ignoring case, spaces and punctuation."""
    a, b = plain(a), plain(b)
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0


def contains(text, line):
    """0..1: how much of `text` appears, in order, inside `line`.

    The bubble shows long lines in pages, so the text on screen is often only a part.
    """
    a, b = plain(text), plain(line)
    if len(a) < 8:
        return 0.0
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return sum(m.size for m in blocks if m.size > 1) / len(a)


# --- screen elements (reference coordinates: left, top, right, bottom) -------------

BUBBLE_BOX = (270, 78, 1680, 305)
BUBBLE_TEXT = (330, 95, 1530, 275)
BUBBLE_FILL = (420, 110, 1480, 240)
MARKER_BOX = (1595, 225, 1660, 275)      # red triangle, shown when a line is complete
PANEL_BOX = (1130, 320, 1650, 660)       # where the YES / NO panel opens
MAT_BOX = (480, 780, 840, 940)           # red mat below the spawn point
DOOR_BOX = (620, 195, 830, 390)          # fixed scenery that proves the spawn camera angle
ADVANCE_POINT = (900, 175)               # on the bubble: far from YES / NO
OLD_MAN_AT = (1140, 428)                 # his head after the walk

SATISFIED = "Were you satisfied with the result?"
REPEAT = "Do you want to do it again?"
GOOD_LUCK = "Good luck shiny hunting!"
ARRIVAL = "Ah! Oh good. Saiyan Kid, welcome home, my boy."


def crop(image, box):
    return image[box[1]:box[3], box[0]:box[2]]


def hsv(image, box=None):
    """H, S, V planes as ints, optionally of one box."""
    planes = cv2.cvtColor(crop(image, box) if box else image, cv2.COLOR_BGR2HSV)
    return planes[:, :, 0].astype(int), planes[:, :, 1].astype(int), planes[:, :, 2].astype(int)


@dataclass
class Dialogue:
    open: bool = False     # a speech bubble is on screen
    ready: bool = False    # its text is complete and waits for input
    text: str = ""         # what is typed so far; all of it once ready


def read_dialogue(frame):
    _, s, v = hsv(frame, BUBBLE_FILL)
    if ((s < 40) & (v > 190)).mean() < 0.6:
        return Dialogue()
    h, s, v = hsv(frame, MARKER_BOX)
    ready = (((h < 8) | (h > 170)) & (s > 120) & (v > 60) & (v < 215)).mean() >= 0.15
    return Dialogue(True, bool(ready), ocr(crop(frame, BUBBLE_TEXT)))


@dataclass(frozen=True)
class Buttons:
    yes: tuple   # left, top, right, bottom
    no: tuple

    @staticmethod
    def centre(box):
        return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2

    def close_to(self, other):
        return all(abs(a - b) <= 3 for a, b in zip(self.yes + self.no, other.yes + other.no))


def _blobs(mask, min_size, max_size):
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    for x, y, w, h, area in stats[1:].tolist():
        if min_size[0] <= w <= max_size[0] and min_size[1] <= h <= max_size[1] and area > 0.7 * w * h:
            yield (x, y, x + w, y + h)


def find_buttons(frame):
    """The YES / NO pair: a green plate with a red plate directly under it, or None."""
    h, s, v = hsv(frame, PANEL_BOX)
    ox, oy = PANEL_BOX[:2]
    reds = list(_blobs(((h >= 172) | (h <= 3)) & (s > 110) & (v > 60), (190, 50), (300, 90)))
    for g in _blobs((h >= 55) & (h <= 85) & (s > 70) & (v > 60), (230, 65), (340, 105)):
        for r in reds:
            if abs((g[0] + g[2]) - (r[0] + r[2])) < 50 and -5 <= r[1] - g[3] <= 25:
                yes, no = ((b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy) for b in (g, r))
                if _has_label(frame, yes) and _has_label(frame, no):
                    return Buttons(yes, no)
    return None


def _has_label(frame, box):
    """White lettering in the middle of a plate; a bare coloured shape has none."""
    cx, cy = Buttons.centre(box)
    _, s, v = hsv(frame, (cx - 45, cy - 20, cx + 45, cy + 20))
    return 0.08 < ((s < 60) & (v > 170)).mean() < 0.6


class Landmarks:
    """Template matches for fixed scenery."""

    def __init__(self, assets):
        def load(name):
            image = cv2.imread(str(assets / name), cv2.IMREAD_GRAYSCALE)
            if image is None:
                raise FileNotFoundError(assets / name)
            return image
        self.door, self.old_man = load("door.png"), load("old_man.png")

    @staticmethod
    def _match(frame, template, box):
        area = cv2.cvtColor(crop(frame, box), cv2.COLOR_BGR2GRAY)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
        return score, (x + box[0], y + box[1])

    def at_spawn(self, frame):
        h, s, v = hsv(frame, MAT_BOX)
        if (((h < 4) | (h > 176)) & (s > 200) & (v > 200)).mean() < 0.5:
            return False
        left, top, right, bottom = DOOR_BOX
        score, (x, y) = self._match(frame, self.door, (left - 60, top - 60, right + 60, bottom + 60))
        return score > 0.8 and abs(x - left) <= 12 and abs(y - top) <= 12

    def find_old_man(self, frame):
        """Centre of the old man's head near the couch, or None."""
        cx, cy = OLD_MAN_AT
        score, (x, y) = self._match(frame, self.old_man, (cx - 260, cy - 130, cx + 260, cy + 130))
        h, w = self.old_man.shape
        return (x + w // 2, y + h // 2) if score > 0.7 else None


def read_picture(path):
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("not a picture this app can read")
    return image


def load_picture(path):
    """A saved screenshot as a reference frame. Full-desktop ones lose title and task bar."""
    image = read_picture(path)
    height, width = image.shape[:2]
    if abs(width / height - 16 / 9) < 0.01:
        image = image[round(height * 23 / 1080):round(height * 1032 / 1080)]
    return View(image.shape[1], image.shape[0]).normalise(image)


def ocr_lines(image):
    """[(text, (left, top, right, bottom))] for every line Windows OCR finds."""
    return _ocr_thread.submit(_read_lines, image).result(timeout=10)


def _read_lines(image):
    _read_text(image[:8, :8])          # makes sure the engine exists
    bgra = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    h, w = bgra.shape[:2]
    writer = DataWriter()
    writer.write_bytes(bgra.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)
    found = []
    for line in _ocr.recognize_async(bitmap).get().lines:
        boxes = [word.bounding_rect for word in line.words]
        found.append((line.text, (int(min(b.x for b in boxes)), int(min(b.y for b in boxes)),
                                  int(max(b.x + b.width for b in boxes)),
                                  int(max(b.y + b.height for b in boxes)))))
    return found
