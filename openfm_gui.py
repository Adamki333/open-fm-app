#!/usr/bin/env pythonw
"""
Open FM – okienko (PySide6) zamiast terminala.

Użycie:
    pythonw openfm_gui.py      # bez okna konsoli (python openfm_gui.py też działa)
    OpenFM.exe                 # wersja skompilowana (patrz README: build.bat)

Korzysta z logiki z openfm.py (lista stacji, podpisywanie adresu, odtwarzacz mpv/ffplay/VLC)
i z tego samego openfm.ini – jeśli jest w nim domyślna stacja, zaczyna grać od razu.
Equalizer (z presetami) i wybór urządzenia wyjściowego działają z odtwarzaczem mpv:
zmiany są wysyłane do działającego mpv przez IPC, więc dźwięk nie przerywa się.
Wymaga: pip install PySide6
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import (QObject, QPointF, QRectF, QSettings, QSize, QSortFilterProxyModel,
                            QStandardPaths, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QKeySequence, QPainter, QPainterPath,
                           QPen, QPixmap, QShortcut, QStandardItem, QStandardItemModel)
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow, QPushButton,
                               QSlider, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

import openfm

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # _MEIPASS = wersja z PyInstallera
ICON = BASE / "openfm.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

BG, PANEL, PANEL_HI, ROW_SEL = "#101013", "#18181d", "#202027", "#2d1218"
TEXT, MUTED = "#f3f3f5", "#8d8d99"
ACCENT, ACCENT_HI = "#ef0025", "#ff2a4a"
DOT_IDLE, DOT_PULSE = "#6b6b6b", "#d8d8d8"
FONT = "Segoe UI"

STATUS = {
    "idle": ("WYBIERZ STACJĘ", MUTED),
    "connecting": ("ŁĄCZĘ…", MUTED),
    "playing": ("GRA TERAZ", ACCENT),
    "reconnecting": ("POŁĄCZENIE ZERWANE – ŁĄCZĘ PONOWNIE…", MUTED),
}

ROLE_STATION = Qt.UserRole + 1
ROLE_SONG = Qt.UserRole + 2
ROLE_PLAYING = Qt.UserRole + 3

# ---------- equalizer ----------

EQ_BANDS = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]  # Hz
EQ_LABELS = ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"]
CUSTOM = "Własny"
# Punkty wyjścia – dobrane „na papierze” (nie na słuch); suwaki pozwalają to dostroić.
# JBL Charge 5 ma mocny, dudniący bas (pasywne membrany) i lekko cofnięte środki, a nie schodzi poniżej
# ok. 55 Hz – dlatego presety „JBL” przycinają 32–125 Hz i podbijają 1–4 kHz.
PRESETS = {
    "Płaski": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "JBL Charge 5 – zbalansowany": [-4, -2, -2, -1, 0, 1, 2, 2, 1, 1],
    "JBL Charge 5 – wokal": [-4, -3, -2, 0, 1, 3, 3, 2, 1, 0],
    "JBL Charge 5 – wieczór": [-3, -1, -1, 0, 0, -1, -1, -2, -3, -4],
    "Bas": [-1, 3, 3, 1, 0, 0, 0, 0, 0, 0],
    "Jasny": [-3, -2, 0, 0, 0, 1, 2, 4, 5, 5],
}
DEFAULT_PRESET = "Płaski"  # bez wyboru użytkownika dźwięk nie jest zmieniany


def eq_filter(gains):
    """Filtr mpv (--af) dla 10 pasm; pusty tekst = bez przetwarzania. Wstępne tłumienie zapobiega przesterowaniu."""
    if not any(gains):
        return ""
    parts = []
    pre = -max(0, max(gains))
    if pre:
        parts.append(f"volume={pre}dB")
    parts += [f"equalizer=f={f}:t=o:w=1:g={g}" for f, g in zip(EQ_BANDS, gains) if g]
    return "lavfi=[" + ",".join(parts) + "]"


def preset_name(gains):
    return next((n for n, g in PRESETS.items() if g == list(gains)), CUSTOM)


# ---------- urządzenia dźwiękowe / IPC mpv ----------

if sys.platform == "win32":
    PIPE_NAME = f"openfm-{os.getpid()}"
    PIPE_PATH = "\\\\.\\pipe\\" + PIPE_NAME
else:
    PIPE_NAME = PIPE_PATH = f"/tmp/openfm-{os.getpid()}.sock"


def list_devices():
    """[(id, opis)] urządzeń wyjściowych widzianych przez mpv (bez 'auto')."""
    mpv = openfm.find_mpv(console=False)
    if not mpv:
        return []
    try:
        raw = subprocess.run([mpv, "--audio-device=help"], capture_output=True, timeout=15,
                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW).stdout
    except Exception:
        return []
    devices, seen = [], {}
    for line in raw.decode("utf-8", "replace").splitlines():
        m = re.match(r"\s*'(.+?)'\s+\((.*)\)\s*$", line)
        if not m or m.group(1) == "auto":
            continue
        dev, desc = m.groups()
        seen[desc] = seen.get(desc, 0) + 1
        devices.append((dev, desc if seen[desc] == 1 else f"{desc} ({seen[desc]})"))
    return devices


class MpvLink(QObject):
    """Połączenie z gniazdem IPC działającego mpv – pozwala zmienić filtr i urządzenie bez restartu."""

    def __init__(self):
        super().__init__()
        self.sock = QLocalSocket(self)
        self.sock.readyRead.connect(lambda: self.sock.readAll())  # odpowiedzi mpv są zbędne – opróżniaj bufor
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self._try)
        self.sock.connected.connect(self.timer.stop)
        self.tries = 0

    def attach(self):
        """Wywoływane po (ponownym) starcie mpv – gniazdo pojawia się po ułamku sekundy."""
        self.sock.abort()
        self.tries = 0
        self.timer.start()
        self._try()

    def detach(self):
        self.timer.stop()
        self.sock.abort()

    def _try(self):
        if self.sock.state() == QLocalSocket.ConnectedState:
            return
        self.tries += 1
        if self.tries > 40:
            self.timer.stop()
        elif self.sock.state() == QLocalSocket.UnconnectedState:
            self.sock.connectToServer(PIPE_NAME)

    def send(self, *command):
        if self.sock.state() == QLocalSocket.ConnectedState:
            self.sock.write((json.dumps({"command": list(command)}) + "\n").encode())
            self.sock.flush()


# ---------- styl ----------

def arrow_png():
    """Strzałka rozwijanej listy (QSS wymaga pliku obrazka)."""
    pm = QPixmap(24, 24)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(MUTED), 2.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QPointF(6, 9), QPointF(12, 15), QPointF(18, 9)])
    p.end()
    path = Path(QStandardPaths.writableLocation(QStandardPaths.TempLocation)) / "openfm_arrow.png"
    pm.save(str(path))
    return path.as_posix()


def stylesheet(arrow):
    return f"""
