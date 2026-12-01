"""Utter's windows, in Qt: the listening pill at the bottom of the screen, the tray icon, and the History / Settings window.

The pill takes one line per update from the engine (any thread; it is queued to the UI thread): "S" shows it (fade in),
"P" swaps the bars for a loader (waiting for the final text), "R" shows the loader with "Reconnecting…", "A" returns
to the bars, "H" hides it (fade out), "L <0..1>" is the mic level (drives the bars), "M <text>" shows a notice for a
moment, "W <page>" opens the window on history or settings. The animation timer only runs while it is visible.
It never takes focus, or the pasted text would land in the pill instead of the app you are dictating into.
"""
import json, math, os, sys, threading, time, urllib.error, urllib.request

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QFontMetrics, QGuiApplication,
                           QIcon, QPainter, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QPushButton, QScrollArea, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import VERSION, core, plat

REPO = "arunkukrety/utter"
MAC = sys.platform == "darwin"
# developer build: run from source, UTTER_DEV=1, or developer mode turned on in Settings (click the version 7 times)
DEV = not getattr(sys, "frozen", False) or os.environ.get("UTTER_DEV") == "1"
BARS = 5
MESSAGE_S = 2.5  # how long a notice like "Didn't catch that" stays up
IN_MS, OUT_MS = 220, 180
SLIDE_PX = 18  # how far it rises while fading in
BOTTOM_GAP = 40
PAD_X, PAD_Y, METER_W, METER_H, GAP = 12, 8, 46, 22, 10
CONFIG, DATA = plat.CONFIG, plat.DATA
HISTORY = os.path.join(DATA, "history.jsonl")
HISTORY_SHOWN = 200
KEY_FILE = os.path.join(CONFIG, "server.token")  # the Utter key
SETTINGS = os.path.join(CONFIG, "settings.json")


def ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


# ---- the pill -------------------------------------------------------------------------------------------------------
RED, AMBER, GREY, WHITE = QColor(240, 69, 69), QColor(251, 191, 36), QColor(161, 161, 171), QColor(244, 244, 245)
PILL_BG = QColor(24, 24, 27, 238)
INDICATOR = {"listen": METER_W, "wait": 26, "message": 10, "reconnect": 10}  # width of what sits left of the text


def wave_dots(p: QPainter, x: float, cy: float, since: float) -> None:
    """Three dots rising one after another: the 'working on it' sign in both pills."""
    for i in range(3):
        lift = max(0.0, math.sin(since * 6.0 - i * 0.7))
        p.setBrush(QColor(245, 245, 245, int(255 * (0.45 + 0.55 * lift))))
        p.drawEllipse(QPointF(x + 4 + i * 9, cy - 4 * lift + 1), 2.6, 2.6)


