"""The desktop window. All game work happens in a Hunter on its own thread."""
import logging
import threading
import time

import cv2
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QPushButton, QSizePolicy,
    QSpinBox, QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

import detection
import discord_webhook
import logger
import vision
from afk_manager import AfkManager
from automation import RobloxGame, keep_awake, key_pressed
from config import ROOT, Config
from simulator import FakeGame
from snowflake import Farmer
from beam import BeamHunter
from state_machine import GOKU_STATES, HELD_STATES, Hunter, State, format_time
from vision import REF_H, REF_W, WindowLost

log = logging.getLogger("hunter")
EMERGENCY_VK, EMERGENCY_NAME = 0x77, "F8"

STYLE = """
* { font-family: 'Segoe UI'; font-size: 13px; color: #e6e9f2; }
QMainWindow, QWidget#page { background: #12141c; }
QFrame#card { background: #1b1e2a; border-radius: 10px; }
QLabel { background: transparent; }
QLabel#title { font-size: 18px; font-weight: 600; }
QLabel#dim { color: #98a0b8; }
QLabel#value { font-size: 17px; font-weight: 600; }
QPushButton { background: #2b3044; border: 1px solid #3b4260; border-radius: 7px; padding: 8px 12px; }
QPushButton:hover { background: #37405c; }
QPushButton:focus { border-color: #8fb0ff; }
QPushButton:disabled { color: #666d85; background: #1f2230; border-color: #2a2e3f; }
QPushButton#start { background: #1f7a4a; border-color: #2fa367; font-weight: 600; }
QPushButton#start:disabled { background: #1f2230; border-color: #2a2e3f; }
QPushButton#danger { background: #a32637; border-color: #d1455a; font-weight: 600; }
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit { background: #0e1017; border: 1px solid #343a52;
  border-radius: 6px; padding: 5px; selection-background-color: #3d5bbf; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: #1b1e2a; padding: 8px 14px; border-top-left-radius: 7px;
  border-top-right-radius: 7px; margin-right: 3px; }
QTabBar::tab:selected { background: #2b3044; }
QWidget#shiny { background: #3a2a00; }
QWidget#check { background: #40200a; }
QLabel#banner { font-size: 44px; font-weight: 800; color: #ffd34d; }
"""


class Bridge(QObject):
    """Carries events from the worker threads into the GUI thread."""
    event = Signal(str, object)
    log_line = Signal(str)
    discord = Signal(str)


class _LogToGui(logging.Handler):
    def __init__(self, bridge):
        super().__init__()
        self.bridge = bridge
        self.setFormatter(logger.formatter())

    def emit(self, record):
        self.bridge.log_line.emit(self.format(record))