QMainWindow, QWidget#root {{ background: {BG}; }}
QFrame#head {{ background: {PANEL}; }}
QLineEdit {{ background: {PANEL}; border: 1px solid {PANEL_HI}; border-radius: 12px;
            padding: 10px 14px; color: {TEXT}; font-size: 12pt; selection-background-color: {ACCENT}; }}
QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
QListView {{ background: {PANEL}; border: none; border-radius: 14px; padding: 6px; outline: 0; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 8px 2px; }}
QScrollBar::handle:vertical {{ background: #33333d; border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: #4a4a56; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QComboBox {{ background: {PANEL}; border: 1px solid {PANEL_HI}; border-radius: 12px; padding: 9px 14px;
            color: {TEXT}; font-size: 10pt; }}
QComboBox:hover {{ border: 1px solid #3a3a44; }}
QComboBox:focus, QComboBox:on {{ border: 1px solid {ACCENT}; }}
QComboBox:disabled {{ color: #55555f; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url({arrow}); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: {PANEL}; border: 1px solid {PANEL_HI}; color: {TEXT};
            selection-background-color: {ROW_SEL}; selection-color: {TEXT}; outline: 0; padding: 4px; }}
QPushButton#eqbtn {{ background: {PANEL}; border: 1px solid {PANEL_HI}; border-radius: 12px;
            padding: 9px 18px; color: {TEXT}; font-size: 10pt; }}
