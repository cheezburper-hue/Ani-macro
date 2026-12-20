"""The hunt as a state machine.

Safety rules, in order:
  1. Nothing is clicked while Goku is on screen and not yet classified.
  2. Only a NORMAL verdict in THIS encounter (`normal_proven`) allows moving on, and NO or
     YES is pressed only when its exact question is on screen.
  3. Anything else - shiny or merely doubtful - locks all hunting input for good, takes the
     screenshot, notifies and keeps the session alive.
"""
import logging
import time
from datetime import datetime
from enum import Enum, auto

import cv2

from afk_manager import AfkManager
from automation import InputBlocked, InputLocked
from config import ROOT
from detection import ABSENT, NORMAL, SHINY, Reading, Verdict, read_goku
from vision import (ADVANCE_POINT, ARRIVAL, GOOD_LUCK, REPEAT, SATISFIED, Buttons, Landmarks,
                    WindowLost, contains, find_buttons, plain, read_dialogue, similarity)

log = logging.getLogger("hunter")


class State(Enum):
    INITIAL_SETUP = auto()
    WAITING_FOR_NEXT_ENCOUNTER = auto()
    WAITING_FOR_GAME_UPDATE = auto()     # the game moves players to a new server after an update
    WALKING_TO_OLD_MAN = auto()          # seen in the recording, not in the written brief
    TALKING_TO_OLD_MAN = auto()          # same
    WAITING_FOR_GOKU = auto()
    GOKU_APPROACHING = auto()
    GOKU_STATIONARY = auto()
    ANALYZING_GOKU = auto()
    NORMAL_GOKU_CONFIRMED = auto()
    WAITING_FOR_SATISFACTION = auto()
    CLICKING_NO = auto()
    WAITING_FOR_REPEAT = auto()
    CLICKING_YES = auto()
    OLD_MAN_DIALOGUE = auto()
    FINAL_GOOD_LUCK_DIALOGUE = auto()
    RETURNING_TO_SPAWN = auto()
    SHINY_GOKU_CONFIRMED = auto()
    SHINY_SCREENSHOT_CAPTURE = auto()
    DISCORD_NOTIFICATION = auto()
    SHINY_FOUND_MODE = auto()
    AFK_KEEP_ALIVE = auto()
    ERROR_RECOVERY = auto()
    STOPPED = auto()


S = State

# Seconds without progress before a state gives up. Held states never time out.
TIMEOUTS = {
    S.INITIAL_SETUP: 15, S.WAITING_FOR_NEXT_ENCOUNTER: 10, S.WAITING_FOR_GAME_UPDATE: 8,
    S.WALKING_TO_OLD_MAN: 10,
    S.TALKING_TO_OLD_MAN: 25, S.WAITING_FOR_GOKU: 20, S.GOKU_APPROACHING: 12,
    S.GOKU_STATIONARY: 8, S.ANALYZING_GOKU: 8, S.NORMAL_GOKU_CONFIRMED: 25,
    S.WAITING_FOR_SATISFACTION: 25, S.CLICKING_NO: 12, S.WAITING_FOR_REPEAT: 12,
    S.CLICKING_YES: 12, S.OLD_MAN_DIALOGUE: 15, S.FINAL_GOOD_LUCK_DIALOGUE: 15,
    S.RETURNING_TO_SPAWN: 20, S.ERROR_RECOVERY: 20,
}
GOKU_STATES = {S.GOKU_APPROACHING, S.GOKU_STATIONARY, S.ANALYZING_GOKU}
TALK_STATES = {S.WAITING_FOR_GOKU, S.WAITING_FOR_SATISFACTION}     # looked at more often
HELD_STATES = {S.SHINY_GOKU_CONFIRMED, S.SHINY_SCREENSHOT_CAPTURE, S.DISCORD_NOTIFICATION,
               S.SHINY_FOUND_MODE, S.AFK_KEEP_ALIVE}
