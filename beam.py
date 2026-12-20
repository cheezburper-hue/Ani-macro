"""Shiny Beam: hold W in Devil's Sewer until the shark cutscene starts an encounter with Shark
Devil. A normal one (orange body) is reset with RESET, then YES; a shiny one (red-pink body) is
locked, saved, sent to Discord with a ping, and kept from disconnecting until you stop it.

Separate from the shiny Goku hunt. Everything was measured on the user's recording
(Screen Recording 2026-12-19 211318) and shiny picture (assets/references/beam_shiny.png).

Safety, in this order: nothing is reset unless the body is clearly orange in 8 battle-menu frames
in a row and again on the frame RESET and YES are clicked. Red-pink locks it as shiny; anything
else at the menu for 20 s locks it as "possible shiny". Once locked, no click or key is sent:
only the pointer moves now and then to keep Roblox from disconnecting.
"""
import logging
import time
from datetime import datetime

import cv2
import numpy as np

import config
from automation import InputBlocked
from snowflake import find_fight
from state_machine import _encode, format_time

log = logging.getLogger("hunter")

BOX = (1000, 470, 1210, 670)        # where Shark Devil stands in the battle (user's recording)
NORMAL_FRAMES = 8                   # orange in this many menu frames in a row: normal
SHINY_FRAMES = 3                    # red-pink in this many: shiny
UNSURE_LIMIT = 20                   # seconds at the menu without a verdict: lock it for you
AFTER_BLACK = 1.0            # seconds to wait after the reset's black screen before W
WALK_LIMIT = 120                    # seconds of holding W without an encounter: stop
BUTTONS = {"reset": ((1500, 850, 1920, 1009), config.ROOT / "assets" / "beam_reset.png"),
           "yes": ((1000, 250, 1700, 650), config.ROOT / "assets" / "beam_yes.png")}
WALL = config.ROOT / "assets" / "beam_wall.png"   # the user's picture: stuck on the sewer wall
GATE = config.ROOT / "assets" / "beam_gate.png"   # the user's picture: the start, walk forward
WALL_MATCH = 0.45            # the user's recording: 0.57 to 0.67 at that wall, 0.29 elsewhere
KEEP_ALIVE_AT = ((960, 120), (1010, 150))   # open sky above the battle, away from every button


class Stopped(Exception):
    pass


class Lost(Exception):
    """The macro does not know what is happening: it stops rather than press anything."""


def colours(frame):
    """(orange, red-pink) share where Shark Devil stands. Recording: normal 0.26 orange and
    0.01 to 0.05 red-pink; the shiny picture 0 orange; a recoloured shiny 0 and 0.29."""
    h, s, v = cv2.split(cv2.cvtColor(frame[BOX[1]:BOX[3], BOX[0]:BOX[2]], cv2.COLOR_BGR2HSV))
    orange = ((h >= 5) & (h <= 22) & (s > 120) & (v > 110)).mean()
    pink = ((h >= 155) & (s > 90) & (v > 70)).mean()
    return float(orange), float(pink)


def judge(frame):
    """"normal", "shiny" or None (not sure: never reset)."""
    orange, pink = colours(frame)
    if orange >= 0.15 and pink < 0.05:
        return "normal"
    if orange < 0.05 and pink >= 0.10:
        return "shiny"
    return None


_buttons = {}