QPushButton#eqbtn:hover {{ border: 1px solid #3a3a44; }}
QPushButton#eqbtn:checked {{ background: {ROW_SEL}; border: 1px solid {ACCENT}; color: {ACCENT_HI}; }}
QPushButton#eqbtn:disabled {{ color: #55555f; }}
QFrame#eq {{ background: {PANEL}; border-radius: 14px; }}
QSlider::groove:vertical {{ background: #2a2a33; width: 4px; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {TEXT}; height: 16px; width: 16px; margin: 0 -6px; border-radius: 8px; }}
QSlider::handle:vertical:hover {{ background: {ACCENT_HI}; }}
QToolTip {{ background: {PANEL_HI}; color: {TEXT}; border: 1px solid #3a3a44; padding: 4px 8px; }}
"""


# ---------- odtwarzanie w tle ----------

class Bus(QObject):
    """Komunikaty z wątków w tle do okna (sygnały Qt są bezpieczne między wątkami)."""
    status = Signal(str)
    error = Signal(str)
    stations = Signal(object)
    playlists = Signal(object)
    fatal = Signal(str)


class Player:
    """Gra wybraną stację w tle i sama łączy się ponownie po zerwaniu streamu."""

    def __init__(self, bus):
        self.bus = bus
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.proc = None
        self.extra = []  # opcje mpv (urządzenie, equalizer, IPC) – okno aktualizuje je przy zmianach

    def play(self, station):
        with self.lock:
            self._halt()
            ev = self.stop_event = threading.Event()
        threading.Thread(target=self._run, args=(station, ev), daemon=True).start()

    def stop(self):
        with self.lock:
            self._halt()

    def _halt(self):
        self.stop_event.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.proc = None

    def _status(self, ev, state):
        if not ev.is_set():  # spóźnione komunikaty po zmianie stacji są pomijane
            self.bus.status.emit(state)

    def _run(self, station, ev):
        title = f"Open FM – {station['name']}"
        self._status(ev, "connecting")
        while not ev.is_set():
            try:
                cmd = openfm.player_cmd(openfm.signed_url(station["streamUrl"]), title, list(self.extra),
                                        console=False)
            except SystemExit:
                if not ev.is_set():
                    self.bus.error.emit("Nie znaleziono odtwarzacza – zainstaluj mpv, ffplay lub VLC.")
                return
            except Exception:
                self._status(ev, "reconnecting")
                if ev.wait(5):
                    return
                continue
            with self.lock:
                if ev.is_set():
                    return
                proc = self.proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            self._status(ev, "playing")
            proc.wait()
            if ev.wait(2):  # nie zasypuj serwera, gdy odtwarzacz od razu się kończy
                return
            self._status(ev, "reconnecting")


# ---------- widżety ----------

class Logo(QWidget):
    """Logo Open FM rysowane wektorowo (ostre na każdym ekranie); kropka pulsuje podczas grania."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(104, 104)
        self.pulse = False

    def set_pulse(self, on):
        self.pulse = on
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = min(self.width(), self.height()) / 2 - 2
        for rad, col in ((r, ACCENT), (r * .65, "#000000"), (r * .2, DOT_PULSE if self.pulse else DOT_IDLE)):
            p.setBrush(QColor(col))
            p.drawEllipse(c, rad, rad)


class PlayButton(QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setFixedSize(68, 68)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.playing = False

    def set_playing(self, on):
        self.playing = on
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        w = self.width()
        p.setBrush(QColor(ACCENT_HI if self.underMouse() else ACCENT))
        p.drawEllipse(QRectF(2, 2, w - 4, w - 4))
        p.setBrush(QColor("white"))
        m, u = w / 2, w * .17
        if self.playing:
            p.drawRoundedRect(QRectF(m - u, m - u, 2 * u, 2 * u), u * .28, u * .28)
        else:
            tri = QPainterPath()
            tri.moveTo(m - u * .7, m - u * 1.2)
            tri.lineTo(m - u * .7, m + u * 1.2)
            tri.lineTo(m + u * 1.4, m)
            tri.closeSubpath()
            p.drawPath(tri)


class ElidedLabel(QLabel):
    """Etykieta, która zamiast rozpychać okno skraca tekst wielokropkiem."""

    def __init__(self, color, size, bold=False, spacing=0):
        super().__init__()
        f = QFont(FONT, size)
        f.setBold(bold)
        if spacing:
            f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
        self.setFont(f)
        self.color = QColor(color)

    def set_color(self, color):
        self.color = QColor(color)
        self.update()

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(self.color)
        p.setFont(self.font())
        text = QFontMetrics(self.font()).elidedText(self.text(), Qt.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft, text)


class StationDelegate(QStyledItemDelegate):
    NAME_FONT = QFont(FONT, 11)
    SONG_FONT = QFont(FONT, 10)
    PILL_FONT = QFont(FONT, 7, QFont.Bold)

    def sizeHint(self, option, index):
        return QSize(0, 44)

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opt.rect).adjusted(2, 2, -2, -2)
        playing = bool(idx.data(ROLE_PLAYING))
        if opt.state & QStyle.State_Selected:
            fill = ROW_SEL
        elif opt.state & QStyle.State_MouseOver:
            fill = PANEL_HI
        else:
            fill = None
        if fill:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(fill))
            p.drawRoundedRect(r, 10, 10)

        x = r.left() + 16
        if playing:  # czerwona kropka przy granej stacji
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ACCENT))
            p.drawEllipse(QPointF(x + 3, r.center().y()), 3.5, 3.5)
        x += 16

        name_w = min(320.0, r.width() * .42)
        station = idx.data(ROLE_STATION)
        name_font = QFont(self.NAME_FONT)
        name_font.setBold(playing)
        p.setFont(name_font)
        p.setPen(QColor(ACCENT_HI if playing else TEXT))
        pill_w = 0
        if station.get("premium"):
            pill_w = QFontMetrics(self.PILL_FONT).horizontalAdvance("PREMIUM") + 14
        name = QFontMetrics(name_font).elidedText(idx.data(Qt.DisplayRole), Qt.ElideRight,
                                                  int(name_w - pill_w - 8))
        p.drawText(QRectF(x, r.top(), name_w, r.height()), Qt.AlignVCenter | Qt.AlignLeft, name)
        if pill_w:
            nx = x + QFontMetrics(name_font).horizontalAdvance(name) + 8
            pill = QRectF(nx, r.center().y() - 8, pill_w, 16)
            p.setPen(QPen(QColor("#4a4a56"), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(pill, 8, 8)
            p.setFont(self.PILL_FONT)
            p.setPen(QColor(MUTED))
            p.drawText(pill, Qt.AlignCenter, "PREMIUM")

        song = idx.data(ROLE_SONG)
        if song:
            p.setFont(self.SONG_FONT)
            p.setPen(QColor(MUTED if not playing else TEXT))
            sx = x + name_w + 12
            text = QFontMetrics(self.SONG_FONT).elidedText("♪  " + song, Qt.ElideRight,
                                                           int(r.right() - 16 - sx))
            p.drawText(QRectF(sx, r.top(), r.right() - 16 - sx, r.height()), Qt.AlignVCenter | Qt.AlignLeft, text)
        p.restore()


class StationFilter(QSortFilterProxyModel):
    """Filtr po nazwie lub slugu – działa bez polskich znaków ('zlote' znajdzie 'Złote')."""

    def __init__(self):
        super().__init__()
        self.q = ""

    def set_query(self, text):
        self.q = openfm.norm(text.strip())
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        if not self.q:
            return True
        s = self.sourceModel().index(row, 0, parent).data(ROLE_STATION)
        return self.q in openfm.norm(s["name"]) or self.q in s["slug"]


class SearchEdit(QLineEdit):
    down = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Down:
            self.down.emit()
        elif e.key() == Qt.Key_Escape:
            self.clear()
        else:
            super().keyPressEvent(e)


class StationList(QListView):
    top_up = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Up and self.currentIndex().row() <= 0:
            self.top_up.emit()
        else:
            super().keyPressEvent(e)


class DeviceCombo(QComboBox):
    """Lista urządzeń odświeża się przy każdym rozwinięciu (np. po włączeniu głośnika Bluetooth)."""
    about_to_open = Signal()

    def showPopup(self):
        self.about_to_open.emit()
        super().showPopup()


class VSlider(QSlider):
    def __init__(self):
        super().__init__(Qt.Vertical)
        self.setRange(-12, 12)
        self.setFixedHeight(120)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Dwuklik = 0 dB")

    def mouseDoubleClickEvent(self, e):
        self.setValue(0)


class EqPanel(QFrame):
    """10-pasmowy equalizer (±12 dB) z presetami."""
    changed = Signal(list)

    def __init__(self, gains):
        super().__init__(objectName="eq")
        grid = QGridLayout(self)
        grid.setContentsMargins(24, 16, 24, 16)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        title = QLabel("EQUALIZER")
        f = QFont(FONT, 9)
        f.setBold(True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1)
        title.setFont(f)
        title.setStyleSheet(f"color: {MUTED};")
        self.preset = QComboBox()
        self.preset.addItems(list(PRESETS) + [CUSTOM])
        self.preset.setMinimumWidth(260)
        grid.addWidget(title, 0, 0, 1, 3)
        grid.addWidget(self.preset, 0, 3, 1, 7, Qt.AlignRight)
        self.sliders, self.vals = [], []
        small = QFont(FONT, 9)
        for i, label in enumerate(EQ_LABELS):
            val = QLabel("0", alignment=Qt.AlignCenter)
            val.setFont(small)
            val.setStyleSheet(f"color: {TEXT};")
            sl = VSlider()
            sl.valueChanged.connect(self._moved)
            lab = QLabel(label, alignment=Qt.AlignCenter)
            lab.setFont(small)
            lab.setStyleSheet(f"color: {MUTED};")
            grid.addWidget(val, 1, i)
            grid.addWidget(sl, 2, i, Qt.AlignHCenter)
            grid.addWidget(lab, 3, i)
            grid.setColumnStretch(i, 1)
            self.sliders.append(sl)
            self.vals.append(val)
        self.preset.activated.connect(lambda _: self._pick(self.preset.currentText()))
        self.set_gains(gains, emit=False)

    def gains(self):
        return [s.value() for s in self.sliders]

    def set_gains(self, gains, emit=True):
        for s in self.sliders:
            s.blockSignals(True)
        for s, g in zip(self.sliders, gains):
            s.setValue(int(g))
        for s in self.sliders:
            s.blockSignals(False)
        self._refresh(emit)

    def _pick(self, name):
        if name in PRESETS:
            self.set_gains(PRESETS[name])

    def _moved(self):
        self._refresh(True)

    def _refresh(self, emit):
        g = self.gains()
        for v, x in zip(self.vals, g):
            v.setText(f"{x:+d}" if x else "0")
        self.preset.setCurrentText(preset_name(g))
        if emit:
            self.changed.emit(g)


def search_icon():
    pm = QPixmap(48, 48)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(MUTED), 4.5)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawEllipse(QRectF(8, 8, 22, 22))
    p.drawLine(QPointF(27, 27), QPointF(39, 39))
    p.end()
    return QIcon(pm)


# ---------- okno ----------

class Window(QMainWindow):
    def __init__(self, autoload=True, settings=None):
        super().__init__()
        self.setWindowTitle("Open FM")
        self.resize(940, 760)
        self.setMinimumSize(760, 520)
        self.settings = settings or QSettings(QSettings.IniFormat, QSettings.UserScope, "OpenFM", "OpenFM")
        self.bus = Bus()
        self.player = Player(self.bus)
        self.link = MpvLink()
        self.has_mpv = bool(openfm.find_mpv(console=False))
        self.stations, self.by_id, self.items = [], {}, {}
        self.playlists = {}
        self.current = None
        self.state = "idle"
        self._dark_done = False

        self.devices = list_devices() if self.has_mpv else []
        self.device = self.settings.value("audio/device", "auto")
        self.device_label = self.settings.value("audio/label", "")
        saved = str(self.settings.value("eq/gains", ""))
        try:
            gains = [max(-12, min(12, int(x))) for x in saved.split(",")]
            assert len(gains) == len(EQ_BANDS)
        except Exception:
            gains = PRESETS[DEFAULT_PRESET]

        self._build(gains)
        self._fill_devices()
        self._push_extra()
        self.set_state("idle")
        self.name_lbl.setText("Wczytuję stacje…")

        for sig, slot in ((self.bus.status, self.on_status), (self.bus.error, self.on_error),
                          (self.bus.stations, self.on_stations), (self.bus.playlists, self.on_playlists),
                          (self.bus.fatal, self.on_fatal)):
            sig.connect(slot)
        self.timer = QTimer(self, interval=700)
        self.timer.timeout.connect(lambda: self.logo.set_pulse(not self.logo.pulse)
                                   if self.state == "playing" else None)
        self.timer.start()
        self.eq_timer = QTimer(self, singleShot=True, interval=80)  # nie zasypuj mpv podczas przeciągania suwaka
        self.eq_timer.timeout.connect(self._apply_eq_live)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        if autoload:
            threading.Thread(target=self._load, daemon=True).start()

    # --- budowa ---

    def _build(self, gains):
        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        head = QFrame(objectName="head")
        head.setFixedHeight(170)
        row = QHBoxLayout(head)
        row.setContentsMargins(24, 20, 24, 20)
        row.setSpacing(22)
        self.logo = Logo()
        row.addWidget(self.logo)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addStretch()
        self.status_lbl = ElidedLabel(MUTED, 9, bold=True, spacing=1)
        self.name_lbl = ElidedLabel(TEXT, 22, bold=True)
        self.song_lbl = ElidedLabel(TEXT, 13)
        self.prev_lbl = ElidedLabel(MUTED, 10)
        for w in (self.status_lbl, self.name_lbl, self.song_lbl, self.prev_lbl):
            text.addWidget(w)
        text.addStretch()
        row.addLayout(text, 1)
        self.btn = PlayButton()
        self.btn.clicked.connect(self.toggle)
        row.addWidget(self.btn)
        col.addWidget(head)

        body = QVBoxLayout()
        body.setContentsMargins(24, 16, 24, 24)
        body.setSpacing(12)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = SearchEdit()
        self.search.setPlaceholderText("Szukaj stacji…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(search_icon(), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda t: self.proxy.set_query(t))
        self.search.returnPressed.connect(self._search_enter)
        self.search.down.connect(self._to_list)
        bar.addWidget(self.search, 1)
        self.device_box = DeviceCombo()
        self.device_box.setFixedWidth(270)
        self.device_box.about_to_open.connect(self._refresh_devices)
        self.device_box.activated.connect(self._device_picked)
        bar.addWidget(self.device_box)
        self.eq_btn = QPushButton("Equalizer", objectName="eqbtn")
        self.eq_btn.setCheckable(True)
        self.eq_btn.setCursor(Qt.PointingHandCursor)
        self.eq_btn.toggled.connect(self._toggle_eq)
        bar.addWidget(self.eq_btn)
        body.addLayout(bar)

        self.eq = EqPanel(gains)
        self.eq.changed.connect(self._eq_changed)
        self.eq.setVisible(False)
        body.addWidget(self.eq)

        self.model = QStandardItemModel(self)
        self.proxy = StationFilter()
        self.proxy.setSourceModel(self.model)
        self.view = StationList()
        self.view.setModel(self.proxy)
        self.view.setItemDelegate(StationDelegate(self.view))
        self.view.setMouseTracking(True)
        self.view.setUniformItemSizes(True)  # wszystkie wiersze równe – układ i przewijanie liczone od razu
        self.view.setEditTriggers(QListView.NoEditTriggers)
        self.view.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.view.viewport().setAutoFillBackground(False)
        self.view.activated.connect(lambda i: self.play(i.data(ROLE_STATION)))
        self.view.top_up.connect(self.search.setFocus)
        body.addWidget(self.view, 1)
        col.addLayout(body, 1)

        if not self.has_mpv:
            hint = "Wymaga odtwarzacza mpv (winget install mpv) – ffplay nie obsługuje tej funkcji."
            for w in (self.device_box, self.eq_btn):
                w.setEnabled(False)
                w.setToolTip(hint)

    def showEvent(self, e):
        super().showEvent(e)
        if not self._dark_done and sys.platform == "win32":  # ciemny pasek tytułu (Windows 10/11)
            self._dark_done = True
            try:
                on = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(int(self.winId()), 20, ctypes.byref(on), 4)
            except Exception:
                pass

    # --- wyjście dźwięku ---

    def _effective_device(self):
        """Zapisane urządzenie, jeśli jest teraz dostępne; inaczej domyślne systemowe (żeby radio nie milczało)."""
        return self.device if any(d == self.device for d, _ in self.devices) else "auto"

    def _fill_devices(self):
        box = self.device_box
        box.blockSignals(True)
        box.clear()
        box.addItem("Domyślne urządzenie systemu", "auto")
        for dev, desc in self.devices:
            box.addItem(desc, dev)
        idx = box.findData(self.device)
        box.setCurrentIndex(max(idx, 0))
        if self.device != "auto" and idx < 0:
            box.setToolTip(f"Zapisane urządzenie „{self.device_label}” jest niedostępne – gra na domyślnym.")
        elif self.has_mpv:
            box.setToolTip("Wyjście dźwięku")
        box.blockSignals(False)

    def _refresh_devices(self):
        self.devices = list_devices()
        self._fill_devices()

    def _device_picked(self, _):
        dev = self.device_box.currentData()
        self.device = dev
        self.device_label = self.device_box.currentText() if dev != "auto" else ""
        self.settings.setValue("audio/device", dev)
        self.settings.setValue("audio/label", self.device_label)
        self._push_extra()
        if self.state != "idle":
            self.link.send("set_property", "audio-device", self._effective_device())

    # --- equalizer ---

    def _toggle_eq(self, on):
        self.eq.setVisible(on)

    def _eq_changed(self, gains):
        self.settings.setValue("eq/gains", ",".join(str(g) for g in gains))
        self._push_extra()
        self.eq_timer.start()

    def _apply_eq_live(self):
        if self.state != "idle":
            self.link.send("set_property", "af", eq_filter(self.eq.gains()))

    def _push_extra(self):
        """Opcje mpv używane przy każdym (ponownym) starcie odtwarzacza."""
        extra = [f"--input-ipc-server={PIPE_PATH}"]
        dev = self._effective_device()
        if dev != "auto":
            extra.append(f"--audio-device={dev}")
        af = eq_filter(self.eq.gains())
        if af:
            extra.append(f"--af={af}")
        self.player.extra = extra if self.has_mpv else []

    # --- wyszukiwarka / lista ---

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _search_enter(self):
        if self.proxy.rowCount():
            self.play(self.proxy.index(0, 0).data(ROLE_STATION))

    def _to_list(self):
        if self.proxy.rowCount():
            self.view.setFocus()
            self.view.setCurrentIndex(self.proxy.index(0, 0))

    def _item(self, station):
        # PySide kopiuje słownik zapisany w modelu, więc elementy odnajdujemy po id, nie przez „is”
        return self.items.get(str(station["id"]))

    def _fill(self):
        self.model.clear()
        self.items = {}
        for s in self.stations:
            it = QStandardItem(s["name"])
            it.setData(s, ROLE_STATION)
            it.setData(openfm.now_playing(self.playlists, s), ROLE_SONG)
            it.setData(self.current is not None and s["id"] == self.current["id"], ROLE_PLAYING)
            self.model.appendRow(it)
            self.items[str(s["id"])] = it

    # --- sterowanie ---

    def play(self, station):
        if self.current is not None and self.current["id"] == station["id"] and self.state != "idle":
            return
        self.set_current(station)
        self.set_state("connecting")
        self.player.play(station)

    def toggle(self):
        if self.state != "idle":
            self.player.stop()
            self.link.detach()
            self.set_state("idle")
        elif self.current:
            self.set_state("connecting")
            self.player.play(self.current)
        elif self.view.currentIndex().isValid():
            self.play(self.view.currentIndex().data(ROLE_STATION))

    def set_current(self, station):
        for s, flag in ((self.current, False), (station, True)):
            it = self._item(s) if s is not None else None
            if it is not None:
                it.setData(flag, ROLE_PLAYING)
        self.current = station
        self.show_header()
        self.setWindowTitle(f"Open FM – {station['name']}")

    def set_state(self, state):
        self.state = state
        text, color = STATUS[state]
        self.status_lbl.setText(text)
        self.status_lbl.set_color(color)
        self.logo.set_pulse(False)
        self.btn.set_playing(state != "idle")
        if state == "idle":
            self.setWindowTitle("Open FM")

    def show_header(self):
        s = self.current
        if s is None:
            self.name_lbl.setText("Open FM")
            self.song_lbl.setText("")
            self.prev_lbl.setText("")
            return
        self.name_lbl.setText(s["name"])
        data = self.playlists.get(str(s["id"])) or {}
        song = (data.get("currentSong") or {}).get("string")
        self.song_lbl.setText(f"♪  {song}" if song else "")
        prev = [p["string"] for p in data.get("playlist", []) if p.get("string")][:3]
        self.prev_lbl.setText("Wcześniej:  " + "   •   ".join(prev) if prev else "")

    # --- zdarzenia z wątków w tle ---

    def _load(self):
        try:
            stations = openfm.load_stations()
        except Exception:
            self.bus.fatal.emit("Brak połączenia z open.fm.")
            return
        self.bus.stations.emit(stations)
        ev = threading.Event()
        while True:
            data = openfm.load_playlists()
            if data:
                self.bus.playlists.emit(data)
            ev.wait(openfm.POLL_SECONDS)

    def on_stations(self, stations):
        self.stations = stations
        self.by_id = {str(s["id"]): s for s in stations}
        self.name_lbl.setText("Open FM")
        self._fill()
        key = openfm.default_station()
        match = openfm.find_station(stations, key) if key else None
        if match:
            self.play(match)
            idx = self.proxy.mapFromSource(self._item(match).index())
            self.view.setCurrentIndex(idx)
            # po chwili, gdy lista zdąży się ułożyć – inaczej scrollTo nie ma efektu
            QTimer.singleShot(150, lambda: self.view.scrollTo(idx, QListView.PositionAtCenter))

    def on_playlists(self, data):
        self.playlists = data
        for r in range(self.model.rowCount()):
            it = self.model.item(r)
            song = openfm.now_playing(data, it.data(ROLE_STATION))
            if it.data(ROLE_SONG) != song:
                it.setData(song, ROLE_SONG)
        if self.current:
            self.show_header()

    def on_status(self, state):
        if self.state == "idle":  # po „stop” spóźnione komunikaty nie wznawiają statusu
            return
        self.set_state(state)
        if state == "playing" and self.has_mpv:
            self.link.attach()  # mpv (re)startuje – podłącz się do jego gniazda IPC

    def on_error(self, msg):
        self.set_state("idle")
        self.status_lbl.setText(msg.upper())
        self.status_lbl.set_color(ACCENT)

    def on_fatal(self, msg):
        self.name_lbl.setText("Open FM")
        self.status_lbl.setText(msg.upper())
        self.status_lbl.set_color(ACCENT)

    def closeEvent(self, e):
        self.player.stop()
        self.link.detach()
        super().closeEvent(e)


def main():
    if sys.platform == "win32":
        try:  # własna tożsamość w pasku zadań (nie grupuj z innymi programami Pythona)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenFM.Player")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("Open FM")
    app.setFont(QFont(FONT, 10))
    app.setStyleSheet(stylesheet(arrow_png()))
    if ICON.exists():
        app.setWindowIcon(QIcon(str(ICON)))
    win = Window()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
