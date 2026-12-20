"""A fake game made from the user's own recording, so the hunt can run without Roblox.

It plays assets/recording.mp4, stops wherever the real game waits for input, and only
moves on when the right input arrives. Anything that would hurt a real hunt is recorded in
`violations`. Shiny encounters are made by repainting Goku with the colours of the shiny
reference picture: no real in-game footage of a shiny exists yet.
"""
from pathlib import Path

import cv2
import numpy as np

from automation import Game
from vision import REF_H, find_buttons, read_dialogue

FPS = 10
ASSETS = Path(__file__).parent / "assets"
GOKU_FRAMES = range(183, 331)
# The bubble of the last line before him is gone at 185 and his own opens at 192. Spam clicks may
# run over by 0.2 s into that gap, never further.
UNTOUCHABLE = range(187, 331)

# (frame where the game waits, last frame of the idle loop, what it waits for)
SPAWN, HALFWAY, ARRIVED = 0, 22, 36
WAITS = {
    SPAWN: (4, "w"), HALFWAY: (24, "d"), ARRIVED: (37, "old man"),
    **{f: (f, "click") for f in (61, 67, 92, 98, 108, 118, 156, 161, 165, 172, 177)},
    201: (227, "click"),                                   # "welcome home": Goku stands still
    **{f: (f, "click") for f in (240, 245, 252, 256, 288, 295, 302, 306, 310, 314, 320, 327)},
    357: (359, "no"), 379: (379, "yes"), 390: (390, "click"),
}
JUMPS = {
    SPAWN: HALFWAY, HALFWAY: ARRIVED, ARRIVED: 42, 357: 367, 379: 384,
    # A clicked page goes away at once, however long the player looked at it in the recording.
    61: 63, 67: 72, 92: 97, 98: 102, 108: 111, 118: 150, 156: 158, 161: 164, 165: 169, 172: 174,
    177: 185, 201: 232, 240: 244, 245: 248, 252: 254, 256: 285, 288: 290, 295: 297, 302: 304,
    306: 308, 310: 312, 314: 316, 320: 325, 327: 333, 390: 395,
}


def make_shiny(frame, style="black"):
    """Repaint normal Goku. "black" follows the reference picture, "red" is a red outfit."""
    out = frame.copy()
    top, left = 628, 900                                     # below his hair
    region = (slice(top, 1009), slice(left, 1128))
    planes = cv2.cvtColor(out[region], cv2.COLOR_BGR2HSV)
    h, s, v = (planes[:, :, i].astype(int) for i in range(3))
    outfit = (h >= 104) & (h <= 124) & (s > 140) & (v > 115)
    if style == "red":
        planes[outfit] = np.stack([np.full(outfit.sum(), 178), s[outfit], v[outfit]], 1)
    else:
        planes[:, :, 2][outfit] = (v[outfit] * 0.38).astype(int)   # same depth as his hair
        shoulders = outfit.copy()
        shoulders[645 - top:] = False
        planes[shoulders] = (178, 225, 215)
        belt = np.zeros_like(outfit)
        waist = (slice(660 - top, 700 - top), slice(1048 - left, 1104 - left))
        belt[waist] = ((s < 120) & (v > 170))[waist]
        planes[belt] = (178, 225, 190)
    out[region] = cv2.cvtColor(planes, cv2.COLOR_HSV2BGR)
    return out


class Recording:
    """The clip's frames, decoded when needed: all at once they would fill 2.4 GB."""

    def __init__(self, path):
        self.video = cv2.VideoCapture(str(path))
        self.count = int(self.video.get(cv2.CAP_PROP_FRAME_COUNT))
        if self.count < 412:
            raise FileNotFoundError(f"{path} is missing or damaged")
        self.next = 0
        self.recent = {}

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if not 0 <= index < self.count:
            raise IndexError(index)
        if index not in self.recent:
            if index != self.next:
                self.video.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, image = self.video.read()
            if not ok:
                raise OSError(f"cannot decode frame {index}")
            self.next = index + 1
            if len(self.recent) >= 32:                       # longer than any idle loop
                self.recent.pop(next(iter(self.recent)))
            self.recent[index] = image[:REF_H]
        return self.recent[index]


class Clock:
    """Simulated time, so a 40 second encounter is tested in a few seconds."""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeGame(Game):
    def __init__(self, clock, shiny_on=(), style="black", any_click_advances=True, effect=None):
        super().__init__()
        self.frames = Recording(ASSETS / "recording.mp4")
        self.clock, self.shiny_on, self.style = clock, set(shiny_on), style
        self.any_click_advances, self.effect = any_click_advances, effect
        self.encounter = 1
        self.start, self.started_at = SPAWN, clock.time()
        self.violations, self.clicks, self.moves = [], [], []
        self.version = "2026-01-01T00:00:00"

    # --- playback
    def _position(self):
        """(frame to show, frame we are waiting at or None)"""
        frame = self.start + int((self.clock.time() - self.started_at) * FPS)
        for wait in sorted(WAITS):
            if wait >= self.start and frame >= wait:
                last = WAITS[wait][0]
                return wait + (frame - wait) % (last - wait + 1), wait
        if frame >= 411:                                     # back at the spawn point
            self.encounter += 1
            self._go(SPAWN)
            return SPAWN, SPAWN
        return frame, None

    def _go(self, frame):
        self.start, self.started_at = frame, self.clock.time()

    def _release(self, wait):
        self._go(JUMPS.get(wait, WAITS[wait][0] + 1))

    @property
    def shiny(self):
        return self.encounter in self.shiny_on

    def attach(self):
        pass

    def published(self):
        return self.version

    def frame(self):
        index, _ = self._position()
        image = self.frames[index]
        if self.shiny and index in GOKU_FRAMES:
            image = make_shiny(image, self.style)
        return self.effect(image) if self.effect else image.copy()

    def raw(self):
        return self.frame()

    # --- input
    def _key(self, key, down):
        if down:
            self._pressed = self.clock.time()
            return
        _, wait = self._position()
        if wait in (SPAWN, HALFWAY) and WAITS[wait][1] == key:
            if self.clock.time() - self._pressed >= 0.8:
                self._release(wait)

    def _move(self, point):
        self.moves.append(point)

    def _click(self, point, button="left", times=1):
        for _ in range(times):
            self._click_once(point, button)

    def _click_once(self, point, button):
        index, wait = self._position()
        self.clicks.append((index, point, button))
        # Like the real game, as far as known: a left click anywhere acts, a right click does not.
        if button == "left" and self.shiny and (index in UNTOUCHABLE or wait in (357, 379)):
            self.violations.append(f"{button} click at {point} during a shiny encounter")
        if button != "left":
            return
        if wait is None:
            line = read_dialogue(self.frames[index])
            if line.text and not line.ready and self.any_click_advances:
                page = min(w for w in WAITS if w > index)     # a click completes a half-typed page
                self._go(page)
            return
        kind = WAITS[wait][1]
        if kind == "click" and self.any_click_advances:
            self._release(wait)
        elif kind == "old man" and abs(point[0] - 1136) < 60 and abs(point[1] - 434) < 60:
            self._release(wait)
        elif kind in ("yes", "no"):
            buttons = find_buttons(self.frames[index])
            for name in ("yes", "no"):
                left, top, right, bottom = getattr(buttons, name)
                if left <= point[0] <= right and top <= point[1] <= bottom:
                    if name == kind:
                        self._release(wait)
                    else:
                        self.violations.append(f"pressed {name.upper()} at the '{kind}' question")

