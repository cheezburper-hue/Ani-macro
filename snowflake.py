"""Snowflake farming: heal at the AniCenter, fight wild Animon in the snow grass, come back, repeat.

Separate from the shiny hunt. It starts on the AniCenter spawn mat and loops:
  heal     walk to the nurse, talk until "Take care out there!"
  go out   walk back out of the door, zoom out, walk on into the grass
  grass    walk a small W D S A circle until a battle starts; fight it; repeat until the super effective
           moves (or all moves) have no uses left, then return
  return   turn and tilt the camera (right mouse drag) until the AniCenter is ahead, walk to the door

In a battle: FIGHT, then a SUPER EFFECTIVE move with uses left, else any move with uses left.
When your Animon faints the party screen opens: Discord is told and another Animon is picked.
Anything the macro cannot place stops the farm and tells Discord, instead of wandering off.
"""
import logging
import re
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

import config
import vision
from automation import InputBlocked

log = logging.getLogger("hunter")

# The nurse behind the counter, after the walk: her head (y 470 in the user's recording),
# then just below and above it, tried in turn. Used only when her HEAL tag is not found.
NURSE_AT = ((960, 470), (960, 500), (960, 445))
NURSE_TAG = config.ROOT / "assets" / "nurse_heal_tag.png"   # her "HEAL" speech tag
TAG_TO_HEAD = (-95, 36)         # her head, from the tag's centre, at full size
MOVE_INFO = config.ROOT / "assets" / "battle_move_info.png"   # the "i" on every move card
FIGHT_BUTTON = config.ROOT / "assets" / "battle_fight.png"  # fist and "FIGHT" on the menu
FIGHT_TO_RUN = (427, 40)        # RUN's centre, from FIGHT's, at full size (user's recording)
BUBBLE_AT = (900, 200)          # on the speech bubble: clicking it shows the next line
HEALED = "Your Animon are all healed up! Take care out there!"
HEAL_LINES = ("Welcome to the AniCenter!", "Let me take a look at your Animon...", HEALED)
# Right under your character: the grass you stand in. A wider box also took in the grass beside
# the path while standing on it (user's picture, wandered_onto_path.webp).
FEET = (860, 560, 1060, 960)
GRASS_MIN = 0.05
# Back into the grass: first undo the step that left it. Then walk towards grass in sight, but
# only clear grass (0.07): by the door the blue AniCenter reads 0.05 ahead (recording, 25 s).
UNDO = {"w": "s", "s": "w", "a": "d", "d": "a"}
GRASS_SIDES = {"w": (760, 300, 1160, 560), "a": (300, 450, 760, 1000), "d": (1160, 450, 1500, 1000)}
GRASS_IN_SIGHT = 0.07
PATCH_MIN = 20000            # smaller blue patches are scenery or the party icons
HOME_REACH = 450             # further than this from the patch it left: not that patch
TREE_NEAR = 300              # the user's tree picture: its leaves 204 px off; elsewhere 377+
CENTRE_NEAR = 90             # further than this from the patch's middle: walk back to it
FOOT = (960, 580)
STAND = (910, 520, 1010, 640)     # just round the feet, zoomed out or not
AHEAD = {"w": (0, -110), "s": (0, 110), "a": (-110, 0), "d": (110, 0)}   # where a step would go
STEP = 0.35                    # seconds per step up or down in the grass
TILT_DOWN = 1600             # mouse pixels with the right button held: far past straight down,
                             # where the camera stops, so it always ends looking at the floor
# Roblox turns the camera about 0.5 degrees per mouse pixel across and 0.4 up and down.
TILT_STEP = 40               # each step up while looking for the AniCenter, about 15 degrees
TILT_STEPS = 7               # from straight down to a little above level
TURN = 90                    # each turn while looking round, about 45 degrees
TURNS = 12                   # more than once all the way round
BATTLE_LIMIT = 180              # seconds; a battle that takes longer is not one the macro knows


class Stopped(Exception):
    pass


class Lost(Exception):
    """The macro does not know where it is: it stops rather than walk anywhere."""


@dataclass
class Screen:
    kind: str = "world"          # world, menu, moves, party, fainted, dialogue
    lines: list = field(default_factory=list)
    banner: str = ""
    fight: tuple = None          # (centre, scale) of the FIGHT button on the battle menu