class Pill(QWidget):
    line = Signal(str)

    def __init__(self, open_window) -> None:
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        if sys.platform.startswith("linux"):
            flags |= Qt.X11BypassWindowManagerHint  # override-redirect: GNOME places it where asked, never focuses it
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.open_window = open_window
        self.font_ = QFont()
        self.font_.setPixelSize(13)
        self.note = ""
        self.history, self.bars = [], [0.0] * BARS
        self.start, self.closing, self.processing, self.message = 0.0, None, None, False
        self.reconnecting = False
        self.timer = QTimer(self, interval=16, timeout=self.tick)  # ~60 fps, only while visible
        self.message_timer = QTimer(self, singleShot=True, timeout=self.end_message)
        self.line.connect(self.handle)  # emitted from the engine's thread, run on this one

    def visible(self) -> bool:
        return self.timer.isActive()

    def mode(self) -> str:
        if self.message:
            return "message"
        if self.reconnecting:
            return "reconnect"
        return "wait" if self.processing is not None else "listen"

    def fit(self) -> None:
        text = (8 + QFontMetrics(self.font_).horizontalAdvance(self.note)) if self.note else 0
        self.resize(PAD_X * 2 + INDICATOR[self.mode()] + text, METER_H + PAD_Y * 2)

    def place(self, offset: float) -> None:
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.x() + (area.width() - self.width()) // 2,
                  int(area.y() + area.height() - self.height() - BOTTOM_GAP + offset))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(PILL_BG)
        r = self.height() / 2
        p.drawRoundedRect(QRectF(self.rect()), r, r)
        p.translate(PAD_X, PAD_Y)
        cy = METER_H / 2
        mode = self.mode()
        if mode == "message":  # a short notice ("Didn't catch that"): a calm grey dot, the text right beside it
            self.dot(p, GREY)
        elif mode == "reconnect":  # connection lost: an amber dot breathing while it is rebuilt
            amber = QColor(AMBER)
            amber.setAlpha(int(255 * (0.55 + 0.45 * math.sin(time.monotonic() * 4))))
            self.dot(p, amber)
        elif mode == "wait":  # stopped listening, waiting for the final text: only the three rising dots
            wave_dots(p, 0, cy, time.monotonic() - self.processing)
        else:
            self.dot(p, RED)  # steady red recording dot, as in the logo
            # level bars: the middle bar is your voice right now, the outer ones a moment ago, so speech ripples
            # outward and silence lies flat. Nothing here moves unless the mic hears something.
            p.setBrush(QColor(245, 245, 245, 235))
            for i, h in enumerate(self.bars):
                height = 4 + 16 * h
                p.drawRoundedRect(QRectF(18 + i * 6, cy - height / 2, 3, height), 1.5, 1.5)
        if self.note:
            p.setPen(WHITE)
            p.setFont(self.font_)
            p.drawText(QRectF(INDICATOR[mode] + 8, 0, self.width(), METER_H), Qt.AlignVCenter | Qt.AlignLeft, self.note)

    @staticmethod
    def dot(p: QPainter, color: QColor) -> None:
        p.setBrush(color)
        p.drawEllipse(QPointF(5, METER_H / 2), 4.5, 4.5)

    def tick(self) -> None:
        now = time.monotonic()
        for i in range(BARS):
            age = abs(i - BARS // 2)  # 0 for the middle bar, 1 and 2 for the outer pairs
            goal = self.history[-1 - age] if len(self.history) > age else 0.0
            self.bars[i] += (goal - self.bars[i]) * 0.65  # ease toward it so 25 updates/s look smooth
        if self.closing is None:
            t = min(1.0, (now - self.start) * 1000 / IN_MS)
            self.setWindowOpacity(ease_out(t))
            self.place(SLIDE_PX * (1 - ease_out(t)))
        else:
            t = min(1.0, (now - self.closing) * 1000 / OUT_MS)
            self.setWindowOpacity(1 - t)
            self.place(SLIDE_PX * 0.5 * t)
            if t >= 1.0:
                self.hide()
                self.timer.stop()
                return
        self.update()

    def show_pill(self) -> None:
        self.history, self.bars = [], [0.0] * BARS
        self.start, self.closing, self.processing, self.message = time.monotonic(), None, None, False
        self.reconnecting = False
        self.note = ""
        self.fit()
        self.setWindowOpacity(0)
        self.place(SLIDE_PX)
        self.show()
        self.timer.start()

    def end_message(self) -> None:
        if self.message:  # still showing the notice (no new dictation started meanwhile)
            self.handle("H")

    def set_note(self, text: str) -> None:
        self.note = text
        self.fit()

    def handle(self, line: str) -> None:
        if line == "S":
            self.show_pill()
        elif line.startswith("W "):  # open the window on a page: history or settings
            self.open_window(line[2:] or "history")
        elif line.startswith("M "):  # a notice: shown for MESSAGE_S seconds, then the pill fades out by itself
            if not self.visible() or self.closing is not None:
                self.show_pill()  # the pill may already be gone (live mode hides it on the stop press)
            self.processing, self.message, self.reconnecting = None, True, False
            self.set_note(line[2:])
            self.message_timer.start(int(MESSAGE_S * 1000))
        elif line == "R":  # connection lost: amber dot plus "Reconnecting…" while it is rebuilt
            if self.visible() and self.closing is None:
                self.processing, self.reconnecting = time.monotonic(), True
                self.set_note("Reconnecting…")
        elif line == "A":  # reconnected: back to the listening bars
            self.processing, self.reconnecting = None, False
            self.set_note("")
        elif line == "P":  # stopped listening, waiting for the final text
            if self.visible() and self.closing is None:
                self.processing = time.monotonic()
                self.fit()
        elif line == "H":
            if self.visible() and self.closing is None:
                self.closing = time.monotonic()
        elif line.startswith("L "):
            try:
                self.history = (self.history + [max(0.0, min(1.0, float(line[2:])))])[-BARS:]
            except ValueError:
                pass


# ---- the meeting pill -----------------------------------------------------------------------------------------------
EDGE = 2  # room for the border's antialiasing
BUTTON = 26  # the pause and stop buttons
MINI = 22  # the minimize button
WAVE = 18  # bars in the meeting pill's waveform
VIOLET = QColor("#a78bfa")


class MeetingPill(QWidget):
    """Shown for the whole of a meeting recording, just above where the dictation pill appears, in the same look: a
    pulsing red dot and the clock, a waveform of the meeting's sound (white bars when you talk, violet when the others
    do; flat in silence), a pause button, a red stop button and a small minimize arrow. Paused, the dot turns into an
    amber pause sign, the clock stops and the waveform greys; after the stop it shrinks to three rippling dots beside
    "Writing notes…". It rises and fades in, and sinks and fades out."""
    state = Signal(str)  # "rec", "paused", "resumed", "writing", "done": from the meeting's thread, run on this one

    def __init__(self) -> None:
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        if sys.platform.startswith("linux"):
            flags |= Qt.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.font_ = QFont()
        self.font_.setPixelSize(13)
        self.font_.setWeight(QFont.Medium)
        # set by the tray: pause/resume, stop (and write the notes), the live levels, and a hook its icon follows
        self.on_pause = self.on_stop = lambda: None
        self.hidden = False  # minimized to the tray for this meeting, or the pill is turned off in Settings
        self.on_change = lambda state: None
        self.levels = {"you": 0.0, "others": 0.0}
        self.mode, self.hover = "rec", None
        self.shown_at, self.closing, self.changed = 0.0, None, 0.0
        self.started, self.paused_at, self.paused_for = 0.0, None, 0.0
        self.wave = [(0.0, False)] * WAVE  # (height, the others talking), oldest first
        self.smooth = {"you": 0.0, "others": 0.0}
        self.next_bar = 0.0
        self.timer = QTimer(self, interval=16, timeout=self.tick)  # ~60 fps, only while shown
        self.state.connect(self.on_state)
        metrics = QFontMetrics(self.font_)
        self.clock_w = {False: metrics.horizontalAdvance("00:00"), True: metrics.horizontalAdvance("0:00:00")}
        self.time_w = self.clock_w[False]  # room for the clock; grows once a meeting passes an hour
        self.height_ = EDGE * 2 + METER_H + PAD_Y * 2
        self.writing = (EDGE * 2 + PAD_X * 2 + 26 + 8 + metrics.horizontalAdvance("Writing notes…") + 2, self.height_)
        self.resize(*self.full())

    def full(self) -> tuple:
        """The pill's size while recording or paused: dot, clock, waveform and the three buttons."""
        return (EDGE * 2 + PAD_X + 10 + 8 + self.time_w + 12 + WAVE * 5 - 2 + 14
                + BUTTON * 2 + 6 + 6 + MINI + PAD_X - 6, self.height_)

    def fit_clock(self) -> None:
        w = self.clock_w[len(self.clock()) > 5]
        if w != self.time_w:
            self.time_w = w
            self.resize(*self.full())

    # ---- state ----
    def on_state(self, state: str) -> None:
        now = time.monotonic()
        if state == "rec":
            self.mode, self.closing = "rec", None
            self.started, self.paused_at, self.paused_for = now, None, 0.0
            self.wave = [(0.0, False)] * WAVE
            self.time_w = self.clock_w[False]
            self.resize(*self.full())
            self.hidden = read_settings().get("meeting_pill") is False
            if not self.hidden:
                self.appear()
        elif state == "paused":
            self.mode, self.paused_at = "paused", now
        elif state in ("resumed", "writing"):
            if self.paused_at is not None:
                self.paused_for += now - self.paused_at
            self.mode, self.paused_at = ("rec" if state == "resumed" else "writing"), None
            if state == "writing":  # nothing to press any more: shrink to the dots and the words
                self.hover = None
                self.setCursor(Qt.ArrowCursor)
                self.resize(*self.writing)
        else:  # done: sink and fade out
            self.closing = now
            self.hidden = False
        self.changed = now
        self.on_change(state)
        self.tick()

    def appear(self) -> None:
        self.shown_at, self.closing = time.monotonic(), None
        self.setWindowOpacity(0)
        self.show()
        self.timer.start()

    def minimize(self) -> None:
        """Hide to the tray for the rest of this meeting: it sinks and fades out like at the end."""
        self.hidden, self.closing = True, time.monotonic()

    def restore(self) -> None:
        if self.hidden and self.mode != "done":
            self.hidden = False
            self.appear()

    def clock(self) -> str:
        s = int((self.paused_at or time.monotonic()) - self.started - self.paused_for)
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"

    # ---- buttons ----
    def buttons(self) -> dict:
        box = QRectF(self.rect()).adjusted(EDGE, EDGE, -EDGE, -EDGE)
        cy, right = box.center().y(), box.right() - PAD_X + 6
        mini = QRectF(right - MINI, cy - MINI / 2, MINI, MINI)
        stop = QRectF(mini.x() - 6 - BUTTON, cy - BUTTON / 2, BUTTON, BUTTON)
        return {"min": mini, "stop": stop, "pause": QRectF(stop.x() - 6 - BUTTON, cy - BUTTON / 2, BUTTON, BUTTON)}

    def hit(self, pos):
        if self.mode == "writing" or self.closing is not None:
            return None
        return next((name for name, r in self.buttons().items() if r.adjusted(-2, -2, 2, 2).contains(pos)), None)

    def mouseMoveEvent(self, event) -> None:
        self.hover = self.hit(event.position())
        self.setCursor(Qt.PointingHandCursor if self.hover else Qt.ArrowCursor)

    def leaveEvent(self, _event) -> None:
        self.hover = None

    def mousePressEvent(self, event) -> None:
        name = self.hit(event.position())
        if name == "pause":
            self.on_pause()
        elif name == "stop":
            self.on_stop()
        elif name == "min":
            self.minimize()
            self.on_change("hidden")

    # ---- motion ----
    def place(self, offset: float) -> None:
        area = QGuiApplication.primaryScreen().availableGeometry()
        dictation_pill = METER_H + PAD_Y * 2
        self.move(area.x() + (area.width() - self.width()) // 2,
                  int(area.y() + area.height() - BOTTOM_GAP - dictation_pill - 10 - self.height() + EDGE + offset))

    def tick(self) -> None:
        now = time.monotonic()
        for track, level in self.levels.items():  # ease toward the live level so 20 updates/s look smooth
            self.smooth[track] += ((level if self.mode == "rec" else 0.0) - self.smooth[track]) * 0.35
        if now >= self.next_bar:  # a new bar 20 times a second; the louder side decides its colour
            self.next_bar = now + 0.05
            you, others = self.smooth["you"], self.smooth["others"]
            self.wave = self.wave[1:] + [(max(you, others), others > you)]
        if self.mode in ("rec", "paused"):
            self.fit_clock()  # widens once, the moment the clock reaches an hour
        if self.closing is None:
            t = min(1.0, (now - self.shown_at) * 1000 / IN_MS)
            self.setWindowOpacity(ease_out(t))
            self.place(SLIDE_PX * (1 - ease_out(t)))
        else:
            t = min(1.0, (now - self.closing) * 1000 / OUT_MS)
            self.setWindowOpacity(1 - t)
            self.place(SLIDE_PX * 0.5 * t)
            if t >= 1.0:
                self.timer.stop()
                self.hide()
                return
        self.update()

    # ---- drawing ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        now = time.monotonic()
        box = QRectF(self.rect()).adjusted(EDGE, EDGE, -EDGE, -EDGE)
        r = box.height() / 2
        edge = QColor(VIOLET)
        edge.setAlpha(45 if self.mode == "paused" else 110)  # the violet edge says "meeting", not dictation
        p.setPen(QPen(edge, 1.2))
        p.setBrush(QColor(24, 24, 27, 242))
        p.drawRoundedRect(box, r, r)
        p.setPen(Qt.NoPen)
        x, cy = box.x() + PAD_X, box.center().y()
        fade = min(1.0, 0.3 + (now - self.changed) * 4)  # new text fades in on a change
        p.setFont(self.font_)
        if self.mode == "writing":
            wave_dots(p, x - 2, cy, now - self.changed)
            p.setPen(QColor(244, 244, 245, int(255 * fade)))
            p.drawText(QRectF(x + 26 + 6, box.y(), box.width(), box.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       "Writing notes…")
            return
        if self.mode == "paused":  # an amber pause sign where the dot was
            p.setBrush(AMBER)
            for dx in (1.5, 6):
                p.drawRoundedRect(QRectF(x + dx, cy - 5, 2.6, 10), 1.2, 1.2)
        else:
            p.setBrush(QColor(240, 69, 69, int(255 * (0.6 + 0.4 * math.sin(now * 3)))))
            p.drawEllipse(QPointF(x + 5, cy), 4.5, 4.5)
        p.setPen(QColor(244, 244, 245, int(255 * fade)) if self.mode == "rec" else QColor(161, 161, 171))
        p.drawText(QRectF(x + 18, box.y(), self.time_w + 4, box.height()), Qt.AlignVCenter | Qt.AlignLeft, self.clock())
        p.setPen(Qt.NoPen)
        wx = x + 18 + self.time_w + 12
        for i, (h, theirs) in enumerate(self.wave):  # newest on the right, older bars fading to the left
            c = QColor(113, 113, 122) if self.mode == "paused" else QColor(VIOLET if theirs else WHITE)
            c.setAlpha(80 + int(175 * i / (WAVE - 1)))
            height = 3 + 17 * (h if self.mode == "rec" else min(h, 0.15))
            p.setBrush(c)
            p.drawRoundedRect(QRectF(wx + i * 5, cy - height / 2, 3, height), 1.5, 1.5)
        b = self.buttons()
        # pause / resume: a quiet round button
        c = b["pause"].center()
        p.setBrush(QColor(255, 255, 255, 50 if self.hover == "pause" else 26))
        p.drawEllipse(b["pause"])
        p.setBrush(WHITE)
        if self.mode == "paused":
            p.drawPolygon([QPointF(c.x() - 3, c.y() - 5), QPointF(c.x() + 5, c.y()), QPointF(c.x() - 3, c.y() + 5)])
        else:
            for dx in (-3.5, 1):
                p.drawRoundedRect(QRectF(c.x() + dx, c.y() - 5, 2.5, 10), 1, 1)
        # stop: red, so it is never mistaken for the others
        c = b["stop"].center()
        p.setBrush(QColor(239, 68, 68, 95 if self.hover == "stop" else 60))
        p.drawEllipse(b["stop"])
        p.setBrush(QColor(254, 202, 202))
        p.drawRoundedRect(QRectF(c.x() - 4.5, c.y() - 4.5, 9, 9), 2, 2)
        # minimize: just an arrow pointing down, a circle only under the pointer
        c = b["min"].center()
        if self.hover == "min":
            p.setBrush(QColor(255, 255, 255, 36))
            p.drawEllipse(b["min"])
        p.setPen(QPen(QColor(161, 161, 171) if self.hover != "min" else WHITE, 1.8, Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline([QPointF(c.x() - 4, c.y() - 2), QPointF(c.x(), c.y() + 2), QPointF(c.x() + 4, c.y() - 2)])


# ---- the interpreter's subtitles ------------------------------------------------------------------------------------
class Subtitles(QWidget):
    """What the interpreter heard, near the bottom of the screen: their words in their language (small, grey) with the
    English under it (large, white); your own lines smaller, in violet. The last two lines stay; the bar fades out
    after a quiet spell and never takes a click (the pointer goes through it)."""
    line = Signal(str, str, str, bool)  # lane, what was heard, the English ("" if already English), still being said
    STAY_S, FADE_S, KEEP = 8.0, 0.6, 2

    def __init__(self) -> None:
        flags = (Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
                 | Qt.WindowTransparentForInput)
        if sys.platform.startswith("linux"):
            flags |= Qt.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.small, self.big = QFont(), QFont()
        self.small.setPixelSize(13)
        self.big.setPixelSize(18)
        self.entries, self.last = [], 0.0
        self.timer = QTimer(self, interval=33, timeout=self.tick)
        self.line.connect(self.add)

    def rows(self, e) -> list:
        """[(font, colour, text)] for one entry."""
        lane, heard, english, _draft = e
        if lane == "me":
            return [(self.small, QColor("#c4b5fd"), "You: " + (english or heard))]
        if english:
            return [(self.small, QColor(161, 161, 171), heard), (self.big, QColor("#f4f4f5"), english)]
        return [(self.big, QColor("#f4f4f5"), heard)]

    def add(self, lane: str, heard: str, english: str, draft: bool) -> None:
        # a lane's draft is replaced by its next draft or by the sentence's final words, which then stay
        self.entries = [e for e in self.entries if not (e[0] == lane and e[3])]
        if heard:
            self.entries = (self.entries + [(lane, heard, english, draft)])[-self.KEEP:]
        if not self.entries:
            return self.clear()
        self.last = time.monotonic()
        area = QGuiApplication.primaryScreen().availableGeometry()
        w = min(820, int(area.width() * 0.7))
        h = 24 + sum(QFontMetrics(f).boundingRect(0, 0, w - 40, 2000, Qt.TextWordWrap, t).height() + 4
                     for e in self.entries for f, _c, t in self.rows(e)) + 8 * (len(self.entries) - 1)
        self.resize(w, h)
        self.move(area.x() + (area.width() - w) // 2, area.y() + area.height() - BOTTOM_GAP - 110 - h)
        self.setWindowOpacity(1.0)
        self.show()
        self.timer.start()
        self.update()

    def tick(self) -> None:
        quiet = time.monotonic() - self.last - self.STAY_S
        if quiet > 0:
            self.setWindowOpacity(max(0.0, 1 - quiet / self.FADE_S))
            if quiet >= self.FADE_S:
                self.timer.stop()
                self.hide()
                self.entries = []

    def clear(self) -> None:
        self.timer.stop()
        self.hide()
        self.entries = []

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(24, 24, 27, 225))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        y = 12
        for i, e in enumerate(self.entries):
            if i:
                y += 8
            for font, colour, text in self.rows(e):
                p.setFont(font)
                p.setPen(colour)
                r = QFontMetrics(font).boundingRect(0, 0, self.width() - 40, 2000, Qt.TextWordWrap, text)
                p.drawText(QRectF(20, y, self.width() - 40, r.height()), Qt.TextWordWrap | Qt.AlignHCenter, text)
                y += r.height() + 4


# ---- settings and keys on disk --------------------------------------------------------------------------------------
def read_settings() -> dict:
    try:
        with open(SETTINGS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_private(path: str, text: str) -> None:
    """Atomic write, readable by you only."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)


def update_settings(**values) -> None:
    cfg = read_settings()
    for k, v in values.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    write_private(SETTINGS, json.dumps(cfg))  # read at the start of each dictation


def read_history() -> list:
    entries = []
    try:
        with open(HISTORY, encoding="utf-8") as f:
            for line in f:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return entries[-HISTORY_SHOWN:][::-1]  # newest first


# ---- the window: look ----------------------------------------------------------------------------------------------
# One quiet look for History and Settings, light or dark to match the system, with the violet of the meeting pill as
# the only accent. Colours live here; the widgets below only name roles.
THEMES = {
    "light": dict(bg="#fafafa", card="#ffffff", line="#e7e7ea", text="#18181b", sub="#71717a", faint="#a1a1aa",
                  hover="#f1f1f3", accent="#7c3aed", on_accent="#ffffff", field="#ffffff", knob="#ffffff",
                  off="#d4d4d8", warn="#fff7e6", warn_text="#8a5a00"),
    "dark": dict(bg="#161618", card="#1f1f22", line="#2c2c30", text="#f4f4f5", sub="#a1a1aa", faint="#71717a",
                 hover="#29292d", accent="#a78bfa", on_accent="#161618", field="#18181b", knob="#f4f4f5",
                 off="#3f3f46", warn="#2d2412", warn_text="#f5c76a"),
}
T = dict(THEMES["light"])  # the colours in use, swapped in place when the system switches


def is_dark() -> bool:
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme != Qt.ColorScheme.Unknown:
            return scheme == Qt.ColorScheme.Dark
    except AttributeError:  # Qt before 6.5
        pass
    return QGuiApplication.palette().window().color().lightness() < 128


def chevron(color: str) -> str:
    """A small down arrow for the drop-downs, as a file the stylesheet can point at."""
    import tempfile
    path = os.path.join(tempfile.gettempdir(), f"utter-chevron-{color.lstrip('#')}.svg")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="6" viewBox="0 0 10 6"><path d="M1 1l4 4 '
                    f'4-4" fill="none" stroke="{color}" stroke-width="1.6" stroke-linecap="round" '
                    'stroke-linejoin="round"/></svg>')
    return path.replace("\\", "/")


def stylesheet() -> str:
    c = T
    return f"""
    #root {{ background: {c['bg']}; }}
    #root QWidget {{ color: {c['text']}; font-size: 13px; }}
    #root QScrollArea, #root QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
    #root QLabel[role="brand"] {{ font-size: 15px; font-weight: 600; }}
    #root QLabel[role="sub"] {{ color: {c['sub']}; font-size: 12px; }}
    #root QLabel[role="faint"] {{ color: {c['faint']}; font-size: 12px; }}
    #root QLabel[role="section"] {{ color: {c['sub']}; font-size: 11px; font-weight: 600; letter-spacing: 0.4px; }}
    #root QLabel[role="empty"] {{ font-size: 16px; font-weight: 600; }}
    #root QLabel[role="keycap"] {{ background: {c['hover']}; border: 1px solid {c['line']}; border-radius: 6px;
                             padding: 2px 8px; font-weight: 600; font-size: 12px; }}
    #root QLabel[role="keycap-big"] {{ background: {c['card']}; border: 1px solid {c['line']}; border-bottom-width: 3px;
                                 border-radius: 10px; padding: 8px 16px; font-weight: 600; font-size: 18px; }}
    #root #card {{ background: {c['card']}; border: 1px solid {c['line']}; border-radius: 12px; }}
    #root #divider {{ background: {c['line']}; border: none; }}
    #root #banner {{ background: {c['warn']}; border-radius: 10px; }}
    #root #banner QLabel {{ color: {c['warn_text']}; }}
    #root #tabs {{ background: {c['hover']}; border-radius: 9px; }}
    #root QPushButton {{ background: {c['card']}; border: 1px solid {c['line']}; border-radius: 8px; padding: 5px 12px; }}
    #root QPushButton:hover {{ background: {c['hover']}; }}
    #root QPushButton:disabled {{ color: {c['faint']}; }}
    #root QPushButton[kind="primary"] {{ background: {c['accent']}; color: {c['on_accent']}; border: none; font-weight: 600; }}
    #root QPushButton[kind="primary"]:hover {{ background: {c['accent']}; }}
    #root QPushButton[kind="ghost"] {{ background: transparent; border: none; color: {c['sub']}; padding: 4px 8px; }}
    #root QPushButton[kind="ghost"]:hover {{ background: {c['hover']}; color: {c['text']}; }}
    #root QPushButton[kind="tab"] {{ background: transparent; border: none; border-radius: 7px; padding: 5px 16px;
                              color: {c['sub']}; font-weight: 500; }}
    #root QPushButton[kind="tab"]:checked {{ background: {c['card']}; color: {c['text']}; }}
    #root QLineEdit, #root QComboBox {{ background: {c['field']}; border: 1px solid {c['line']}; border-radius: 8px;
                           padding: 5px 10px; selection-background-color: {c['accent']};
                           selection-color: {c['on_accent']}; }}
    #root QLineEdit:focus, #root QComboBox:focus {{ border-color: {c['accent']}; }}
    #root QComboBox {{ padding-right: 26px; }}
    #root QComboBox::drop-down {{ border: none; width: 24px; }}
    #root QComboBox::down-arrow {{ image: url({chevron(c['sub'])}); width: 10px; height: 6px; }}
    #root QComboBox QAbstractItemView {{ background: {c['card']}; border: 1px solid {c['line']}; outline: 0; padding: 4px;
                                   selection-background-color: {c['hover']}; selection-color: {c['text']}; }}
    #root QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    #root QScrollBar::handle:vertical {{ background: {c['line']}; border-radius: 3px; min-height: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
    QToolTip {{ background: {c['card']}; color: {c['text']}; border: 1px solid {c['line']}; padding: 4px 6px; }}
    """


class Toggle(QPushButton):
    """An on/off switch in place of a checkbox: a rounded track with a knob, violet when on."""

    def __init__(self, on: bool, on_change) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setChecked(on)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(38, 22)
        self.setStyleSheet("border: none; background: transparent; padding: 0;")
        self.toggled.connect(on_change)
        self.toggled.connect(lambda _on: self.update())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T["accent"] if self.isChecked() else T["off"]))
        p.drawRoundedRect(QRectF(0, 0, 38, 22), 11, 11)
        p.setBrush(QColor(T["knob"]))
        p.drawEllipse(QPointF(27 if self.isChecked() else 11, 11), 8, 8)


def label(text: str, role: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if role:
        w.setProperty("role", role)
    w.setWordWrap(wrap)
    return w


def button(text: str, kind: str = "", on_click=None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    b.setCursor(Qt.PointingHandCursor)
    if on_click:
        b.clicked.connect(lambda _c=False: on_click())
    return b


def divider() -> QFrame:
    line = QFrame(objectName="divider")
    line.setFixedHeight(1)
    return line


class Row(QWidget):
    """One setting: its name and a short line under it on the left, the control on the right."""

    def __init__(self, name: str, sub: str = "", *controls) -> None:
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 12, 16, 12)
        h.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.name = label(name)
        self.sub = label(sub, "sub", wrap=True)
        self.sub.setVisible(bool(sub))
        col.addWidget(self.name)
        col.addWidget(self.sub)
        h.addLayout(col, 1)
        for c in controls:
            h.addWidget(c, 0, Qt.AlignVCenter)

    def say(self, text: str) -> None:
        self.sub.setText(text)
        self.sub.setVisible(bool(text))


def card(*rows: QWidget) -> QFrame:
    """Rows in a rounded box, a hairline between each two that are showing."""
    box = QFrame(objectName="card")
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    lines = []
    for i, r in enumerate(rows):
        if i:
            line = divider()
            v.addWidget(line)
            lines.append((line, r))
        v.addWidget(r)

    def relayout() -> None:  # a hidden row takes its line with it
        for line, r in lines:
            line.setVisible(not r.isHidden())

    box.relayout = relayout
    relayout()
    return box


def section(title_text: str) -> QLabel:
    w = label(title_text.upper(), "section")
    w.setContentsMargins(4, 18, 0, 6)
    return w


def scroll_page(page: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setWidget(page)
    return area


def day_name(ts: float) -> str:
    day = time.localtime(ts)
    today = time.localtime()
    if (day.tm_year, day.tm_yday) == (today.tm_year, today.tm_yday):
        return "Today"
    yesterday = time.localtime(time.time() - 86400)
    if (day.tm_year, day.tm_yday) == (yesterday.tm_year, yesterday.tm_yday):
        return "Yesterday"
    return time.strftime("%a, %d %b" if day.tm_year == today.tm_year else "%d %b %Y", day)


def masked_key() -> str:
    try:
        k = open(KEY_FILE).read().strip()
    except OSError:
        return ""
    return f"{k[:4]}…{k[-4:]}" if len(k) > 8 else "Saved"


def version_tuple(v: str) -> tuple:
    """'1.10.0' -> (1, 10, 0), so versions compare as numbers; anything unparsable counts as oldest."""
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return (0,)


def combo(options, current, on_pick, width: int = 210) -> QComboBox:
    """options: [(label, value)]. on_pick(value) runs when one is chosen."""
    box = QComboBox()
    for text, value in options:
        box.addItem(text, value)
    box.setCurrentIndex(max(0, box.findData(current)))
    box.setFixedWidth(width)
    box.setCursor(Qt.PointingHandCursor)
    box.currentIndexChanged.connect(lambda i: on_pick(box.itemData(i)))
    return box


# ---- the window ----------------------------------------------------------------------------------------------------
QT_KEY_NAMES = {Qt.Key_Space: "space", **{getattr(Qt, f"Key_F{n}"): f"f{n}" for n in range(1, 25)}}
MODIFIER_KEYS = (Qt.Key_Control, Qt.Key_Alt, Qt.Key_Shift, Qt.Key_Meta, Qt.Key_AltGr, Qt.Key_Super_L, Qt.Key_Super_R)


def combo_of(event) -> str:
    """A key press as 'alt+d', '' for a lone modifier, or '?+…' for a key Utter can't bind. Qt calls Cmd "Control"
    and Ctrl "Meta" on macOS."""
    key = event.key()
    if key in MODIFIER_KEYS:
        return ""
    if Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
        name = chr(key).lower()
    else:
        name = QT_KEY_NAMES.get(key, "?")
    m = event.modifiers()
    ctrl, sup = (Qt.MetaModifier, Qt.ControlModifier) if MAC else (Qt.ControlModifier, Qt.MetaModifier)
    mods = [n for n, flag in (("ctrl", ctrl), ("alt", Qt.AltModifier), ("shift", Qt.ShiftModifier), ("super", sup))
            if m & flag]
    return "+".join(mods + [name])


class Window(QWidget):
    """History and Settings, behind two tabs at the top."""
    run_on_ui = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("root")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("Utter")
        self.setWindowIcon(QIcon(plat.resource("data", "utter.svg")))
        self.resize(680, 600)
        self.setMinimumSize(520, 420)
        self.run_on_ui.connect(lambda fn: fn())
        self.capturing = False  # set while the shortcut row waits for the new key

        # header: the name on the left, the two tabs on the right
        header = QHBoxLayout()
        header.setContentsMargins(20, 16, 20, 8)
        logo = QLabel()
        logo.setPixmap(QIcon(plat.resource("data", "utter.svg")).pixmap(22, 22))
        header.addWidget(logo)
        header.addSpacing(6)
        header.addWidget(label("Utter", "brand"))
        header.addStretch(1)
        tabs = QFrame(objectName="tabs")
        tab_row = QHBoxLayout(tabs)
        tab_row.setContentsMargins(3, 3, 3, 3)
        tab_row.setSpacing(2)
        self.tabs = QButtonGroup(self)
        for i, name in enumerate(("History", "Settings")):
            t = button(name, "tab")
            t.setCheckable(True)
            self.tabs.addButton(t, i)
            tab_row.addWidget(t)
        self.tabs.idClicked.connect(self.show_page)
        header.addWidget(tabs)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.history_page())
        self.stack.addWidget(scroll_page(self.settings_page()))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addWidget(self.stack, 1)

        self.restyle()
        try:  # follow the system between light and dark while open
            QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _s: self.restyle())
        except AttributeError:
            pass

    def restyle(self) -> None:
        T.update(THEMES["dark" if is_dark() else "light"])
        self.setStyleSheet(stylesheet())
        self.update()

    def later(self, fn) -> None:
        """From a worker thread: run fn on the UI thread."""
        self.run_on_ui.emit(fn)

    def show_page(self, index: int) -> None:
        self.tabs.button(index).setChecked(True)
        self.stack.setCurrentIndex(index)
        if index == 0:
            self.fill_history()

    def open(self, page: str) -> None:
        self.fill_mics()
        self.show_key_status()
        self.show_page(0 if page == "history" else 1)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()  # keep it for next time

    # -- History --
    def history_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(20, 8, 20, 0)
        v.setSpacing(10)
        self.banner = QFrame(objectName="banner")
        b = QHBoxLayout(self.banner)
        b.setContentsMargins(14, 10, 10, 10)
        b.addWidget(label("Add your Utter key to start dictating.", wrap=True), 1)
        b.addWidget(button("Add key", "primary", lambda: (self.show_page(1), self.edit_key(True))))
        v.addWidget(self.banner)
        self.search = QLineEdit(placeholderText="Search your dictations")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self.fill_history())
        v.addWidget(self.search)
        self.history_area = scroll_page(QWidget())
        v.addWidget(self.history_area, 1)
        return page

    def fill_history(self) -> None:
        query = self.search.text().strip().lower()
        everything = read_history()
        entries = [e for e in everything if query in e.get("text", "").lower()] if query else everything
        self.search.setVisible(bool(everything))
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 4, 20)
        v.setSpacing(0)
        if not entries:
            v.addStretch(1)
            if query:
                v.addWidget(label(f"No dictations match “{self.search.text().strip()}”.", "sub"), 0, Qt.AlignHCenter)
            else:
                shortcut = plat.current_shortcut()
                cap = label(plat.shortcut_label(shortcut) if shortcut else "utter", "keycap-big")
                v.addWidget(cap, 0, Qt.AlignHCenter)
                v.addSpacing(16)
                v.addWidget(label("Press it and start talking", "empty"), 0, Qt.AlignHCenter)
                v.addSpacing(4)
                hint = label("Your words are pasted where you're typing,\ncopied to the clipboard, and kept here.", "sub")
                hint.setAlignment(Qt.AlignHCenter)
                v.addWidget(hint, 0, Qt.AlignHCenter)
            v.addStretch(2)
        day, rows = None, []
        for e in entries + [None]:
            this_day = day_name(e.get("ts", 0)) if e else None
            if rows and this_day != day:  # close off the day before
                v.addWidget(section(day))
                v.addWidget(card(*rows))
                rows = []
            if e is None:
                break
            day = this_day
            rows.append(self.history_row(e))
        if entries:
            v.addStretch(1)
        old = self.history_area.takeWidget()
        if old:
            old.deleteLater()
        self.history_area.setWidget(page)

    @staticmethod
    def history_row(e: dict) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(16, 12, 10, 12)
        h.setSpacing(12)
        text = label(e.get("text", ""), wrap=True)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        h.addWidget(text, 1)
        h.addWidget(label(time.strftime("%H:%M", time.localtime(e.get("ts", 0))), "faint"), 0, Qt.AlignTop)
        copy = button("Copy", "ghost")
        copy.setFixedWidth(64)

        def on_copy() -> None:
            plat.copy(e.get("text", ""))
            copy.setText("Copied")
            QTimer.singleShot(1200, lambda: copy.setText("Copy"))

        copy.clicked.connect(on_copy)
        h.addWidget(copy, 0, Qt.AlignTop)
        return row

    # -- Settings --
    def settings_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(20, 0, 16, 24)
        v.setSpacing(0)
        cfg = read_settings()
        linux = sys.platform.startswith("linux")

        # Account: the key, shown masked; Change opens a field under it
        self.key_row = Row("Utter key", "", button("Change", on_click=lambda: self.edit_key(not self.key_editor.isVisible())))
        self.key_editor = QWidget()
        ke = QHBoxLayout(self.key_editor)
        ke.setContentsMargins(16, 0, 16, 14)
        self.key_entry = QLineEdit(placeholderText="Paste your Utter key", echoMode=QLineEdit.Password)
        ke.addWidget(self.key_entry, 1)
        ke.addWidget(button("Save", "primary", self.save_key))
        self.key_entry.returnPressed.connect(self.save_key)
        self.key_editor.hide()
        box = QFrame(objectName="card")
        kv = QVBoxLayout(box)
        kv.setContentsMargins(0, 0, 0, 0)
        kv.setSpacing(0)
        kv.addWidget(self.key_row)
        kv.addWidget(self.key_editor)
        v.addWidget(section("Account"))
        v.addWidget(box)

        # Dictation
        self.key_label = label("", "keycap")
        self.key_change = button("Change", on_click=self.toggle_capture)
        self.shortcut_row = Row("Shortcut", "Starts and stops a dictation", self.key_label, self.key_change)
        self.show_key()
        needs = plat.HOLD_NOTE.split("Needs", 1)
        hold = Row(f"Hold {plat.HOLD_KEY} to talk",
                   f"Hold {plat.HOLD_KEY} by itself, speak, let go." + (f" Needs{needs[1]}" if len(needs) == 2 else ""),
                   Toggle(cfg.get("hold_to_talk", True) is not False,
                          lambda on: update_settings(hold_to_talk=on)))  # read at each press
        hold.setToolTip(plat.HOLD_NOTE)
        self.mics = QComboBox()
        self.mics.setFixedWidth(210)
        self.mics.setCursor(Qt.PointingHandCursor)
        self.mics.currentIndexChanged.connect(self.on_mic)
        mic = Row("Microphone", "", self.mics)
        multi = cfg.get("language") == "multi"
        script = Row("Write Hindi as", "English words are always written as is.",
                     combo([("Roman: kal meeting hai", "roman"), ("Devanagari: कल meeting है", "devanagari")],
                           "devanagari" if cfg.get("hindi") == "devanagari" else "roman",
                           lambda oid: (update_settings(hindi=oid), core.reload_key())))
        script.setVisible(multi)

        def on_language(oid: str) -> None:
            update_settings(language=oid)
            script.setVisible(oid == "multi")
            dictation.relayout()
            core.reload_key()  # reconnect in the new language before your next dictation

        language = Row("Language", "English + Hindi follows you between the two, mid-sentence.",
                       combo([("English", "en"), ("English + Hindi", "multi")], "multi" if multi else "en", on_language))
        dictation = card(self.shortcut_row, hold, mic, language, script)
        v.addWidget(section("Dictation"))
        v.addWidget(dictation)

        if linux:  # turning other apps down needs PipeWire's per-app volumes; meetings are Linux-only for now
            level = Row("Turn it down to", "",
                        combo([("Mute" if pct == 0 else f"{pct}% of its volume", pct) for pct in (0, 10, 20, 30, 50, 70)],
                              cfg.get("duck_level", core.DUCK_LEVEL), lambda pct: update_settings(duck_level=pct)))

            def on_duck(on: bool) -> None:
                update_settings(duck_media=on)  # read at each press
                level.setVisible(on)
                sound.relayout()

            duck = Row("Lower other audio while I talk", "Music, videos and calls go back to their own volume when you "
                       "stop.", Toggle(cfg.get("duck_media") is not False, on_duck))
            level.setVisible(cfg.get("duck_media") is not False)
            meeting = Row("Show the meeting pill", "Off, a meeting shows only in the tray icon.",
                          Toggle(cfg.get("meeting_pill") is not False,
                                 lambda on: update_settings(meeting_pill=on)))  # read when a meeting starts
            sound = card(duck, level, meeting)
            v.addWidget(section("Sound and meetings"))
            v.addWidget(sound)

        def on_autostart(on: bool) -> None:
            update_settings(autostart=on)
            plat.set_autostart(on)

        start = Row("Start Utter when I log in",
                    "When off, Utter starts the first time you press the shortcut." if linux else "",
                    Toggle(cfg.get("autostart") is not False, on_autostart))
        v.addWidget(section("General"))
        v.addWidget(card(start))

        # About: the version (7 clicks: developer mode) and the update check
        self.dev_box = self.developer_card()
        self.dev_box.setVisible(DEV or bool(cfg.get("developer")))
        check = button("Check for updates")
        about = Row(f"Utter {VERSION}", "", check)
        v.addWidget(section("About"))
        v.addWidget(card(about))
        v.addWidget(self.dev_box)
        v.addStretch(1)
        clicks = {"n": 0}

        def on_version_click(_event) -> None:  # Android-style: 7 clicks on the version turn developer mode on or off
            clicks["n"] += 1
            if clicks["n"] < 7:
                return
            clicks["n"] = 0
            if DEV:
                about.say("This is a developer build: developer mode is always on.")
                return
            on = not read_settings().get("developer")
            update_settings(developer=on or None)
            if not on:
                update_settings(server_url=None)  # leaving developer mode goes back to the default server
                core.reload_key()
            self.dev_box.setVisible(on)
            about.say("Developer mode on." if on else "Developer mode off. Using the default server.")

        about.name.mousePressEvent = on_version_click
        url = {"v": f"https://github.com/{REPO}/releases/latest", "new": False}

        def show_result(latest: str, link: str, error) -> None:
            check.setEnabled(True)
            if error:
                about.say(f"Couldn't check for updates ({error}).")
            elif version_tuple(latest) > version_tuple(VERSION):
                about.say(f"Utter {latest} is available.")
                url["v"], url["new"] = link or url["v"], True
                check.setText("Download")
                check.setProperty("kind", "primary")
                check.style().unpolish(check)  # re-read the look for the new kind
                check.style().polish(check)
            else:
                about.say("You're up to date.")

        def fetch_latest() -> None:
            req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                         headers={"Accept": "application/vnd.github+json", "User-Agent": f"Utter/{VERSION}"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    rel = json.load(r)
                self.later(lambda: show_result(rel.get("tag_name", "").lstrip("v"), rel.get("html_url", ""), None))
            except (OSError, ValueError) as e:
                why = getattr(e, "reason", None) or str(e)
                self.later(lambda: show_result("", "", why))

        def on_check() -> None:
            if url["new"]:
                QDesktopServices.openUrl(QUrl(url["v"]))
                return
            check.setEnabled(False)
            about.say("Checking…")
            threading.Thread(target=fetch_latest, daemon=True).start()

        check.clicked.connect(on_check)
        self.show_key_status()
        return page

    def edit_key(self, on: bool) -> None:
        self.key_editor.setVisible(on)
        if on:
            self.key_entry.setFocus()

    def save_key(self) -> None:
        key = self.key_entry.text().strip()
        if key:
            write_private(KEY_FILE, key)
            self.key_entry.clear()
            self.key_editor.hide()
            self.show_key_status()
            core.reload_key()  # connects with it before your next dictation

    def show_key_status(self) -> None:
        saved = masked_key()
        self.key_row.say(saved or "Not added yet. Dictation needs one.")
        self.key_row.findChild(QPushButton).setText("Change" if saved else "Add key")
        self.banner.setVisible(not saved)
        if not saved:
            self.key_editor.show()

    def developer_card(self) -> QWidget:
        """Developer builds only: point the app at another Utter server (a local one, an SSH forward, staging)."""
        holder = QWidget()
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        server = Row("Server address", "", button("Use default", on_click=lambda: on_reset()))
        editor = QWidget()
        h = QHBoxLayout(editor)
        h.setContentsMargins(16, 0, 16, 14)
        entry = QLineEdit(placeholderText="wss://… or ws://127.0.0.1:18191/stream")
        h.addWidget(entry, 1)
        h.addWidget(button("Save", on_click=lambda: on_save()))
        box = QFrame(objectName="card")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(0)
        bv.addWidget(server)
        bv.addWidget(editor)
        v.addWidget(section("Developer"))
        v.addWidget(box)

        def show(note: str = "") -> None:
            custom = read_settings().get("server_url")
            server.say((note + " " if note else "") + f"Using {custom or core.SERVER_URL}" + ("" if custom else " (default)"))

        def on_save() -> None:
            url = entry.text().strip()
            if not url.startswith(("ws://", "wss://")):
                server.say("The address starts with wss:// (or ws:// for a local server).")
                return
            update_settings(server_url=url)
            entry.clear()
            show("Saved, used from your next dictation.")
            core.reload_key()  # reconnect to it before the next press

        def on_reset() -> None:
            update_settings(server_url=None)
            show()
            core.reload_key()

        entry.returnPressed.connect(on_save)
        show()
        return holder

    def fill_mics(self) -> None:
        """(Re)list the mics, keeping the saved choice selected, without rewriting the setting."""
        saved = read_settings().get("mic")
        self.mics.blockSignals(True)
        self.mics.clear()
        self.mics.addItem("System default", "")
        names = []
        for name, desc in plat.list_mics():
            self.mics.addItem(desc, name)
            names.append(name)
        if saved and saved not in names:
            self.mics.addItem("Unplugged: " + saved, saved)
        self.mics.setCurrentIndex(max(0, self.mics.findData(saved or "")))
        self.mics.blockSignals(False)

    def on_mic(self, _index: int) -> None:
        update_settings(mic=self.mics.currentData() or None)  # None: follow the system default

    def show_key(self, note: str = "") -> None:
        combo_ = plat.current_shortcut()
        if combo_ is None:  # Linux without GNOME: point at the desktop's own settings
            self.key_label.hide()
            self.key_change.hide()
            self.shortcut_row.say("Bind any key to the command “utter” in your desktop's keyboard settings.")
        else:
            self.key_label.setText(plat.shortcut_label(combo_))
            self.shortcut_row.say(note or "Starts and stops a dictation")

    def toggle_capture(self) -> None:
        self.capturing = not self.capturing
        self.key_change.setText("Cancel" if self.capturing else "Change")
        if self.capturing:
            self.shortcut_row.say("Press the new shortcut, or Esc to cancel.")
            self.setFocus()
        else:
            self.show_key()

    def keyPressEvent(self, event) -> None:
        if not self.capturing:
            return super().keyPressEvent(event)
        if event.key() == Qt.Key_Escape and not event.modifiers():
            self.toggle_capture()
            return
        combo_ = combo_of(event)
        if not combo_:
            return  # wait for the real key
        *mods, name = combo_.split("+")
        if name == "?":
            self.shortcut_row.say("Use a letter, a digit, Space or an F key.")
            return
        if not mods and not name.startswith("f"):
            self.shortcut_row.say("Add Ctrl, Alt or Super (or use an F key), so normal typing isn't caught.")
            return
        error = plat.set_shortcut(combo_)
        self.capturing = False
        self.key_change.setText("Change")
        self.show_key(error or f"Saved. Press {plat.shortcut_label(combo_)} to dictate.")


# ---- tray icon ------------------------------------------------------------------------------------------------------
class Relay(QObject):
    """Carries a call from any thread onto the UI thread."""
    fired = Signal(bool)


def meeting_icon(mode: str, frame: int) -> QIcon:
    """The tray icon during a meeting: a small pill like the meeting pill. Recording: a red dot that blinks; writing
    the notes: three dots lighting up in turn; paused: grey with a pause sign."""
    pix = QPixmap(44, 44)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#71717a") if mode == "paused" else VIOLET, 3.4))
    p.setBrush(QColor("#18181b"))
    p.drawRoundedRect(QRectF(2.5, 8.5, 39, 27), 13.5, 13.5)
    p.setPen(Qt.NoPen)
    if mode == "paused":
        p.setBrush(QColor("#e4e4e7"))
        for x in (16, 23.5):
            p.drawRoundedRect(QRectF(x, 15, 4.5, 14), 2, 2)
    elif mode == "writing":
        for i in range(3):
            p.setBrush(QColor(244, 244, 245, 255 if frame % 3 == i else 90))
            p.drawEllipse(QPointF(13 + i * 9, 22), 3.2, 3.2)
    else:
        p.setBrush(QColor(239, 68, 68, 255 if frame % 2 == 0 else 70))
        p.drawEllipse(QPointF(14, 22), 5, 5)
        p.setBrush(QColor("#f4f4f5"))
        p.drawRoundedRect(QRectF(23, 17, 3.6, 10), 1.8, 1.8)
        p.drawRoundedRect(QRectF(29.5, 14, 3.6, 16), 1.8, 1.8)
    p.end()
    return QIcon(pix)


def make_tray(window: Window) -> QSystemTrayIcon:
    icon = QIcon(plat.resource("data", "utter.svg" if sys.platform == "win32" else "utter-tray.svg"))
    if MAC:
        icon.setIsMask(True)  # a template image: macOS draws it black or white to match the menu bar
    tray = QSystemTrayIcon(icon)
    tray.setToolTip("Utter")
    menu = QMenu()

    def copy_last() -> None:
        entries = read_history()
        if entries:
            plat.copy(entries[0].get("text", ""))

    def quit_app() -> None:
        if not plat.quit():
            QApplication.quit()

    for label, handler in (("Dictation history", lambda: window.open("history")), ("Copy last dictation", copy_last),
                           ("Settings", lambda: window.open("settings")), (None, None),
                           ("Quit Utter", quit_app)):
        if label is None:
            menu.addSeparator()
        else:
            action = QAction(label, menu)
            action.triggered.connect(handler)
            menu.addAction(action)
    if sys.platform.startswith("linux"):  # meeting notes: Linux first (system audio is PipeWire's monitor source)
        from .meeting import MEETING
        meeting = QAction("Start meeting notes", menu)

        pill = MeetingPill()
        MEETING.on_state = pill.state.emit  # the pill follows the recording, from whichever thread reports it

        pause = QAction("Pause meeting notes  (Alt+P)", menu)
        pause.setVisible(False)
        shown = QAction("Hide meeting pill", menu)
        shown.setVisible(False)
        normal = tray.icon()
        look = {"mode": None, "frame": 0}  # "rec", "paused", "writing" or None (the normal icon)
        blink = QTimer(tray, interval=450)  # animates the icon while recording or writing, so a hidden pill still shows it

        def animate() -> None:
            look["frame"] += 1
            tray.setIcon(meeting_icon(look["mode"], look["frame"]))

        blink.timeout.connect(animate)

        def on_meeting() -> None:  # the menu item and Alt+M (`utter meeting`) both land here
            MEETING.toggle()

        def follow(state: str) -> None:  # the menu and the icon follow the meeting (on the UI thread, via the pill)
            shown.setText("Show meeting pill" if pill.hidden else "Hide meeting pill")
            shown.setVisible(MEETING.recording)
            if state == "hidden":
                return
            on = state in ("rec", "paused", "resumed")
            meeting.setText("Stop meeting notes  (Alt+M)" if on else "Start meeting notes  (Alt+M)")
            pause.setVisible(on)
            pause.setText(("Resume" if state == "paused" else "Pause") + " meeting notes  (Alt+P)")
            look["mode"] = {"rec": "rec", "resumed": "rec", "paused": "paused", "writing": "writing"}.get(state)
            if look["mode"] in ("rec", "writing"):
                blink.start()
            else:
                blink.stop()
            tray.setIcon(meeting_icon(look["mode"], 0) if look["mode"] else normal)
            tray.setToolTip({"rec": "Utter: recording meeting notes", "paused": "Utter: meeting paused",
                             "writing": "Utter: writing meeting notes…"}.get(look["mode"], "Utter"))

        meeting.setText("Start meeting notes  (Alt+M)")
        meeting.triggered.connect(on_meeting)
        pause.triggered.connect(MEETING.pause)
        def on_shown() -> None:
            if pill.hidden:
                pill.restore()
            else:
                pill.minimize()
            follow("hidden")

        shown.triggered.connect(on_shown)
        pill.on_pause, pill.on_stop, pill.levels = MEETING.pause, on_meeting, MEETING.levels
        pill.on_change = follow
        menu.insertAction(menu.actions()[3], meeting)  # above Settings' separator, with the other actions
        menu.insertAction(menu.actions()[4], pause)
        menu.insertAction(menu.actions()[5], shown)
        # the interpreter: its own item; on_state can come from any thread, so it hops to this one through a signal
        from .interpret import INTERPRETER, cleanup
        cleanup()  # a crash while it was on left the virtual mic behind: take it away, give the user's own back
        interpreter = QAction("Start interpreter  (Alt+I)", menu)
        relay = Relay(menu)
        relay.fired.connect(lambda on: interpreter.setText(("Stop" if on else "Start") + " interpreter  (Alt+I)"))
        subtitles = Subtitles()
        INTERPRETER.on_line = subtitles.line.emit  # from the lanes' threads, shown on this one
        relay.fired.connect(lambda on: None if on else subtitles.clear())
        INTERPRETER.on_state = relay.fired.emit
        interpreter.triggered.connect(INTERPRETER.toggle)
        menu.insertAction(menu.actions()[6], interpreter)
        tray._relay, tray._subtitles = relay, subtitles
        tray.toggle_interpreter = INTERPRETER.toggle
        tray.toggle_meeting, tray.cancel_meeting, tray.pause_meeting = on_meeting, MEETING.cancel, MEETING.pause
        tray._meeting_pill = pill
    tray.setContextMenu(menu)
    if sys.platform == "win32":  # a left click on Windows opens the window; the menu is on the right click
        tray.activated.connect(lambda reason: reason == QSystemTrayIcon.Trigger and window.open("history"))
    tray._menu = menu  # keep a reference or it disappears
    tray.show()
    return tray