class Picture(QLabel):
    """Shows a BGR image scaled to fit and reports clicks as fractions of the image."""
    picked = Signal(float, float)

    def __init__(self, text=""):
        super().__init__(text)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(320, 170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.full = None

    def show_image(self, image):
        height, width = image.shape[:2]
        self.full = QPixmap.fromImage(
            QImage(image.tobytes(), width, height, width * 3, QImage.Format_BGR888))
        self._fit()

    def _fit(self):
        if self.full:
            self.setPixmap(self.full.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        self._fit()

    def mousePressEvent(self, event):
        shown = self.pixmap()
        if not shown or shown.isNull():
            return
        x = (event.position().x() - (self.width() - shown.width()) / 2) / shown.width()
        y = (event.position().y() - (self.height() - shown.height()) / 2) / shown.height()
        if 0 <= x <= 1 and 0 <= y <= 1:
            self.picked.emit(x, y)


def annotate(frame, reading, afk_point=None):
    """Draw what the detector looks at."""
    out = frame.copy()
    colour = {detection.NORMAL: (255, 160, 40), detection.SHINY: (40, 215, 255),
              detection.UNCERTAIN: (0, 140, 255)}.get(reading.label)
    if colour:
        for (left, top, right, bottom), thick in ((detection.GOKU_BOX, 4), (detection.OUTFIT_BOX, 2)):
            cv2.rectangle(out, (left, top), (right, bottom), colour, thick)
        cv2.putText(out, f"{reading.label} {reading.confidence:.0%}", (detection.GOKU_BOX[0], 545),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.1, colour, 3, cv2.LINE_AA)
    buttons = vision.find_buttons(frame)
    if buttons:
        for left, top, right, bottom in (buttons.yes, buttons.no):
            cv2.rectangle(out, (left, top), (right, bottom), (255, 255, 255), 3)
    if afk_point:
        cv2.drawMarker(out, afk_point, (120, 255, 120), cv2.MARKER_CROSS, 40, 4)
    return out


def card(*items, title=None):
    frame = QFrame(objectName="card")
    box = QVBoxLayout(frame)
    if title:
        box.addWidget(QLabel(title, objectName="title"))
    for item in items:
        box.addLayout(item) if hasattr(item, "addItem") else box.addWidget(item)
    return frame


def button(text, action, name=""):
    widget = QPushButton(text, objectName=name)
    widget.clicked.connect(lambda: action())
    return widget


class RealTimeClock:
    """Lets the simulator run at normal speed on the dashboard."""
    time = staticmethod(time.monotonic)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Animon Shiny Hunter")
        self.resize(1180, 800)
        self.cfg = Config.load()
        self.hunter = self.thread = None
        self.farmer = self.farm_thread = None
        self.beam = self.beam_thread = None
        self.simulated = False
        self.last_frame = None
        self.last_shown = 0.0
        self.found, self.discord_text, self.afk_text = None, "", ""
        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.bridge.discord.connect(self._on_discord)
        log.addHandler(_LogToGui(self.bridge))
        self.notifier = discord_webhook.Notifier(on_status=self.bridge.discord.emit)

        self.pages = QStackedWidget()
        self.setCentralWidget(self.pages)
        self.pages.addWidget(self._build_dashboard())
        self.pages.addWidget(self._build_found())
        self.bridge.log_line.connect(self.log_view.appendPlainText)
        for spin in self.findChildren(QAbstractSpinBox):
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet(STYLE)

        self.timer = QTimer(self, interval=30, timeout=self._poll)
        self.timer.start()
        self._refresh_buttons()
        self._refresh_afk()

    # --- building
    def _build_dashboard(self):
        self.start_button = button("START HUNTING", self.start, "start")
        self.pause_button = button("PAUSE", self.pause)
        self.resume_button = button("RESUME", self.resume)
        self.stop_button = button("STOP", self.stop)
        emergency = button(f"EMERGENCY STOP  ({EMERGENCY_NAME})", self.emergency_stop, "danger")
        row = QHBoxLayout()
        for widget in (self.pause_button, self.resume_button, self.stop_button):
            row.addWidget(widget)
        controls = card(self.start_button, row, emergency, title="Animon Shiny Hunter")

        grid = QGridLayout()
        self.values = {}
        for i, (key, text) in enumerate((
                ("status", "Status"), ("runtime", "Session time"), ("encounters", "Encounters"),
                ("normals", "Normal"), ("shinies", "Shiny"), ("goku", "Last Goku"),
                ("confidence", "Confidence"), ("colour", "Outfit colour"))):
            grid.addWidget(QLabel(text, objectName="dim"), i, 0)
            self.values[key] = QLabel("-", objectName="value", wordWrap=True)
            grid.addWidget(self.values[key], i, 1)
        grid.setColumnStretch(1, 1)
        self.message = QLabel("", wordWrap=True)
        self.message.setStyleSheet("color:#ffb454")
        stats = card(grid, self.message, title="Statistics")

        left = QVBoxLayout()
        left.addWidget(controls)
        left.addWidget(stats)
        left.addStretch()

        self.preview = Picture("The game picture appears here while hunting")
        self.preview.picked.connect(self._pick_point)
        self.zoom = Picture("Goku")
        self.zoom.setMinimumSize(170, 170)
        self.zoom.setMaximumWidth(230)
        pictures = QHBoxLayout()
        pictures.addWidget(self.preview, 4)
        pictures.addWidget(self.zoom, 1)

        self.tabs = QTabWidget()
        self.log_view = QPlainTextEdit(readOnly=True, maximumBlockCount=2000)
        for name, page in (("Log", self.log_view), ("Discord", self._discord_tab()),
                           ("AFK keep-alive", self._afk_tab()), ("Detection", self._detection_tab()),
                           ("Test", self._test_tab()), ("Snowflake farming", self._farm_tab()),
                           ("Shiny Beam", self._beam_tab())):
            self.tabs.addTab(page, name)

        right = QVBoxLayout()
        right.addWidget(card(pictures), 3)
        right.addWidget(self.tabs, 2)
        page = QWidget(objectName="page")
        body = QHBoxLayout(page)
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(330)
        left.setContentsMargins(0, 0, 0, 0)
        body.addWidget(side)
        body.addLayout(right, 1)
        return page

    def _discord_tab(self):
        self.url = QLineEdit(echoMode=QLineEdit.Password)
        self.url.setPlaceholderText("https://discord.com/api/webhooks/...")
        self.user_id = QLineEdit(self.cfg.discord_id)
        self.user_id.setPlaceholderText("a number, not your @name: needed for the ping")
        self.user_id.editingFinished.connect(self._save_user_id)
        saved = bool(discord_webhook.load_url())
        self.discord_status = QLabel("Webhook saved" if saved else "No webhook saved yet")
        row = QHBoxLayout()
        row.addWidget(button("Save", self._save_webhook))
        row.addWidget(button("Send test message", self._test_webhook))
        row.addWidget(button("Forget webhook", self._forget_webhook))
        note = QLabel("The address is kept in Windows Credential Manager, never in a file, log or "
                      "screenshot.\nUser ID: in Discord turn on Settings > Advanced > Developer Mode, "
                      "then right-click your name > Copy User ID.", objectName="dim", wordWrap=True)
        form = QFormLayout()
        form.addRow("Webhook URL", self.url)
        form.addRow("Your user ID", self.user_id)
        form.addRow("Status", self.discord_status)
        box = card(form, row, note)
        box.layout().addStretch()
        return box

    def _afk_tab(self):
        self.afk_on = QCheckBox("Keep Roblox active while a Goku is held")
        self.afk_on.setChecked(self.cfg.afk_enabled)
        self.afk_every = QSpinBox(minimum=30, maximum=1080, suffix=" s", value=self.cfg.afk_interval)
        self.afk_x = QDoubleSpinBox(minimum=0, maximum=100, decimals=1, suffix=" %",
                                    value=self.cfg.afk_x * 100)
        self.afk_y = QDoubleSpinBox(minimum=0, maximum=100, decimals=1, suffix=" %",
                                    value=self.cfg.afk_y * 100)
        self.pick = QPushButton("Pick on the picture above", checkable=True)
        spots = QHBoxLayout()
        for widget in (QLabel("from left"), self.afk_x, QLabel("from top"), self.afk_y, self.pick):
            spots.addWidget(widget)
        self.afk_status = QLabel(wordWrap=True)
        form = QFormLayout()
        form.addRow(self.afk_on)
        form.addRow("Every", self.afk_every)
        form.addRow("Safe point", spots)
        form.addRow("Status", self.afk_status)
        form.addRow("", button("Prove the click again", self._reset_proof))
        for widget in (self.afk_every, self.afk_x, self.afk_y):
            widget.valueChanged.connect(self._afk_changed)
        self.afk_on.toggled.connect(self._afk_changed)
        note = QLabel("In your recording a click anywhere moves the dialogue on. So the macro first "
                      "tests this point during a normal encounter, and clicks it during a shiny "
                      "only if the dialogue stayed put.", objectName="dim", wordWrap=True)
        return card(form, note)

    def _detection_tab(self):
        form = QFormLayout()
        for name, text, low, high, step in (
                ("confidence", "Lowest confidence", 0.6, 0.99, 0.01),
                ("walk_forward", "Walk: hold W (s)", 0.2, 5, 0.05),
                ("walk_right", "Walk: hold D (s)", 0.2, 5, 0.05)):
            spin = QDoubleSpinBox(minimum=low, maximum=high, singleStep=step, decimals=2,
                                  value=getattr(self.cfg, name))
            spin.valueChanged.connect(lambda value, name=name: self._set(name, value))
            form.addRow(text, spin)
        frames = QSpinBox(minimum=3, maximum=30, value=self.cfg.frames)
        frames.valueChanged.connect(lambda value: self._set("frames", value))
        form.addRow("Frames that must agree", frames)
        note = QLabel("Changes apply from the next encounter.", objectName="dim")
        box = card(form, note)
        box.layout().addStretch()
        return box

    def _test_tab(self):
        row = QHBoxLayout()
        row.addWidget(button("Check a picture...", self._test_picture))
        self.capture_button = button("Look at Roblox now", self._test_capture)
        row.addWidget(self.capture_button)
        self.sim_normal = button("Simulate normal hunt", lambda: self.start(simulate=()))
        self.sim_shiny = button("Simulate a shiny", lambda: self.start(simulate={1}))
        row.addWidget(self.sim_normal)
        row.addWidget(self.sim_shiny)
        self.test_result = QPlainTextEdit(readOnly=True)
        note = QLabel("Nothing here clicks in Roblox. The simulation plays your own recording; its "
                      "shiny is normal Goku repainted in the colours of your shiny picture.",
                      objectName="dim", wordWrap=True)
        return card(row, note, self.test_result)

    def _farm_tab(self):
        self.farm_start = button("START FARMING", self.start_farm, "start")
        self.farm_stop = button("STOP FARMING", self.stop_farm)
        row = QHBoxLayout()
        row.addWidget(self.farm_start)
        row.addWidget(self.farm_stop)
        self.farm_values = {}
        stats = QGridLayout()
        for i, (key, text) in enumerate((("state", "Status"), ("runtime", "Time"),
                                         ("wins", "Battles won"), ("heals", "Heals"),
                                         ("faints", "Your Animon fainted"))):
            stats.addWidget(QLabel(text, objectName="dim"), i // 3, (i % 3) * 2)
            self.farm_values[key] = QLabel("-", objectName="value")
            stats.addWidget(self.farm_values[key], i // 3, (i % 3) * 2 + 1)
        form = QFormLayout()
        for name, text, low, high in (("sf_to_nurse", "Spawn to nurse: hold W (s)", 0, 10),
                                      ("sf_walk_out", "Out of the door: hold S (s)", 0, 15),
                                      ("sf_to_grass", "On to the grass: hold S (s)", 0, 30)):
            spin = QDoubleSpinBox(minimum=low, maximum=high, singleStep=0.1, decimals=2,
                                  value=getattr(self.cfg, name))
            spin.valueChanged.connect(lambda value, name=name: self._set(name, value))
            form.addRow(text, spin)
        note = QLabel("Separate from the shiny hunt. Start standing on the AniCenter spawn mat. "
                      "It keeps fighting until the super effective moves have no uses left, "
                      "then goes back to heal. "
                      "Discord pings you when your Animon faints, and when the macro gets lost it "
                      "stops instead of wandering. F8 stops it too.", objectName="dim", wordWrap=True)
        return card(row, stats, form, note)

    @property
    def farming(self):
        return self.farm_thread is not None and self.farm_thread.is_alive()

    def start_farm(self):
        if self.running or self.farming or self.beaming:
            return
        game = RobloxGame()
        try:
            game.attach()
        except WindowLost as error:
            self.farm_values["state"].setText(f"Cannot start: {error}")
            return
        self.farmer = Farmer(game, self.cfg, self.notifier, self.bridge.event.emit)
        self.farm_thread = threading.Thread(target=self._run_farm, daemon=True, name="farmer")
        self.farm_thread.start()
        self._refresh_buttons()

    def _run_farm(self):
        keep_awake(True)
        try:
            self.farmer.run()
        except Exception:                    # shown in the log instead of closing silently
            log.exception("Snowflake farming crashed")
        finally:
            keep_awake(False)

    def stop_farm(self):
        if self.farmer:
            self.farmer.stop()

    def _beam_tab(self):
        self.beam_start = button("START SHINY BEAM", self.start_beam, "start")
        self.beam_stop = button("STOP SHINY BEAM", self.stop_beam)
        row = QHBoxLayout()
        row.addWidget(self.beam_start)
        row.addWidget(self.beam_stop)
        self.beam_values = {}
        stats = QGridLayout()
        for i, (key, text) in enumerate((("state", "Status"), ("runtime", "Time"),
                                         ("encounters", "Encounters"), ("normals", "Normal"),
                                         ("shinies", "Shiny"))):
            stats.addWidget(QLabel(text, objectName="dim"), i // 3, (i % 3) * 2)
            self.beam_values[key] = QLabel("-", objectName="value")
            stats.addWidget(self.beam_values[key], i // 3, (i % 3) * 2 + 1)
        note = QLabel("Separate from the shiny Goku hunt. Stand in Devil's Sewer where W walks you "
                      "into the shark. Normal (orange) Shark Devils are reset with RESET, then YES. "
                      "A red one is held: nothing is clicked, Discord pings you, and the pointer "
                      "moves now and then so Roblox does not disconnect you. If it is not sure, it "
                      "holds it for you too. Stop it yourself when you are back. F8 stops it too.",
                      objectName="dim", wordWrap=True)
        return card(row, stats, note)

    @property
    def beaming(self):
        return self.beam_thread is not None and self.beam_thread.is_alive()

    def start_beam(self):
        if self.running or self.farming or self.beaming:
            return
        game = RobloxGame()
        try:
            game.attach()
        except WindowLost as error:
            self.beam_values["state"].setText(f"Cannot start: {error}")
            return
        self.beam = BeamHunter(game, self.cfg, self.notifier, self.bridge.event.emit)
        self.beam_thread = threading.Thread(target=self._run_beam, daemon=True, name="beam")
        self.beam_thread.start()
        self._refresh_buttons()

    def _run_beam(self):
        keep_awake(True)
        try:
            self.beam.run()
        except Exception:                    # shown in the log instead of closing silently
            log.exception("Shiny Beam crashed")
        finally:
            keep_awake(False)

    def stop_beam(self):
        if self.beam:
            self.beam.stop()

    def _build_found(self):
        self.found_page = QWidget(objectName="shiny")
        box = QVBoxLayout(self.found_page)
        self.banner = QLabel("", objectName="banner", alignment=Qt.AlignCenter, wordWrap=True)
        self.found_text = QLabel("", alignment=Qt.AlignCenter, wordWrap=True)
        self.found_text.setStyleSheet("font-size:17px")
        self.found_picture = Picture()
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button("I have handled it: stop the macro", self.stop, "danger"))
        row.addStretch()
        box.addWidget(self.banner)
        box.addWidget(self.found_picture, 1)
        box.addWidget(self.found_text)
        box.addLayout(row)
        return self.found_page

    # --- hunt control
    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, simulate=None):
        if self.running:
            return
        self.simulated = simulate is not None
        self.message.setText("")
        cfg = Config(**vars(self.cfg))
        try:
            if self.simulated:
                game, notifier = FakeGame(RealTimeClock, simulate), _SilentNotifier(self.bridge)
                cfg.afk_interval, shots = 30, ROOT / "screenshots" / "simulated"
            else:
                game, notifier, shots = RobloxGame(), self.notifier, ROOT / "screenshots"
                game.attach()
                cfg = self.cfg
                if not discord_webhook.load_url():
                    log.warning("No Discord webhook saved: a shiny will only show on this screen")
                elif not cfg.discord_id:
                    log.warning("No Discord user ID saved: a shiny is posted but does not ping you")
        except (WindowLost, FileNotFoundError) as error:
            self.message.setText(f"Cannot start: {error}")
            return
        self.found, self.discord_text, self.afk_text = None, "waiting", ""
        self.hunter = Hunter(game, cfg, notifier, self.bridge.event.emit, shots=shots)
        self.thread = threading.Thread(target=self._run_hunter, daemon=True, name="hunter")
        self.thread.start()
        self._refresh_buttons()

    def _run_hunter(self):
        keep_awake(True)
        try:
            self.hunter.run()
        finally:
            keep_awake(False)

    def pause(self):
        if self.hunter:
            self.hunter.pause()

    def resume(self):
        if self.hunter:
            self.hunter.resume()

    def stop(self):
        if self.hunter:
            self.hunter.stop()
        self.pages.setCurrentIndex(0)

    def emergency_stop(self):
        if self.running and not self.hunter.stopping:
            self.hunter.stop()
            log.warning("EMERGENCY STOP")
        if self.farming and not self.farmer.stopping:
            self.farmer.stop()
            log.warning("EMERGENCY STOP")
        if self.beaming and not self.beam.stopping:
            self.beam.stop()
            log.warning("EMERGENCY STOP")

    def _poll(self):
        """Every 30 ms: emergency key, clock, buttons."""
        if key_pressed(EMERGENCY_VK):
            self.emergency_stop()
        if self.hunter:
            self.values["runtime"].setText(format_time(self.hunter.runtime))
        self._refresh_buttons()

    def _refresh_buttons(self):
        running = self.running
        held = running and self.hunter.held
        paused = running and self.hunter.paused and not held
        for widget in (self.start_button, self.sim_normal, self.sim_shiny, self.capture_button):
            widget.setEnabled(not running and not self.farming and not self.beaming)
        self.farm_start.setEnabled(not running and not self.farming and not self.beaming)
        self.farm_stop.setEnabled(self.farming)
        if self.farming:
            self.farm_values["runtime"].setText(format_time(time.monotonic() - self.farmer.started))
        self.beam_start.setEnabled(not running and not self.farming and not self.beaming)
        self.beam_stop.setEnabled(self.beaming)
        if self.beaming:
            self.beam_values["runtime"].setText(format_time(time.monotonic() - self.beam.started))
        self.pause_button.setEnabled(running and not paused and not held)
        self.resume_button.setEnabled(paused)
        self.stop_button.setEnabled(running)
        state = self.hunter.state if self.hunter else State.STOPPED
        text = "PAUSED" if paused else state.name.replace("_", " ").capitalize()
        if running and self.simulated:
            text += " (simulation)"
        if self.values["status"].text() != text:
            self.values["status"].setText(text)

    # --- events from the hunter
    def _on_event(self, kind, data):
        if kind == "frame":
            self._show_frame(*data)
        elif kind == "stats":
            for key in ("encounters", "normals", "shinies"):
                self.values[key].setText(str(data[key]))
            self.message.setText(data["reason"])
        elif kind == "found":
            self._show_found(data)
        elif kind == "farm":
            for key in ("state", "wins", "heals", "faints"):
                self.farm_values[key].setText(str(data[key]))
        elif kind == "beam":
            for key in ("state", "encounters", "normals", "shinies"):
                self.beam_values[key].setText(str(data[key]))
        elif kind == "afk":
            self.afk_text = data
            self._refresh_found()
        elif kind == "config" and not self.simulated:
            self.cfg.save()
            self._refresh_afk()

    def _show_frame(self, frame, reading, state):
        self.last_frame = frame
        judging = state in GOKU_STATES | HELD_STATES and reading.label != detection.ABSENT
        if judging:
            self.values["goku"].setText(reading.label)
            self.values["confidence"].setText(f"{reading.confidence:.0%}")
            self.values["colour"].setText(
                f"blue {reading.blue:.0%}, dark {reading.dark:.0%}, red {reading.red:.0%}")
            left, top, right, bottom = detection.GOKU_BOX
            self.zoom.show_image(frame[top:bottom, left:right].copy())
        if time.monotonic() - self.last_shown > 0.2:
            self.last_shown = time.monotonic()
            self.preview.show_image(annotate(frame, reading, self._afk_point()))

    def _show_found(self, data):
        self.found, self.afk_text = data, "starting"
        doubtful = bool(data["reason"])
        self.found_page.setObjectName("check" if doubtful else "shiny")
        self.found_page.setStyleSheet(STYLE)
        self.banner.setText("CHECK THIS GOKU" if doubtful else "⭐ SHINY FOUND ⭐")
        self.found_picture.show_image(data["picture"])
        self._refresh_found()
        self.pages.setCurrentIndex(1)
        if self.isMinimized():
            self.showNormal()
        QApplication.alert(self)
        QApplication.beep()

    def _refresh_found(self):
        if not self.found:
            return
        data = self.found
        lines = [f"Confidence {data['confidence']:.0%}   |   Encounter {data['encounter']}   |   "
                 f"Session time {format_time(data['runtime'])}",
                 f"Discord: {self.discord_text}   |   Keep-alive: {self.afk_text}",
                 "The macro will not press YES, NO or anything else. Goku is yours to handle."]
        if data["reason"]:
            lines.insert(0, f"Not sure about this one: {data['reason']}")
        if self.simulated:
            lines.insert(0, "SIMULATION - this is not a real encounter")
        self.found_text.setText("\n".join(lines))

    # --- Discord tab
    def _on_discord(self, text):
        self.discord_text = text
        self.discord_status.setText(text)
        self._refresh_found()

    def _save_webhook(self):
        url = self.url.text().strip()
        if not discord_webhook.valid(url):
            self.discord_status.setText("That is not a Discord webhook URL")
            return
        discord_webhook.save_url(url)
        self.url.clear()
        self.discord_status.setText("Webhook saved")

    def _forget_webhook(self):
        discord_webhook.save_url("")
        self.discord_status.setText("No webhook saved yet")

    def _save_user_id(self):
        user_id = self.user_id.text().strip()
        if user_id and not discord_webhook.valid_id(user_id):
            self.discord_status.setText("That is not a user ID: it is a number of 17 to 20 digits")
            return False
        if user_id != self.cfg.discord_id:
            self._set("discord_id", user_id)
            self.discord_status.setText("User ID saved" if user_id else "User ID removed")
        return True

    def _test_webhook(self):
        if not self._save_user_id():
            return
        self.discord_status.setText("sending...")

        def work():
            _, status, _ = discord_webhook.post(discord_webhook.load_url(),
                                                "Animon Shiny Hunter: test message",
                                                ping=self.cfg.discord_id)
            self.bridge.discord.emit(status)
        threading.Thread(target=work, daemon=True).start()

    # --- settings
    def _set(self, name, value):
        setattr(self.cfg, name, value)
        self.cfg.save()

    def _afk_point(self):
        return round(self.cfg.afk_x * REF_W), round(self.cfg.afk_y * REF_H)

    def _afk_changed(self, *_):
        x, y = self.afk_x.value() / 100, self.afk_y.value() / 100
        if (x, y) != (self.cfg.afk_x, self.cfg.afk_y):
            self.cfg.afk_button = ""             # the proof belongs to the old point
        self.cfg.afk_enabled = self.afk_on.isChecked()
        self.cfg.afk_interval, self.cfg.afk_x, self.cfg.afk_y = self.afk_every.value(), x, y
        self.cfg.save()
        self._refresh_afk()

    def _reset_proof(self):
        self.cfg.afk_button = ""
        self.cfg.save()
        self._refresh_afk()

    def _refresh_afk(self):
        manager = AfkManager(None, self.cfg)
        text = manager.status()
        if manager.needs_proof:
            text = "will be proven in the next normal encounter; until then only the pointer moves"
        self.afk_status.setText(text)

    def _pick_point(self, x, y):
        if self.pick.isChecked():
            self.pick.setChecked(False)
            self.afk_x.setValue(x * 100)
            self.afk_y.setValue(y * 100)

    # --- test tab
    def _test_picture(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a screenshot or a picture of Goku",
                                              str(ROOT / "assets" / "references"),
                                              "Pictures (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.check_picture(path)

    def check_picture(self, path):
        try:
            frame = vision.load_picture(path)
        except (ValueError, OSError) as error:
            self.test_result.setPlainText(f"Cannot read it: {error}")
            return
        self._report(frame, path)

    def _test_capture(self):
        try:
            game = RobloxGame()
            game.attach()
            self._report(game.frame())
        except WindowLost as error:
            self.test_result.setPlainText(str(error))

    def _report(self, frame, path=None):
        reading = detection.read_goku(frame, self.cfg.confidence)
        line = vision.read_dialogue(frame)
        lines = []
        if path and reading.label == detection.ABSENT and not line.open:
            raw = vision.read_picture(path)
            if raw.shape[1] < 1000:             # a close-up, not a game screenshot
                reading, frame = detection.read_portrait(raw, self.cfg.confidence), raw
                lines.append("Close-up picture: judged by its colours only")
        marks = vision.Landmarks(ROOT / "assets")
        if frame.shape[:2] == (REF_H, REF_W):
            buttons = vision.find_buttons(frame)
            lines += [f"Dialogue: {line.text or ('still typing' if line.open else 'none')}",
                      f"YES / NO: {f'YES at {buttons.yes}, NO at {buttons.no}' if buttons else 'not shown'}",
                      f"At spawn: {'yes' if marks.at_spawn(frame) else 'no'}"]
            frame = annotate(frame, reading, self._afk_point())
        lines.insert(0, f"Goku: {reading.label}   confidence {reading.confidence:.0%}   "
                        f"(blue {reading.blue:.0%}, dark {reading.dark:.0%}, red {reading.red:.0%})")
        self.preview.show_image(frame)
        self.test_result.setPlainText("\n".join(lines))

    def closeEvent(self, event):
        if self.hunter:
            self.hunter.stop()
            self.thread.join(2)
        for worker, thread in ((self.farmer, self.farm_thread), (self.beam, self.beam_thread)):
            if worker:                       # lets a held W key go before the window closes
                worker.stop()
                thread.join(2)
        self.notifier.close()
        self.timer.stop()
        event.accept()


class _SilentNotifier:
    """Stands in for Discord during a simulation."""

    def __init__(self, bridge):
        self.bridge = bridge

    def notify(self, key, content, details=None, image=None, ping="", routine=False):
        self.bridge.discord.emit("simulation, nothing sent")
