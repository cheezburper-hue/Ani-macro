"""Keeps Roblox from disconnecting while an encounter is held.

In the recording a click anywhere moves the dialogue on, so "an empty corner" is not
automatically safe. The chosen point is therefore proven first, during a NORMAL encounter
where moving on does no harm: click it while a line is waiting and see if the line stays.
The left button is tried first, then the right. If both move the dialogue, clicking is
disabled and the pointer is only moved.
"""
import logging
import time

from vision import BUBBLE_BOX, PANEL_BOX, REF_H, REF_W, contains, find_buttons, read_dialogue
from detection import GOKU_BOX

log = logging.getLogger("hunter")

# Interactive areas seen in the screenshots, whether or not they are open right now.
FORBIDDEN = {
    "the Roblox menu": (0, 0, 175, 65),
    "the side menu": (0, 325, 78, 775),
    "the dialogue bubble": BUBBLE_BOX,
    "the YES / NO buttons": PANEL_BOX,
    "Goku": GOKU_BOX,
    "the quest panel": (1490, 880, 1920, 1009),
    "the party icons": (900, 890, 1070, 1009),
}


class AfkManager:
    def __init__(self, game, cfg, nap=time.sleep, clock=time.monotonic):
        self.game, self.cfg, self.nap, self.clock = game, cfg, nap, clock
        self.next_at = None
        self.clicks_off = False

    @property
    def point(self):
        return round(self.cfg.afk_x * REF_W), round(self.cfg.afk_y * REF_H)

    def unsafe_reason(self, frame=None):
        x, y = self.point
        for name, (left, top, right, bottom) in FORBIDDEN.items():
            if left - 10 <= x <= right + 10 and top - 10 <= y <= bottom + 10:
                return f"the point is on {name}"
        buttons = find_buttons(frame) if frame is not None else None
        for left, top, right, bottom in (buttons.yes, buttons.no) if buttons else ():
            if left - 40 <= x <= right + 40 and top - 40 <= y <= bottom + 40:
                return "the point is on YES / NO"
        return None

    @property
    def needs_proof(self):
        return self.cfg.afk_enabled and not self.cfg.afk_button and not self.unsafe_reason()

    def _still_waiting(self, before):
        after = read_dialogue(self.game.frame())
        return after.ready and contains(before, after.text) > 0.85

    def prove(self, frame, text):
        """NORMAL encounters only: learn which button leaves a waiting line alone."""
        for button in ("left", "right"):
            if button == "left" and self.clicks_off:
                continue                       # already failed on an earlier line
            if self.unsafe_reason(frame):
                return
            self.game.afk_click(self.point, button)
            self.nap(1.5)
            if self._still_waiting(text):
                self.cfg.afk_button = button
                log.info("AFK: %s click at the safe point proven harmless", button)
                return
            if button == "left":
                self.clicks_off = True
                log.info("AFK: a left click there moves the dialogue on, trying right click next")
                return                         # needs a fresh waiting line
        self.cfg.afk_button = "none"
        log.warning("AFK: every click moves the dialogue on; only the pointer will be moved")

    def status(self):
        if not self.cfg.afk_enabled:
            return "off"
        reason = self.unsafe_reason()
        if reason:
            return f"pointer movement only: {reason}"
        if self.cfg.afk_button in ("left", "right"):
            return f"{self.cfg.afk_button} click, proven safe"
        return "pointer movement only: no click is proven safe"

    def start(self):
        """Begin the keep-alive phase."""
        self.clicks_off = False
        self.next_at = self.clock() + self.cfg.afk_interval

    def tick(self, frame):
        """Called over and over while the encounter is held. Returns a status when it acted."""
        if not self.cfg.afk_enabled or self.clock() < self.next_at:
            return None
        self.next_at = self.clock() + self.cfg.afk_interval
        before = read_dialogue(frame)
        clicking = (self.cfg.afk_button in ("left", "right") and not self.clicks_off
                    and not self.unsafe_reason(frame))
        if not clicking:
            self.game.afk_move(self.point)
            return "pointer moved"
        self.game.afk_click(self.point, self.cfg.afk_button)
        self.nap(1.0)
        if before.ready and not self._still_waiting(before.text):
            self.clicks_off = True
            log.error("AFK: the screen changed after the click, so clicking is now disabled")
            return "clicking disabled: the dialogue changed"
        return f"{self.cfg.afk_button} click sent"