# Entering one of these means a Goku the macro has not judged may follow, so any earlier
# NORMAL verdict is dropped there.
FRESH_STATES = {S.WAITING_FOR_NEXT_ENCOUNTER, S.TALKING_TO_OLD_MAN, S.WAITING_FOR_GOKU,
                S.GOKU_APPROACHING}
MATCH = 0.85
MAX_RECOVERIES = 3
UPDATE_WAIT = 300       # seconds at spawn after an update; the one seen moved players after 88


class Interrupted(Exception):
    """Pause or stop was requested in the middle of an action."""


class Hunter:
    TICK = 0.1

    def __init__(self, game, cfg, notifier, emit=lambda kind, data: None,
                 clock=time.monotonic, sleep=time.sleep, shots=ROOT / "screenshots"):
        self.game, self.cfg, self.notifier, self.emit = game, cfg, notifier, emit
        self.clock, self._sleep, self.shots = clock, sleep, shots
        self.landmarks = Landmarks(ROOT / "assets")
        self.afk = AfkManager(game, cfg, self.nap, clock)
        self.session = datetime.now().strftime("%Y%m%d%H%M%S")
        self.state = S.INITIAL_SETUP
        self.entered = self.progressed = clock()
        self.stopping = self.paused = False
        self.encounters = self.normals = self.shinies = 0
        self.runtime = 0.0
        self.reading = Reading()
        self.normal_proven = False
        self.hold_reason = ""
        self.recoveries = 0
        self.trouble = ""
        self.version = None
        self._new_encounter()

    # --- control, called from the GUI thread
    def stop(self):
        self.stopping = True

    def pause(self):
        if not self.game.locked:
            self.paused = True

    def resume(self):
        self.paused = False

    @property
    def held(self):
        return self.game.locked

    # --- main loop
    def run(self):
        log.info("Hunt started")
        last = self.clock()
        try:
            while not self.stopping:
                try:
                    if self.paused and not self.held:
                        self._wait_while_paused()
                        last = self.clock()
                        continue
                    self.step()
                    self.nap(1.0 if self.state in (S.AFK_KEEP_ALIVE, S.WAITING_FOR_GAME_UPDATE) else
                             0.02 if self.state in TALK_STATES else self.TICK)
                except Interrupted:
                    pass
                except InputLocked:
                    log.error("A hunting input was refused: the encounter is locked")
                except (WindowLost, InputBlocked) as error:
                    self._on_trouble(str(error))
                except Exception:
                    log.exception("Unexpected error")
                    self._on_trouble("unexpected error, see logs/hunter.log")
                now = self.clock()
                if not self.held:
                    self.runtime += now - last
                last = now
        finally:
            self._enter(S.STOPPED)
            log.info("Hunt stopped after %d encounters", self.encounters)

    def step(self):
        """Look once, act at most once."""
        frame = self.game.frame()
        self.reading = read_goku(frame, self.cfg.confidence)
        self.emit("frame", (frame, self.reading, self.state))
        following = getattr(self, "do_" + self.state.name.lower())(frame)
        if following:
            self._enter(following)
        elif self.state not in HELD_STATES and self.clock() - self.progressed > TIMEOUTS[self.state]:
            self._on_timeout()

    def nap(self, seconds):
        """Sleep in slices so stop, pause and the emergency key act at once."""
        end = self.clock() + seconds
        while (left := end - self.clock()) > 1e-6:
            if self.stopping or (self.paused and not self.held):
                raise Interrupted
            self._sleep(min(left, 0.02))

    def _enter(self, state):
        if state != self.state:
            log.info("%s -> %s", self.state.name, state.name)
            if state in FRESH_STATES:
                self._new_encounter()
        self.state = state
        self.entered = self.progressed = self.clock()
        self._emit_stats()

    def _emit_stats(self):
        self.emit("stats", {"state": self.state, "encounters": self.encounters,
                            "normals": self.normals, "shinies": self.shinies,
                            "reason": self.hold_reason or self.trouble})

    def _new_encounter(self):
        self.normal_proven = False
        self.verdict = Verdict(self.cfg.frames, self.cfg.confidence)
        self.still_frames = 0
        self.last_centre = None
        self.buttons = None
        self.steady = self.presses = 0
        self.last_press = self.last_advance = self.text_since = -99.0
        self.last_text = ""
        self.talks = 0

    def _wait_while_paused(self):
        self._emit_stats()
        while self.paused and not self.stopping:      # nothing is captured or clicked here
            self._sleep(0.05)
        if not self.stopping:
            # You may have played by hand meanwhile: forget what was proven and look again.
            log.info("Resumed")
            self.trouble = ""
            self.recoveries = 0
            self._new_encounter()
            self._enter(S.INITIAL_SETUP)

    # --- trouble
    def _on_timeout(self):
        if self.state in GOKU_STATES:
            self._hold(f"Goku is here but could not be classified ({self.reading.label}, "
                       f"{self.reading.confidence:.0%})")
        elif self.state == S.ERROR_RECOVERY:
            self._ask_for_help(self.trouble or "the screen is not one the macro knows")
        elif self.state == S.WAITING_FOR_GAME_UPDATE:
            self._ask_for_help("the game updated and took you off the spawn point. No Goku was open. "
                               "Go back to the spawn point and press RESUME")
        else:
            self._on_trouble(f"nothing happened in {self.state.name}")

    def _on_trouble(self, message):
        if self.held:
            log.warning("While holding the encounter: %s", message)
            self._sleep(1.0)
            return
        log.warning("Trouble: %s", message)
        self.trouble = message
        self.recoveries += 1
        if self.recoveries > MAX_RECOVERIES:
            self._ask_for_help(message)
        elif self.state != S.ERROR_RECOVERY:
            self._enter(S.ERROR_RECOVERY)
        else:
            self._sleep(0.5)
            if self.clock() - self.entered > TIMEOUTS[S.ERROR_RECOVERY]:
                self._ask_for_help(message)

    def _ask_for_help(self, message):
        """Pause and tell the user. Used when no unclassified Goku is at stake."""
        if self._updated():
            message = f"the game updated during an encounter, so this Goku may be kept ({message})"
        log.error("Paused: %s", message)
        self.trouble = message
        self.paused = True
        self._emit_stats()
        try:
            image = _encode(self.game.raw())
        except WindowLost:
            image = None
        self.notifier.notify(f"{self.session}-help-{self.encounters}-{message}",
                             f"⚠️ Shiny hunt paused: {message}", self._stats(), image)

    def _hold(self, reason):
        """Lock the encounter without being sure it is shiny. Same protection as a shiny."""
        self.game.locked = True
        self.hold_reason = reason
        self.encounters += 1
        log.error("Encounter locked for you to check: %s", reason)
        self._enter(S.SHINY_SCREENSHOT_CAPTURE)

    # --- helpers for handlers
    def _stats(self, judged=None):
        """The dashboard's statistics for Discord. `judged` is the Reading or Verdict to report."""
        stats = {"Encounters": self.encounters, "Normal": self.normals, "Shiny": self.shinies,
                 "W/L": f"{self.shinies}W / {self.normals}L",
                 "Session time": format_time(self.runtime)}
        if judged:
            seen = self.reading
            stats |= {"Last Goku": judged.label, "Confidence": f"{judged.confidence:.0%}",
                      "Outfit colour": f"blue {seen.blue:.0%}, dark {seen.dark:.0%}, red {seen.red:.0%}"}
        return stats

    def _save(self, path, data):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            log.info("Screenshot saved: %s", path.name)
        except OSError as error:                      # a full disk must not stop the Discord message
            log.error("Screenshot not saved: %s", error)

    def _advance(self, line):
        """Spam-click the bubble: completes a line being typed and moves a finished one on.

        A few clicks too many do no harm: in the recording the bubble stays closed for 0.7 s
        before Goku's line and for 1 s before the first question.
        """
        now = self.clock()
        if similarity(line.text, self.last_text) < 0.9:
            self.last_text, self.progressed, self.text_since = line.text, now, now
        hangs = now - self.text_since > 2
        if hangs and now - self.last_advance < 1:
            return            # do not pile up clicks that all act at once when the game wakes up
        self.last_advance = now
        self.game.click(ADVANCE_POINT, times=1 if hangs else 5)

    def _press(self, frame, choice):
        """Press YES or NO once the pair has stopped animating. At most three tries."""
        found = find_buttons(frame)
        same = found and self.buttons and found.close_to(self.buttons)
        self.steady = self.steady + 1 if same else 0
        self.buttons = found
        if self.steady < 4 or self.clock() - self.last_press < 1.5 or self.presses >= 3:
            return
        self.presses += 1
        self.last_press = self.clock()
        log.info("Pressing %s", choice.upper())
        self.game.click(Buttons.centre(getattr(found, choice)))
        self.nap(0.15)
        self.game.move(ADVANCE_POINT)    # stop hovering: hover dims the buttons

    def _safe_line(self, text):
        return any(contains(text, line) >= MATCH for line in self.cfg.safe_lines)

    def _updated(self):
        """Was the game published again since the last look?"""
        before, now = self.version, self.game.published()
        self.version = max(before or "", now or "") or None
        return bool(before and now and now > before)

    def _safe_start(self, text):
        """Is this half-typed text certainly from a safe line? The last letters may be half drawn."""
        typed = plain(text)[:-2]
        return len(typed) >= 8 and any(typed in plain(line) for line in self.cfg.safe_lines)

    def _locate(self, frame):
        """Which state fits the screen? None when nothing is recognised."""
        line = read_dialogue(frame)
        if line.ready:
            if contains(line.text, GOOD_LUCK) >= MATCH:
                return S.FINAL_GOOD_LUCK_DIALOGUE
            if contains(line.text, ARRIVAL) >= MATCH:
                return S.GOKU_APPROACHING
            if self._safe_line(line.text):
                return S.WAITING_FOR_GOKU
            if self.normal_proven:
                return S.WAITING_FOR_REPEAT if contains(line.text, REPEAT) >= MATCH \
                    else S.WAITING_FOR_SATISFACTION
            self._hold("a later part of the dialogue is open, but the macro did not see this Goku")
        elif not line.open:
            if self.landmarks.at_spawn(frame):
                return S.WAITING_FOR_NEXT_ENCOUNTER
            if self.landmarks.find_old_man(frame) and self.reading.label == ABSENT:
                return S.TALKING_TO_OLD_MAN
        return None

    # --- one handler per state; returning a state moves there
    def do_initial_setup(self, frame):
        return self._locate(frame)

    def do_error_recovery(self, frame):
        return self._locate(frame)

    def do_waiting_for_next_encounter(self, frame):
        if read_dialogue(frame).open:
            return S.WAITING_FOR_GOKU
        if self.landmarks.at_spawn(frame) and self.clock() - self.entered > 0.7:
            if self._updated():
                log.warning("The game was just updated: waiting at spawn, because a server change "
                            "in the middle of an encounter keeps that Goku")
                return S.WAITING_FOR_GAME_UPDATE
            return S.WALKING_TO_OLD_MAN

    def do_waiting_for_game_update(self, frame):
        if self.landmarks.at_spawn(frame):
            self.progressed = self.clock()
            if self.clock() - self.entered > UPDATE_WAIT:
                return S.WAITING_FOR_NEXT_ENCOUNTER      # this server stays

    def do_walking_to_old_man(self, frame):
        self.game.hold("w", self.cfg.walk_forward, self.nap)
        self.nap(0.3)
        self.game.hold("d", self.cfg.walk_right, self.nap)
        self.nap(0.4)
        return S.TALKING_TO_OLD_MAN

    def do_talking_to_old_man(self, frame):
        if read_dialogue(frame).open:
            return S.WAITING_FOR_GOKU
        if self.clock() - self.last_press < 2.5:
            return None
        head = self.landmarks.find_old_man(frame)
        if not head:
            return None
        if self.talks and self.talks % 2 == 0:
            self.game.hold("d", 0.15, self.nap)      # two clicks missed: step closer
            self.nap(0.3)
            head = self.landmarks.find_old_man(self.game.frame()) or head
        self.talks += 1
        self.last_press = self.clock()
        self.game.click(head)

    def do_waiting_for_goku(self, frame):
        if self.reading.presence >= 0.5:
            return S.GOKU_APPROACHING
        line = read_dialogue(frame)
        if not line.ready:
            if self._safe_start(line.text):
                self._advance(line)
            return None
        if self._safe_line(line.text):
            self._advance(line)
        elif contains(line.text, ARRIVAL) >= MATCH:
            return S.GOKU_APPROACHING
        elif self.clock() - self.progressed > 5:
            self._hold(f'unknown line, not clicking past it: "{line.text}"')

    def do_goku_approaching(self, frame):
        if self.reading.presence >= 0.5:
            return S.GOKU_STATIONARY

    def do_goku_stationary(self, frame):
        x, y = self.reading.centre
        if self.reading.presence < 0.5:
            self.still_frames, self.last_centre = 0, None
            return None
        if self.last_centre:
            moved = abs(x - self.last_centre[0]) + abs(y - self.last_centre[1])
            self.still_frames = self.still_frames + 1 if moved < 12 else 0
        self.last_centre = (x, y)
        if self.still_frames >= 3:
            return S.ANALYZING_GOKU

    def do_analyzing_goku(self, frame):
        self.verdict.add(self.reading)
        label = self.verdict.label
        if label == SHINY:
            self.game.locked = True          # first thing that happens, before any logging
            return S.SHINY_GOKU_CONFIRMED
        if label == NORMAL:
            self.normal_proven = True
            self.encounters += 1
            self.normals += 1
            self.recoveries = 0
            self.trouble = ""
            log.info("Encounter %d: NORMAL, confidence %.0f%%", self.encounters,
                     self.verdict.confidence * 100)
            jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
            self.notifier.notify(f"{self.session}-normal-{self.encounters}",
                                 "🔵 Not shiny: normal Goku", self._stats(self.verdict), jpg,
                                 routine=True)
            return S.NORMAL_GOKU_CONFIRMED

    def do_normal_goku_confirmed(self, frame):
        if not self.afk.needs_proof:
            return S.WAITING_FOR_SATISFACTION
        line = read_dialogue(frame)
        if line.ready and contains(line.text, SATISFIED) >= MATCH:
            return S.WAITING_FOR_SATISFACTION
        if line.ready:
            self.afk.prove(frame, line.text)
            if self.cfg.afk_button:
                self.emit("config", None)

    def do_waiting_for_satisfaction(self, frame):
        if not self.normal_proven:
            return self._hold("this Goku was never classified")
        line = read_dialogue(frame)
        if not line.ready and len(plain(line.text)) < 8:
            return None                      # too little typed to know that it is no question
        if contains(line.text, SATISFIED) >= MATCH:
            if not line.ready:
                return None
            self.buttons, self.steady, self.presses = None, 0, 0
            return S.CLICKING_NO
        if contains(line.text, REPEAT) >= MATCH:
            return S.WAITING_FOR_REPEAT
        if not find_buttons(frame):          # never click past an unknown question
            self._advance(line)

    def do_clicking_no(self, frame):
        line = read_dialogue(frame)
        if line.ready and contains(line.text, SATISFIED) >= MATCH:
            if self.normal_proven:
                self._press(frame, "no")
            return None
        if self.presses:
            return S.WAITING_FOR_REPEAT

    def do_waiting_for_repeat(self, frame):
        line = read_dialogue(frame)
        if line.ready and contains(line.text, REPEAT) >= MATCH:
            self.buttons, self.steady, self.presses = None, 0, 0
            return S.CLICKING_YES

    def do_clicking_yes(self, frame):
        line = read_dialogue(frame)
        if line.ready and contains(line.text, REPEAT) >= MATCH:
            if self.normal_proven:
                self._press(frame, "yes")
            return None
        if self.presses:
            self.normal_proven = False       # that Goku is gone; the next one is unknown
            return S.OLD_MAN_DIALOGUE

    def do_old_man_dialogue(self, frame):
        line = read_dialogue(frame)
        if line.ready:
            if contains(line.text, GOOD_LUCK) >= MATCH:
                return S.FINAL_GOOD_LUCK_DIALOGUE
            if self._safe_line(line.text) or contains(line.text, ARRIVAL) >= MATCH:
                return self._locate(frame)
            if not find_buttons(frame) and self.reading.presence < 0.5:
                self._advance(line)
        elif not line.open and self.landmarks.at_spawn(frame):
            return S.RETURNING_TO_SPAWN

    def do_final_good_luck_dialogue(self, frame):
        line = read_dialogue(frame)
        if line.ready and contains(line.text, GOOD_LUCK) >= MATCH:
            self._advance(line)
        elif not line.open:
            return S.RETURNING_TO_SPAWN

    def do_returning_to_spawn(self, frame):
        if self.landmarks.at_spawn(frame):
            return S.WAITING_FOR_NEXT_ENCOUNTER

    # --- shiny: from here on hunting input is locked
    def do_shiny_goku_confirmed(self, frame):
        self.encounters += 1
        self.shinies += 1
        log.info("SHINY GOKU in encounter %d, confidence %.0f%%", self.encounters,
                 self.verdict.confidence * 100)
        return S.SHINY_SCREENSHOT_CAPTURE

    def do_shiny_screenshot_capture(self, frame):
        raw = self.game.raw()
        kind = "check" if self.hold_reason else "shiny"
        self.found_at = datetime.now()
        png = cv2.imencode(".png", raw)[1].tobytes()
        for name in (f"{self.found_at:%Y-%m-%d_%H-%M-%S}", "latest"):
            self._save(self.shots / f"{kind}_{name}.png", png)
        self.picture = raw
        return S.DISCORD_NOTIFICATION

    def do_discord_notification(self, frame):
        judged = self.reading if self.hold_reason else self.verdict
        details = self._stats(judged) | {"Detected at": f"{self.found_at:%Y-%m-%d %H:%M:%S}"}
        text = "⭐ SHINY GOKU FOUND! ⭐"
        if self.hold_reason:
            text = "❓ POSSIBLE SHINY! Check this Goku yourself. Nothing will be clicked."
            details["Why"] = self.hold_reason
        self.notifier.notify(f"{self.session}-goku-{self.encounters}", text, details,
                             _encode(self.picture), ping=self.cfg.discord_id)
        self.emit("found", {"picture": self.picture, "confidence": judged.confidence,
                            "encounter": self.encounters, "reason": self.hold_reason,
                            "runtime": self.runtime})
        return S.SHINY_FOUND_MODE

    def do_shiny_found_mode(self, frame):
        self.afk.start()
        self.emit("afk", self.afk.status())
        return S.AFK_KEEP_ALIVE

    def do_afk_keep_alive(self, frame):
        done = self.afk.tick(frame)
        if done:
            log.info("AFK: %s", done)
            self.emit("afk", f"{done} at {datetime.now():%H:%M:%S}")


def _encode(image):
    """PNG, or JPEG when the PNG would exceed Discord's upload limit."""
    png = cv2.imencode(".png", image)[1].tobytes()
    return png if len(png) < 8_000_000 else cv2.imencode(".jpg", image)[1].tobytes()


def format_time(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}"
