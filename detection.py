"""Is Goku standing there, and is his outfit normal or shiny?

What the reference footage shows:
  * Goku always stops on the same spot, back to the camera, while the line
    "Ah! Oh good. Saiyan Kid, welcome home, my boy." waits.
  * Normal outfit: vivid blue (hue 114, saturation 249, value 244).
  * Shiny outfit: the reference picture is BLACK with red shoulders and a red belt. In
    this room black is drawn as dark navy - his hair proves it - so "look for red" alone
    would miss a shiny. Normal Goku also has red on him: pole, wristbands, tail.

So the safe question is "is the outfit vivid blue?". Only a clear yes lets the hunt go on.
"""
from collections import deque
from dataclasses import dataclass

import numpy as np

from vision import crop, hsv

NORMAL, SHINY, UNCERTAIN, ABSENT = "NORMAL", "SHINY", "UNCERTAIN", "NO GOKU"

# Reference coordinates (left, top, right, bottom)
OUTFIT_BOX = (1045, 632, 1110, 722)   # back and legs
HAIR_BOX = (1046, 602, 1094, 632)     # solid middle of his hair; same on both variants
ARM_BOX = (1022, 640, 1046, 690)      # bare left arm, drawn white
HEAD_AREA = (1000, 590, 1120, 660)    # used to see whether he still moves
GOKU_BOX = (990, 560, 1130, 740)      # for the preview


@dataclass
class Reading:
    label: str = ABSENT
    confidence: float = 0.0
    presence: float = 0.0    # 0..1, is Goku on his spot
    blue: float = 0.0        # share of the outfit that is vivid blue
    dark: float = 0.0        # share that is black / dark navy
    red: float = 0.0
    centre: tuple = (0.0, 0.0)


def _colours(h, s, v):
    blue = (h >= 107) & (h <= 117) & (s > 200) & (v > 200)
    dark = (v < 140) & ~((h > 125) & (h < 165))     # leaves out the purple rug
    red = ((h < 8) | (h > 172)) & (s > 170) & (v > 120)
    return blue, dark, red


def _verdict(presence, blue, dark, red, threshold):
    """Turn colour shares into (label, confidence)."""
    normal = presence * min(1.0, blue / 0.25)
    shiny = (presence * max(0.0, 1 - blue / 0.12) * min(1.0, (dark + red) / 0.45)
             * (0.7 + 0.3 * min(1.0, red / 0.04)))
    label, confidence = (NORMAL, normal) if normal >= shiny else (SHINY, shiny)
    return (label if confidence >= threshold else UNCERTAIN), float(confidence)


def read_goku(frame, threshold=0.85):
    """Classify one reference frame."""
    h, s, v = hsv(frame, HAIR_BOX)
    hair = ((h >= 106) & (h <= 125) & (s > 170) & (v < 165)).mean()
    _, s, v = hsv(frame, ARM_BOX)
    arm = ((s < 70) & (v > 200)).mean()
    blue, dark, red = (float(m.mean()) for m in _colours(*hsv(frame, OUTFIT_BOX)))
    # 0.35 is what scenery alone can reach, 0.65 is below the weakest real sample
    hair_seen = np.clip((hair - 0.35) / 0.30, 0, 1)
    # A big player character can stand in front of his hair. His vivid blue outfit then
    # proves him: without him that spot never passed 0.12 blue, with him it is 0.29 to 0.42.
    # A covered shiny has no blue, so it still waits and is held.
    outfit_seen = np.clip((blue - 0.15) / 0.10, 0, 1)
    presence = float(max(hair_seen, outfit_seen) * np.clip(arm / 0.15, 0, 1))
    reading = Reading(presence=presence, blue=blue, dark=dark, red=red)
    if presence < 0.5:
        return reading
    reading.label, reading.confidence = _verdict(presence, blue, dark, red, threshold)
    h, s, v = hsv(frame, HEAD_AREA)
    ys, xs = np.nonzero((h >= 106) & (h <= 125) & (s > 170) & (v < 165))
    reading.centre = (float(xs.mean()), float(ys.mean()))
    return reading


def read_portrait(image, threshold=0.85):
    """Classify a close-up picture of Goku (Test tab), where no fixed spot exists."""
    height, width = image.shape[:2]
    middle = crop(image, (width // 5, height // 5, width * 4 // 5, height * 19 // 20))
    blue, dark, red = (float(m.mean()) for m in _colours(*hsv(middle)))
    # A close-up has background around him, so judge the colours relative to each other.
    total = blue + dark + red
    if total < 0.1:
        return Reading()
    label, confidence = _verdict(1.0, blue / total, dark / total, red / total, threshold)
    return Reading(label, confidence, 1.0, blue, dark, red)


class Verdict:
    """Combines consecutive frames: every one of the last `frames` must agree."""

    def __init__(self, frames, threshold):
        self.readings = deque(maxlen=frames)
        self.threshold = threshold

    def add(self, reading):
        self.readings.append(reading)

    @property
    def confidence(self):
        return min((r.confidence for r in self.readings), default=0.0)

    @property
    def label(self):
        labels = {r.label for r in self.readings}
        full = len(self.readings) == self.readings.maxlen
        if full and len(labels) == 1 and labels <= {NORMAL, SHINY}:
            return labels.pop()
        return UNCERTAIN