def _white_text(frame, top):
    """OCR of white letters only, from `top` (fraction of the height) down."""
    band = frame[int(frame.shape[0] * top):]
    _, s, v = cv2.split(cv2.cvtColor(band, cv2.COLOR_BGR2HSV))
    ink = np.where((v > 215) & (s < 50), 0, 255).astype(np.uint8)
    return vision.ocr(cv2.cvtColor(cv2.resize(ink, None, fx=1.5, fy=1.5), cv2.COLOR_GRAY2BGR))


def read_screen(frame):
    lines = vision.ocr_lines(frame)
    words = [vision.plain(text) for text, _ in lines]
    joined = "".join(words)
    if "party" in words and "inbattle" in joined:
        return Screen("party", lines)
    if sum("uses" in w for w in words) >= 2 or len(move_cards(frame)) >= 2:
        return Screen("moves", lines)
    fight = find_fight(frame)
    if fight or any(w in ("fight", "items") for w in words):
        return Screen("menu", lines, fight=fight)
    # Only the bubble at the top: the "ANI CENTER" place name at the bottom left would match
    # "Welcome to the AniCenter!" and hold the macro at the counter.
    if any(box[1] < 400 and vision.contains(text, line) >= 0.8
           for text, box in lines for line in HEAL_LINES):
        return Screen("dialogue", lines)
    banner = _white_text(frame, 0.82)
    if "fainted" in vision.plain(banner):
        return Screen("fainted", lines, banner)
    return Screen("world", lines, banner)


def _centre(box):
    return ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


_info = None