def find_button(frame, name):
    """Centre of RESET or YES, by picture, or None. Recording: 0.9 to 1.0 when shown, at most
    0.44 otherwise."""
    (left, top, right, bottom), path = BUTTONS[name]
    if name not in _buttons:
        _buttons[name] = cv2.imread(str(path))
    best = (0.0, None)
    for scale in np.arange(0.8, 1.25, 0.05):
        button = cv2.resize(_buttons[name], None, fx=scale, fy=scale)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(frame[top:bottom, left:right], button,
                                                              cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            best = (score, (left + x + button.shape[1] // 2, top + y + button.shape[0] // 2))
    return best[1] if best[0] > 0.8 else None


_views = {}


def _shape(gray):
    small = cv2.resize(gray, (172, 73), interpolation=cv2.INTER_AREA).astype(np.float32)
    return (small - small.mean()) / (small.std() + 1e-3)


def at_wall(frame):
    """The view of the character walked into the sewer wall (the user's picture), compared
    as a whole: brightness-independent, without the edges where the menus are. The start
    view at the gate looks a lot like it (0.65), so the wall has to win clearly: at the gate
    the user's recording scores 0.86 to 0.87 gate and 0.57 to 0.67 wall."""
    if not _views:
        for name, path in (("wall", WALL), ("gate", GATE)):
            _views[name] = _shape(cv2.imread(str(path), cv2.IMREAD_GRAYSCALE))
    seen = _shape(cv2.cvtColor(frame[120:850, 100:1820], cv2.COLOR_BGR2GRAY))
    wall, gate = (float((seen * _views[name]).mean()) for name in ("wall", "gate"))
    return wall > WALL_MATCH and wall > gate + 0.1


def is_black(frame):
    """The reset's loading screen (recording: 0.1) or a scene change (0.9); the sewer is 4+."""
    return float(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).mean()) < 1.5


class BeamHunter:
    def __init__(self, game, cfg, notifier, emit=lambda kind, data: None,
                 sleep=time.sleep, clock=time.monotonic, shots=config.ROOT / "screenshots"):
        self.game, self.cfg, self.notifier, self.emit = game, cfg, notifier, emit
        self._sleep, self.clock, self.shots = sleep, clock, shots
        self.stopping = False
        self.state = "Stopped"
        self.encounters = self.normals = self.shinies = 0
        self.started = clock()
        self.session = datetime.now().strftime("%Y%m%d%H%M%S")

    # --- control
    def stop(self):
        self.stopping = True

    @property
    def held(self):
        return self.game.locked

    def wait(self, seconds):
        end = self.clock() + seconds
        while self.clock() < end:
            if self.stopping:
                raise Stopped
            self._sleep(min(0.05, end - self.clock()))

    def _set(self, state):
        if state != self.state:
            log.info("Shiny Beam: %s", state)
        self.state = state
        self.emit("beam", {"state": state, "encounters": self.encounters, "normals": self.normals,
                           "shinies": self.shinies})

    def _input(self, action, *args):
        """Another window in front of Roblox blocks input: wait for it instead of stopping."""
        for attempt in range(30):
            try:
                return action(*args)
            except InputBlocked as error:
                if attempt == 0:
                    log.warning("Shiny Beam: %s, waiting", error)
                problem = error
                self.wait(2)
        raise Lost(f"{problem} for a minute")

    def _stats(self):
        return {"Encounters": str(self.encounters), "Normal": str(self.normals),
                "Shiny": str(self.shinies), "W/L": f"{self.shinies}W / {self.normals}L",
                "Session time": format_time(self.clock() - self.started)}

    # --- the loop
    def run(self):
        self.started = self.clock()
        log.info("Shiny Beam started")
        try:
            self._hunt()
        except Stopped:
            pass
        except Lost as error:
            log.error("Shiny Beam stopped: %s", error)
            self.notifier.notify(f"{self.session}-beam-lost-{self.encounters}",
                                 f"⚠️ Shiny Beam stopped: {error}", self._stats(),
                                 _encode(self.game.raw()), ping=self.cfg.discord_id)
        finally:
            self._set("Stopped")
            log.info("Shiny Beam stopped after %d encounters", self.encounters)

    def _hunt(self):
        normal = shiny = 0
        menu_since = None
        walk_since = self.clock()
        key, was_black = "w", False
        while not self.stopping:
            frame = self.game.frame()
            if not find_fight(frame):
                normal = shiny = 0
                menu_since = None
                if is_black(frame):
                    walk_since = self.clock()             # the reset is loading
                    key, was_black = "w", True
                    self._set("Resetting")
                    self.wait(0.5)
                    continue
                if was_black:
                    # Back from the black screen: let the sewer load for a second, then walk forward.
                    was_black = False
                    self._set("Back from the reset")
                    self.wait(AFTER_BLACK)
                    walk_since = self.clock()
                    continue
                if self.clock() - walk_since > WALK_LIMIT:
                    raise Lost("no encounter after 2 minutes of holding W")
                # Only once it has walked a while: right after the reset it always walks forward.
                if self.clock() - walk_since > 3 and at_wall(frame):
                    key = "s"            # walked into the wall too fast: back off until the shark
                self._set("Holding W" if key == "w" else "At the wall: holding S")
                self._input(self.game.hold, key, 1.0, self.wait)
                continue
            walk_since = self.clock()
            menu_since = menu_since or self.clock()
            verdict = judge(frame)
            if find_button(frame, "yes"):                 # the reset question, opened by us
                if normal >= NORMAL_FRAMES and verdict == "normal":
                    self._input(self.game.click, find_button(frame, "yes"))
                    self.encounters += 1
                    self.normals += 1
                    log.info("Shiny Beam: encounter %d normal, reset", self.encounters)
                    self._set("Resetting")
                    self.wait(1.5)
                    continue
                return self._found("the reset question is open but this Shark Devil is not "
                                   "clearly normal")
            self._set("Checking Shark Devil")
            normal = normal + 1 if verdict == "normal" else 0
            shiny = shiny + 1 if verdict == "shiny" else 0
            if shiny >= SHINY_FRAMES:
                return self._found(None)
            if normal >= NORMAL_FRAMES:
                reset = find_button(frame, "reset")
                if not reset:
                    raise Lost("the battle menu has no RESET button")
                self._tell_normal(frame)
                self._input(self.game.click, reset)
                self.wait(1.0)                            # the question opens
                continue
            if self.clock() - menu_since > UNSURE_LIMIT:
                orange, pink = colours(frame)
                return self._found(f"not clearly normal or shiny for {UNSURE_LIMIT} s "
                                   f"(orange {orange:.0%}, red-pink {pink:.0%})")
            self.wait(0.3)

    def _tell_normal(self, frame):
        """Like the Goku hunt: one Discord message per normal one, no ping. Sent once per
        encounter even if RESET has to be clicked again."""
        orange, pink = colours(frame)
        jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
        stats = self._stats() | {"Encounters": str(self.encounters + 1),
                                 "Normal": str(self.normals + 1),
                                 "W/L": f"{self.shinies}W / {self.normals + 1}L",
                                 "Colour": f"orange {orange:.0%}, red {pink:.0%}"}
        self.notifier.notify(f"{self.session}-beam-normal-{self.encounters + 1}",
                             "🟠 Not shiny: normal Beam", stats, jpg, routine=True)

    def _found(self, unsure):
        """Lock the encounter (shiny, or not sure), tell Discord, keep Roblox awake."""
        self.game.locked = True                           # from now on no click, key or walk
        self.encounters += 1
        if not unsure:
            self.shinies += 1
        raw = self.game.raw()
        when = datetime.now()
        kind = "beam_check" if unsure else "beam_shiny"
        png = cv2.imencode(".png", raw)[1].tobytes()
        for name in (f"{when:%Y-%m-%d_%H-%M-%S}", "latest"):
            try:
                self.shots.mkdir(parents=True, exist_ok=True)
                (self.shots / f"{kind}_{name}.png").write_bytes(png)
            except OSError as error:                      # the Discord message matters more
                log.error("Screenshot not saved: %s", error)
        text = "❓ POSSIBLE SHINY BEAM! Check it yourself. Nothing will be clicked." if unsure \
            else "⭐ SHINY BEAM FOUND! ⭐ Nothing will be clicked."
        details = self._stats() | {"Detected at": f"{when:%Y-%m-%d %H:%M:%S}"}
        if unsure:
            details["Why"] = unsure
        log.error("Shiny Beam: %s", unsure or "SHINY")
        self.notifier.notify(f"{self.session}-beam-{self.encounters}", text, details, _encode(raw),
                             ping=self.cfg.discord_id)
        self._set("POSSIBLE SHINY: held for you" if unsure else "SHINY FOUND: held for you")
        self._keep_alive()

    def _keep_alive(self):
        """Only pointer movement: every button on a held battle screen could lose it."""
        turn = 0
        while not self.stopping:
            self.wait(self.cfg.afk_interval)
            try:
                self.game.afk_move(KEEP_ALIVE_AT[turn % 2])
                turn += 1
                log.info("Shiny Beam: keep-alive pointer move")
            except InputBlocked as error:                 # try again next time
                log.warning("Shiny Beam keep-alive: %s", error)