def move_cards(frame):
    """[(click point, super effective)] for every move card, found by its "i" button (the user's
    moves screens: all four at 0.77 to 1.0; nothing on any other screen above 0.64). A super
    effective card has the green SUPER EFFECTIVE tag above its name."""
    global _info
    if _info is None:
        _info = cv2.imread(str(MOVE_INFO))
    area = frame[550:, 1000:]
    found = []                                        # (score, x, y, scale)
    for scale in np.arange(0.8, 1.45, 0.05):
        button = cv2.resize(_info, None, fx=scale, fy=scale)
        scores = cv2.matchTemplate(area, button, cv2.TM_CCOEFF_NORMED)
        for y, x in zip(*np.nonzero(scores > 0.7)):
            hit = (float(scores[y, x]), 1000 + x + button.shape[1] // 2,
                   550 + y + button.shape[0] // 2, scale)
            same = [f for f in found if abs(f[1] - hit[1]) < 40 and abs(f[2] - hit[2]) < 40]
            if not same:
                found.append(hit)
            elif hit[0] > same[0][0]:
                found[found.index(same[0])] = hit
    cards = []
    for _, x, y, scale in found:
        h, s, v = vision.hsv(frame, (int(x - 200 * scale), int(y - 105 * scale),
                                     int(x - 20 * scale), int(y - 65 * scale)))
        # The tag's green: hue 65 to 68. Super effective cards 0.20 to 0.35, the others 0.08 at most.
        green = ((h >= 55) & (h <= 75) & (s > 110) & (v > 150)).mean()
        cards.append(((int(x - 110 * scale), int(y - 35 * scale)), bool(green > 0.15)))
    return sorted(cards, key=lambda card: (card[0][1] // 60, card[0][0]))   # reading order


def moves(frame, lines):
    """[(click point, super effective)] for every move card: by picture, else from the
    "USES" lines the text reader found."""
    cards = move_cards(frame)
    if len(cards) >= 2:
        return cards
    found = []
    for text, (left, top, right, bottom) in lines:
        if "uses" not in vision.plain(text):
            continue
        # A super effective card has a green tag above its name, over the "USES" text. There
        # the tag is 19 to 28 % green; without it 0 %.
        h, s, v = vision.hsv(frame, (left + 10, max(top - 80, 0), left + 190, max(top - 40, 1)))
        green = ((h >= 40) & (h <= 85) & (s > 120) & (v > 150)).mean()
        found.append(((left + 90, top - 18), green > 0.08))
    return sorted(found, key=lambda card: (card[0][1] // 60, card[0][0]))   # reading order


_fight = None


def find_fight(frame):
    """(centre, scale) of the red FIGHT button, by picture, or None. On the user's recording and
    pictures it scores 0.96 to 0.98 on the battle menu and 0.46 at most anywhere else."""
    global _fight
    if _fight is None:
        _fight = cv2.imread(str(FIGHT_BUTTON))
    left, top = 1000, 550
    area = frame[top:, left:]
    best = (0.0, None)
    for scale in np.arange(0.7, 1.35, 0.05):
        button = cv2.resize(_fight, None, fx=scale, fy=scale)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, button, cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            centre = (left + x + button.shape[1] // 2, top + y + button.shape[0] // 2)
            best = (score, (centre, float(scale)))
    return best[1] if best[0] > 0.7 else None


def menu_button(screen, label):
    """Click point of FIGHT or RUN on the battle menu. FIGHT is found by picture; RUN sits at a
    fixed place right of it (its picture looks like the moves screen's BACK button). Without the
    picture both fall back to reading the labels; RUN's small label is often not read, so it is
    then placed from ITEMS: just right of it and a little lower."""
    if screen.fight:
        (x, y), scale = screen.fight
        return (x, y) if label == "fight" else (int(x + FIGHT_TO_RUN[0] * scale),
                                                int(y + FIGHT_TO_RUN[1] * scale))
    lines = screen.lines
    box = next((b for t, b in lines if vision.plain(t) == label), None)
    if box:
        return _centre(box)
    items = next((b for t, b in lines if vision.plain(t) == "items"), None)
    if label == "run" and items:
        return (items[2] + 60, items[3] + 20)
    raise Lost(f"the battle menu has no {label.upper()} button")


def party_choices(lines):
    """Click points on the names of the party cards below the PARTY title."""
    title = next((box for text, box in lines if vision.plain(text) == "party"), None)
    if not title:
        return []
    names = [box for text, box in lines
             if box[1] > title[3] and len(re.sub(r"[^A-Za-z]", "", text)) >= 4
             and not vision.plain(text).startswith("lv")]
    return [_centre(box) for box in sorted(names, key=lambda b: (b[1] // 100, b[0]))]


_tag = None


def find_nurse(frame):
    """Click point on the nurse, found by her HEAL tag, or None. On the user's recording the
    tag scores 0.82 to 1.0 from the spawn to the counter; every other screen 0.73 at most."""
    global _tag
    if _tag is None:
        _tag = cv2.cvtColor(cv2.imread(str(NURSE_TAG)), cv2.COLOR_BGR2GRAY)
    left, top = 560, 150
    area = cv2.cvtColor(frame[top:700, left:1360], cv2.COLOR_BGR2GRAY)
    best = (0.0, None)
    for scale in np.arange(0.5, 1.45, 0.1):          # smaller when she is further away
        tag = cv2.resize(_tag, None, fx=scale, fy=scale)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, tag, cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            cx, cy = left + x + tag.shape[1] // 2, top + y + tag.shape[0] // 2
            best = (score, (int(cx + TAG_TO_HEAD[0] * scale), int(cy + TAG_TO_HEAD[1] * scale)))
    return best[1] if best[0] > 0.8 else None


def grass_score(frame, box):
    """Share of snow-grass blades in `box`: blue pixels (the user's grass picture: hue 99 to 105)
    next to fine edges. On the user's recording and pictures 0.09 to 0.18 standing in the grass,
    at most 0.025 on snow, the path, by the door and inside the AniCenter."""
    crop = frame[box[1]:box[3], box[0]:box[2]]
    h, s, v = cv2.split(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV))
    blue = (h >= 96) & (h <= 108) & (s > 140) & (v > 120)
    gray = cv2.GaussianBlur(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    edges = (np.abs(cv2.Laplacian(gray, cv2.CV_32F)) > 25).astype(np.uint8)
    near = cv2.dilate(edges, np.ones((5, 5), np.uint8)) > 0
    return float((blue & near).mean())


def grass_patches(frame):
    """Labelled grass patches: blades (as in grass_score) blurred together, so one patch is one
    label. On the user's zoomed-out picture the circled patch is one label of 105,000 pixels and
    the crossed-out grass by the path is a separate one."""
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    blue = (h >= 96) & (h <= 108) & (s > 140) & (v > 120)
    gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    edges = (np.abs(cv2.Laplacian(gray, cv2.CV_32F)) > 25).astype(np.uint8)
    blades = (blue & (cv2.dilate(edges, np.ones((5, 5), np.uint8)) > 0)).astype(np.float32)
    patches = (cv2.blur(blades, (41, 41)) > 0.06).astype(np.uint8)
    count, labels, stats, centres = cv2.connectedComponentsWithStats(patches)
    big = {i: tuple(centres[i]) for i in range(1, count) if stats[i, 4] >= PATCH_MIN}
    return labels, big


def patch_at(labels, big, box):
    """The big patch covering most of `box`, or None."""
    found = labels[box[1]:box[3], box[0]:box[2]].ravel()
    found = found[np.isin(found, list(big))]
    return int(np.bincount(found).argmax()) if found.size >= 200 else None


def nearest(labels, patch):
    """The point of a patch nearest the character's feet."""
    ys, xs = np.nonzero(labels[::4, ::4] == patch)
    i = int(np.argmin((xs * 4 - FOOT[0]) ** 2 + (ys * 4 - FOOT[1]) ** 2))
    return int(xs[i] * 4), int(ys[i] * 4)


def _nearest_in(mask, near_than):
    ys, xs = np.nonzero(mask[::4, ::4])
    if not len(xs):
        return None
    d = (xs * 4 - FOOT[0]) ** 2 + (ys * 4 - FOOT[1]) ** 2
    i = int(np.argmin(d))
    return (int(xs[i] * 4), int(ys[i] * 4)) if d[i] < near_than ** 2 else None


def _big(mask, area):
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    return np.isin(labels, [i for i in range(1, count) if stats[i, 4] >= area])


def tree_near(frame):
    """The nearest point of the snow tree's leaves (the user's picture: big, bright, flat, blue)
    within TREE_NEAR of the feet, or None. Grass is the same blue but full of fine edges."""
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    texture = cv2.blur(np.abs(cv2.Laplacian(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.CV_32F)),
                       (15, 15))
    leaves = (h >= 97) & (h <= 108) & (s > 110) & (v >= 240) & (texture < 6)
    return _nearest_in(_big(leaves, 8000), TREE_NEAR)


def towards(point):
    """The key that walks the character towards a point on screen (W is up the screen)."""
    dx, dy = point[0] - FOOT[0], point[1] - FOOT[1]
    if abs(dx) > abs(dy):
        return "d" if dx > 0 else "a"
    return "s" if dy > 0 else "w"


def towards_grass(frame):
    """W, A or D towards clear grass in sight, or None."""
    sides = {key: grass_score(frame, box) for key, box in GRASS_SIDES.items()}
    key = max(sides, key=sides.get)
    return key if sides[key] >= GRASS_IN_SIGHT else None


def on_spawn_mat(frame):
    """The red mat under the AniCenter spawn point fills the bottom middle."""
    h, s, v = vision.hsv(frame, (730, 660, 1190, 990))
    # In the game's own view the mat fills about 0.22 of the box; other screens stay under 0.02.
    return float((((h < 6) | (h > 174)) & (s > 170) & (v > 140)).mean()) > 0.08


def _distance(a, b):
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


class _Finder:
    """Where the AniCenter building is on screen, by matching picture features."""

    def __init__(self):
        self.sift = cv2.SIFT_create()
        self.templates = []
        # far / near: straight on from the grass; side: half cut off, seen from beside the path.
        for name in ("anicenter_far.png", "anicenter_near.png", "anicenter_side.png"):
            image = cv2.imread(str(config.ROOT / "assets" / name), cv2.IMREAD_GRAYSCALE)
            self.templates.append(self.sift.detectAndCompute(image, None))
        self.matcher = cv2.BFMatcher()

    def __call__(self, frame):
        points, described = self.sift.detectAndCompute(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), None)
        if described is None or len(points) < 10:
            return None
        best = None
        for template_points, template_described in self.templates:
            pairs = [p for p, q in self.matcher.knnMatch(template_described, described, k=2)
                     if p.distance < 0.75 * q.distance]
            if len(pairs) < 15:
                continue
            src = np.float32([template_points[p.queryIdx].pt for p in pairs])
            dst = np.float32([points[p.trainIdx].pt for p in pairs])
            _, inliers = cv2.estimateAffine2D(src, dst, ransacReprojThreshold=6)
            if inliers is None:
                continue
            count = int(inliers.sum())
            # Under 15 agreeing features is what unrelated scenery reaches.
            if count >= 15 and (best is None or count > best[0]):
                best = (count, tuple(dst[inliers.ravel() == 1].mean(0)))
        return best[1] if best else None


class Farmer:
    def __init__(self, game, cfg, notifier, emit=lambda kind, data: None,
                 sleep=time.sleep, clock=time.monotonic, find_centre=None):
        self.game, self.cfg, self.notifier, self.emit = game, cfg, notifier, emit
        self._sleep, self.clock = sleep, clock
        self.find_centre = find_centre or _Finder()
        self.stopping = False
        self.state = "Stopped"
        self.wins = self.heals = self.faints = self.since_heal = 0
        self.out_of_moves = False        # no move has uses: RUN, then heal
        self.need_heal = False           # super effective moves used up: finish the battle, then heal
        self.last_move = None
        self.started = clock()

    # --- control
    def stop(self):
        self.stopping = True

    def wait(self, seconds):
        end = self.clock() + seconds
        while self.clock() < end:
            if self.stopping:
                raise Stopped
            self._sleep(min(0.05, end - self.clock()))

    def _set(self, state):
        self.state = state
        log.info("Snowflake farming: %s", state)
        self._stats()

    def _stats(self):
        self.emit("farm", {"state": self.state, "wins": self.wins, "heals": self.heals,
                           "faints": self.faints, "runtime": self.clock() - self.started})

    def _tell(self, key, text, frame=None, ping=False):
        jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes() \
            if frame is not None else None
        details = {"Battles won": str(self.wins), "Heals": str(self.heals),
                   "Your Animon fainted": str(self.faints)}
        self.notifier.notify(key, text, details, jpg, ping=self.cfg.discord_id if ping else "")

    def _hold(self, key, seconds):
        if seconds > 0:
            self._input(self.game.hold, key, seconds, self.wait)

    def _click(self, point):
        self._input(self.game.click, point)

    def _input(self, action, *args):
        """Another window in front of Roblox (a notification, a click elsewhere) blocks input:
        wait for it to go away instead of stopping in the middle of the grass."""
        for attempt in range(30):
            try:
                return action(*args)
            except InputBlocked as error:
                if attempt == 0:
                    log.warning("Snowflake farming: %s, waiting", error)
                problem = error
                self.wait(2)
        raise Lost(f"{problem} for a minute")

    def run(self):
        self.started = self.clock()
        frame = None
        try:
            while not self.stopping:
                self.heal()
                self.go_out()
                self.grass()
                self.go_back()
        except Stopped:
            pass
        except Lost as error:
            log.error("Snowflake farming stopped: %s", error)
            try:
                frame = self.game.frame()
            except Exception:            # the message matters more than its picture
                frame = None
            self._tell(f"farm-lost-{self.clock():.0f}", f"⚠️ Snowflake farming stopped: {error}",
                       frame, ping=True)
        finally:
            self._set("Stopped")

    # --- the loop
    def heal(self):
        self._set("Healing")
        if not on_spawn_mat(self.game.frame()):
            raise Lost("not on the AniCenter spawn mat. Stand on it and press START")
        self._hold("w", self.cfg.sf_to_nurse)
        self._hold("e", 0.1)
        seen_end, talked, start, last_talk, tries = False, False, self.clock(), -9.0, 0
        while self.clock() - start < 40:
            frame = self.game.frame()
            screen = read_screen(frame)
            if screen.kind == "dialogue":
                seen_end |= any(vision.contains(t, HEALED) >= 0.8 for t, _ in screen.lines)
                talked = True
                self._click(BUBBLE_AT)
                last_talk = self.clock()             # healing pauses between lines: wait it out
            # Her bubble is gone for about 7 s while she heals (user's recording), so only
            # "Take care out there!" ends it. Fast clicking can skip that line unread: 12 s
            # without her talking then means the heal is done too.
            # 1 s after her last line, so one misread frame does not leave her bubble up. Her
            # HEAL tag is hidden while you talk and heal, and back once she is done (user's
            # recording): that ends it even when "Take care out there!" was never read.
            elif talked and self.clock() - last_talk > 1 and (seen_end or find_nurse(frame)):
                self._done_healing()
                return
            elif talked and self.clock() - last_talk > 15:  # her pause was 10 s in the recording
                self._done_healing()
                return
            elif not talked and self.clock() - last_talk > 2:
                spot = find_nurse(frame)
                self._click(spot or NURSE_AT[tries % len(NURSE_AT)])
                tries += 0 if spot else 1
                last_talk = self.clock()
            self.wait(0.6)
        raise Lost("the nurse did not heal your Animon")

    def _done_healing(self):
        self.heals += 1
        self.since_heal, self.out_of_moves, self.need_heal = 0, False, False
        log.info("Snowflake farming: healed")

    def go_out(self):
        self._set("Walking to the grass")
        self._hold("s", self.cfg.sf_walk_out)
        self._zoom_out()
        self._hold("s", self.cfg.sf_to_grass)

    def grass(self):
        self._set("In the grass")
        step, outside, last, home, been_in = 0, 0, None, None, False
        while not (self.out_of_moves or self.need_heal):
            frame = self.game.frame()
            kind = read_screen(frame).kind
            if kind in ("menu", "moves", "party"):  # a battle's intro alone is no reason to stop
                self.battle()
                outside, last, home = 0, None, None  # the battle may have turned the camera
                self._zoom_out()                     # the battle put the camera back
                continue
            if kind != "world":
                self.wait(0.3)
                continue
            labels, big = grass_patches(frame)
            inside = grass_score(frame, FEET) >= GRASS_MIN
            if not inside and been_in and big:
                # Walked out of the patch it was in, or the battle turned the camera: back to the
                # patch it was in (its centre moves little in one step), else the nearest one.
                # Never one further off, such as the grass by the path.
                near = min(big, key=lambda i: _distance(big[i], home)) if home else \
                    min(big, key=lambda i: _distance(nearest(labels, i), FOOT))
                if _distance(nearest(labels, near), FOOT) < HOME_REACH ** 2:
                    outside += 1
                    if outside > 40:
                        raise Lost("walked out of the grass and could not find it again")
                    home = big[near]
                    # Back in at its nearest edge, not its middle: the start of the patch.
                    self._hold(towards(nearest(labels, near)), STEP)
                    continue
            here = patch_at(labels, big, STAND) if inside else None
            if here is not None:
                outside, home, been_in = 0, big[here], True
                # The next step of the circle, but only one that stays in this patch. At its edge
                # the step out AND the step back are both left out: skipping only the step out
                # made every circle end one step deeper in the patch.
                fits = {}
                for k, (dx, dy) in AHEAD.items():
                    probe = (STAND[0] + dx, STAND[1] + dy, STAND[2] + dx, STAND[3] + dy)
                    fits[k] = patch_at(labels, big, probe) == here
                both = [k for k in "wdsa" if fits[k] and fits[UNDO[k]]]
                allowed = both or [k for k in "wdsa" if fits[k]] or ["wdsa"[step % 4]]
                for turn in range(4):
                    key = "wdsa"[(step + turn) % 4]
                    if key in allowed:
                        step += turn
                        break
                tree = tree_near(frame)
                if tree:
                    # The tree's leaves: step away from them, staying in the patch if possible.
                    key = max([k for k in "wdsa" if fits[k]] or [UNDO[towards(tree)]],
                              key=lambda k: _distance((FOOT[0] + AHEAD[k][0], FOOT[1] + AHEAD[k][1]),
                                                      tree))
                elif _distance(home, FOOT) > CENTRE_NEAR ** 2:
                    key = towards(home)              # off its middle: back to the middle
                last = key
                self._hold(key, STEP)
                step += 1
                continue
            if grass_score(frame, FEET) < GRASS_MIN:
                outside += 1                         # walked out: back into the grass
                if outside > 40:
                    raise Lost("walked out of the grass and could not find it again")
                # Undo the step that left it (no step yet: the walk out stopped short, so S, the
                # way it enters the grass). After 3 steps: towards grass in sight, else S.
                if outside <= 3:
                    key = UNDO[last] if last else "s"
                else:
                    key = towards_grass(frame) or "s"
                self._hold(key, STEP)
                continue
            outside = 0
            last = "wdsa"[step % 4]
            self._hold(last, STEP)                   # W D S A: a small circle in the grass
            step += 1

    def _zoom_out(self):
        """The user's view for the grass: zoomed out (O) and looking down from above (right
        mouse button held, mouse moved down). The tilt stops at straight down, so too much is
        fine."""
        self._hold("o", 2.0)
        # Never drag the mouse over a battle screen: the moves and menu buttons are there.
        if read_screen(self.game.frame()).kind == "world":
            self._input(self.game.drag, 0, TILT_DOWN, self.wait)

    def go_back(self):
        self._set("Turning to the AniCenter")
        self._find_centre()
        self._set("Walking to the AniCenter")
        for _ in range(60):
            self._hold("w", 0.5)
            frame = self.game.frame()
            if on_spawn_mat(frame):
                return
            if read_screen(frame).kind != "world":
                self.battle()                        # a wild Animon on the way
                self._find_centre()
            else:
                self._face_centre(turns=6, lost_ok=True)
        raise Lost("walked for 30 seconds without reaching the AniCenter")

    def _find_centre(self):
        """Right mouse button held: from looking straight down, tilt up a step at a time and at
        each step turn all the way round until the AniCenter is ahead. Not found: zoom in once
        and look again; still not found: stop and say so."""
        for zoomed in (False, True):
            self._input(self.game.drag, 0, TILT_DOWN, self.wait)
            for _ in range(TILT_STEPS):
                self._input(self.game.drag, 0, -TILT_STEP, self.wait)
                if self._face_centre(turns=TURNS, lost_ok=True):
                    return
            if not zoomed:
                self._hold("i", 0.6)                 # too far out to make it out: come closer once
        raise Lost("could not find the AniCenter by turning and tilting the camera")

    def _face_centre(self, turns, lost_ok=False):
        for _ in range(turns):
            spot = self.find_centre(self.game.frame())
            off = spot[0] - vision.REF_W / 2 if spot else None
            if spot and abs(off) < 120:
                return True
            # Seen: turn towards it. Not seen: turn on round to the left to look for it.
            if spot:
                dx = int(max(-150, min(150, off / 4)))
                dx = dx if abs(dx) >= 20 else (20 if off > 0 else -20)
            else:
                dx = -TURN
            self._input(self.game.drag, dx, 0, self.wait)
            self.wait(0.15)
        if not lost_ok:
            raise Lost("could not find the AniCenter by turning the camera")
        return False

    # --- battles
    def battle(self):
        self._set("Battle")
        start, quiet, tried, picked = self.clock(), None, set(), 0
        self.last_move, ran, fought = None, False, False
        while self.clock() - start < BATTLE_LIMIT:
            frame = self.game.frame()
            screen = read_screen(frame)
            fought |= screen.kind in ("menu", "moves")
            if screen.kind == "world":
                quiet = quiet or self.clock()
                # In the user's recording the intro shows no menu for 10 s, a move's animation
                # and the end after "fainted" about 8 s each: 6 s cut battles in two.
                if self.clock() - quiet > (12 if fought else 20):
                    if fought and not ran:           # a battle ends by running or by winning
                        self.wins += 1
                        self.since_heal += 1
                    self._set("In the grass")
                    return
                self.wait(0.3)
                continue
            quiet = None
            if screen.kind == "party":
                if picked == 0:
                    self.faints += 1
                    # The game makes you send one out before RUN is there: no fighting with it,
                    # RUN at the menu, then back to the AniCenter to heal.
                    self.out_of_moves = True
                    log.warning("Your Animon fainted: sending one out only to run, then healing")
                    self._tell(f"farm-faint-{self.faints}", "💀 Your Animon fainted", frame, ping=True)
                choices = party_choices(screen.lines)
                if not choices:
                    raise Lost("the party screen has no Animon to pick")
                self._click(choices[picked % len(choices)])   # a fainted one does nothing
                picked += 1
                self.wait(1.0)
            elif screen.kind == "menu":
                picked, self.last_move = 0, None     # back at the menu: the move went through
                ran = self.out_of_moves
                self._click(menu_button(screen, "run" if ran else "fight"))
            elif screen.kind == "moves":
                self._pick_move(frame, screen, tried)
            self.wait(0.5)
        raise Lost("a battle took longer than 3 minutes")

    def _pick_move(self, frame, screen, tried):
        if self.last_move:
            index, when = self.last_move
            if self.clock() - when < 2.5:
                return                            # give the move time to start
            tried.add(index)                      # still choosing: that move had no uses left
        every = moves(frame, screen.lines)
        cards = [(i, point, super_effective)
                 for i, (point, super_effective) in enumerate(every) if i not in tried]
        if any(se for _, se in every) and not any(se for _, _, se in cards):
            self.need_heal = True                 # every super effective move is at 0 uses
        if not cards:
            # Every move was tried and none was used: no uses left. Back, then RUN.
            self.out_of_moves = True
            box = next((b for t, b in screen.lines if vision.plain(t) == "back"), None)
            if box:
                self._click(_centre(box))
            return
        index, point, _ = max(cards, key=lambda card: card[2])   # super effective first
        self._click(point)
        self.last_move = (index, self.clock())
