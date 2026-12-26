#!/usr/bin/env pythonw
"""
Open FM App – okienko (PySide6) zamiast terminala.

Użycie:
    pythonw openfm_gui.py      # bez okna konsoli (python openfm_gui.py też działa)
    OpenFM.exe                 # wersja skompilowana (patrz README: build.bat)

Korzysta z logiki z openfm.py (lista stacji, podpisywanie adresu, odtwarzacz mpv/ffplay/VLC)
i z tego samego openfm.ini – jeśli jest w nim domyślna stacja, zaczyna grać od razu.
Equalizer (z presetami) i wybór urządzenia wyjściowego działają z odtwarzaczem mpv:
zmiany są wysyłane do działającego mpv przez IPC, więc dźwięk nie przerywa się.
Serce w nagłówku dodaje grany utwór do „Polubionych” na Spotify (spotify.py).
Wymaga: pip install -r requirements.txt
"""
import ctypes
import json
import math
import os
import queue
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QPropertyAnimation, QRectF, QSettings, QSize,
                            QSortFilterProxyModel, QStandardPaths, Qt, QTimer, QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QIcon, QKeySequence,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QShortcut,
                           QStandardItem, QStandardItemModel)
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QDialog, QDialogButtonBox, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow,
                               QMessageBox, QPushButton, QSlider, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

import collector
import openfm
import spotify
import updater

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # _MEIPASS = wersja z PyInstallera
ICON = BASE / "openfm.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

BG, PANEL, PANEL_HI, ROW_SEL = "#101013", "#18181d", "#202027", "#2d1218"
TEXT, MUTED = "#f3f3f5", "#8d8d99"
ACCENT, ACCENT_HI = "#ef0025", "#ff2a4a"
DOT_IDLE, DOT_PULSE = "#6b6b6b", "#d8d8d8"
SPOTIFY = "#1ed760"
FAV = ACCENT_HI  # ikonka zapisanej (ulubionej) stacji
MAC = sys.platform == "darwin"
FONT = "Helvetica Neue" if MAC else "Segoe UI"
MOD = "⌘" if MAC else "Ctrl+"  # Qt sam zamienia Ctrl na ⌘ w skrótach – to tylko do podpowiedzi

STATUS = {
    "idle": ("WYBIERZ STACJĘ", MUTED),
    "connecting": ("ŁĄCZĘ…", MUTED),
    "playing": ("GRA TERAZ", ACCENT),
    "reconnecting": ("POŁĄCZENIE ZERWANE – ŁĄCZĘ PONOWNIE…", MUTED),
}

ROLE_STATION = Qt.UserRole + 1
ROLE_SONG = Qt.UserRole + 2
ROLE_PLAYING = Qt.UserRole + 3
ROLE_FAV = Qt.UserRole + 4  # ulubiona – według tego sortowana jest lista (ulubione na górze)
ROLE_MATCH = Qt.UserRole + 5  # dopasowanie do Polubionych na Spotify: [punkty, rodzaj, opis] albo None
MATCH_PILLS = {"now": "♥  TERAZ", "soon": "♥  ZA CHWILĘ", "artist": "TWÓJ WYKONAWCA", "hist": "CZĘSTO TWOJE"}
HISTORY_EVERY = 30  # s – co ile odczyt trafia do historii (kolejka obejmuje ok. 12 min, więc nic nie umyka)
HISTORY_SCORE_EVERY = 600  # s – co ile przeliczany jest ranking z historii
UPDATE_FIRST, UPDATE_EVERY = 10, 6 * 3600  # s – kiedy po starcie i co ile sprawdzana jest nowa wersja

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
    # katalog tymczasowy użytkownika (na macOS prywatny) – przez IPC można sterować mpv
    PIPE_NAME = PIPE_PATH = os.path.join(tempfile.gettempdir(), f"openfm-{os.getpid()}.sock")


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
QFrame#eq, QFrame#card {{ background: {PANEL}; border-radius: 14px; }}
QWidget#settings {{ background: {BG}; }}
QSlider::groove:vertical {{ background: #2a2a33; width: 4px; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {TEXT}; height: 16px; width: 16px; margin: 0 -6px; border-radius: 8px; }}
QSlider::handle:vertical:hover {{ background: {ACCENT_HI}; }}
QToolTip {{ background: {PANEL_HI}; color: {TEXT}; border: 1px solid #3a3a44; padding: 4px 8px; }}
QDialog {{ background: {BG}; }}
QDialog QLabel {{ color: {TEXT}; font-size: 10pt; }}
QDialog QPushButton {{ background: {PANEL}; border: 1px solid {PANEL_HI}; border-radius: 10px;
            padding: 8px 18px; color: {TEXT}; min-width: 70px; }}
QDialog QPushButton:hover {{ border: 1px solid #3a3a44; }}
QDialog QPushButton:default {{ background: {ACCENT}; border: 1px solid {ACCENT}; }}
QDialog QPushButton:disabled {{ color: #55555f; background: {PANEL}; border: 1px solid {PANEL_HI}; }}
QMenu {{ background: {PANEL}; border: 1px solid {PANEL_HI}; color: {TEXT}; padding: 4px; }}
QMenu::item {{ padding: 7px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {ROW_SEL}; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QMenu::separator {{ height: 1px; background: {PANEL_HI}; margin: 4px 8px; }}
"""


# ---------- odtwarzanie w tle ----------

class Bus(QObject):
    """Komunikaty z wątków w tle do okna (sygnały Qt są bezpieczne między wątkami)."""
    status = Signal(str)
    error = Signal(str)
    stations = Signal(object)
    playlists = Signal(object)
    fatal = Signal(str)
    spotify = Signal(object)  # wynik operacji na Spotify (dict)
    sp_token = Signal(str)  # nowy token odświeżania Spotify – do zapisania w ustawieniach
    liked = Signal(object)  # Polubione ze Spotify: [[artyści], tytuł]
    update = Signal(object)  # sprawdzanie i pobieranie nowej wersji aplikacji (dict)
    history = Signal(object)  # historia stacji pod Polubione: {id: (utworów, % Polubionych, % Twoich wykonawców)}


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

    def stop(self, wait=0):
        """wait – ile sekund najwyżej czekać, aż odtwarzacz naprawdę się zakończy (przed instalacją nowej wersji)."""
        with self.lock:
            proc = self.proc
            self._halt()
        if wait and proc is not None:
            try:
                proc.wait(wait)
            except subprocess.TimeoutExpired:
                proc.kill()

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
                    self.bus.error.emit("Nie znaleziono odtwarzacza – zainstaluj mpv" + (" (brew install mpv)." if MAC else ", ffplay lub VLC."))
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


# ---------- animacje ----------

def mix(a, b, t):
    """Kolor pośredni między a i b (t = 0…1)."""
    a, b = QColor(a), QColor(b)
    return QColor.fromRgbF(*(x + (y - x) * t for x, y in zip(a.getRgbF(), b.getRgbF())))


def alpha(color, a):
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


class Smooth(QObject):
    """Liczba, która płynnie dochodzi do zadanej wartości i przy każdej klatce odświeża widżet."""

    def __init__(self, widget, value=0.0, ms=220, curve=QEasingCurve.OutCubic):
        super().__init__(widget)
        self.widget = widget
        self.value = self.target = float(value)
        self.ms = ms
        self.anim = QVariantAnimation(self)
        self.anim.setEasingCurve(curve)
        self.anim.valueChanged.connect(self._step)

    def _step(self, v):
        self.value = float(v)
        self.widget.update()

    def to(self, target, ms=None):
        target = float(target)
        if target == self.target:
            return
        self.target = target
        self.anim.stop()
        self.anim.setDuration(self.ms if ms is None else ms)
        self.anim.setStartValue(self.value)
        self.anim.setEndValue(target)
        self.anim.start()

    def jump(self, value):
        self.anim.stop()
        self.value = self.target = float(value)
        self.widget.update()

    def resting(self, value=0.0):
        """Czy wartość stoi (i ma stać) w danym punkcie – wtedy zegar klatek można zatrzymać."""
        return self.value == self.target == value


class Ticker(QObject):
    """Zegar klatek dla animacji ciągłych (fale, widmo); chodzi tylko wtedy, gdy jest potrzebny."""

    def __init__(self, parent, callback, fps=60):
        super().__init__(parent)
        self.timer = QTimer(self, interval=max(1, round(1000 / fps)))
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(callback)

    def run(self, on):
        if on and not self.timer.isActive():
            self.timer.start()
        elif not on and self.timer.isActive():
            self.timer.stop()


# ---------- widżety ----------

class Logo(QWidget):
    """Logo Open FM rysowane wektorowo (ostre na każdym ekranie).
    Podczas grania kropka „oddycha”, a od tarczy rozchodzą się fale; przy łączeniu wokół tarczy krąży łuk."""
    SIZE, DISC = 130, 50

    def __init__(self):
        super().__init__()
        self.setFixedSize(self.SIZE, self.SIZE)
        self.t0 = time.monotonic()
        self.play = Smooth(self, ms=700)
        self.wait = Smooth(self, ms=300)
        self.ticker = Ticker(self, self._tick)

    def set_state(self, state):
        self.play.to(state == "playing")
        self.wait.to(state in ("connecting", "reconnecting"))
        self.ticker.run(True)

    def breath(self):
        """0…1 – wspólny „oddech” logo i poświaty w nagłówku."""
        return .5 + .5 * math.sin((time.monotonic() - self.t0) * 2 * math.pi / 1.6)

    def _tick(self):
        if self.play.resting() and self.wait.resting():
            self.ticker.run(False)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = time.monotonic() - self.t0
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self.DISC
        play, wait = self.play.value, self.wait.value

        if play > 0:  # fale rozchodzące się od tarczy
            p.setBrush(Qt.NoBrush)
            for k in range(3):
                ph = (t / 2.4 + k / 3) % 1
                p.setPen(QPen(alpha(ACCENT, (1 - ph) ** 2 * .65 * play), 2))
                rad = r + 1 + ph * (self.SIZE / 2 - r - 3)
                p.drawEllipse(c, rad, rad)

        beat = self.breath() * play
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawEllipse(c, r, r)
        p.setBrush(QColor("#000000"))
        p.drawEllipse(c, r * .65, r * .65)
        if beat > 0:  # miękka poświata wokół kropki
            g = QRadialGradient(c, r * .5)
            g.setColorAt(0, alpha(DOT_PULSE, .35 * beat))
            g.setColorAt(1, alpha(DOT_PULSE, 0))
            p.setBrush(g)
            p.drawEllipse(c, r * .5, r * .5)
        p.setBrush(mix(DOT_IDLE, DOT_PULSE, beat))
        dot = r * .2 * (1 + .14 * beat)
        p.drawEllipse(c, dot, dot)

        if wait > 0:  # łuk „łączę…”
            pen = QPen(alpha(ACCENT_HI, wait), 3)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            rad = r + 7
            start = -(t * 320) % 360
            span = 80 + 50 * math.sin(t * 2.6)
            p.drawArc(QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad), int(start * 16), int(span * 16))


class Snowball:
    """Śnieżka w nagłówku. state: roll – toczona po zaspie, held – w ręce, fly – leci, rest – leży na śniegu."""
    __slots__ = ("x", "y", "vx", "vy", "r", "turn", "state", "age")

    def __init__(self, x, y):
        self.x, self.y, self.vx, self.vy = x, y, 0.0, 0.0  # px, px/s
        self.r, self.turn = 2.0, 0.0  # promień; obrót (rad)
        self.state, self.age = "roll", 0.0  # age – s lotu


class Head(QFrame):
    """Nagłówek: podczas grania za logo świeci czerwona poświata, a pod tekstem tańczy widmo
    (dekoracyjne – kształtują je ustawienia equalizera). W tle zawsze pada delikatny śnieg
    i powoli zbiera się w niewysoką zaspę przy dolnej krawędzi. Kursor odsuwa płatki i rozgarnia zaspę.
    Z wciśniętym przyciskiem: przeciągnięcie po zaspie toczy śnieżkę, a leżącą śnieżkę można chwycić i rzucić."""
    BARS = 56
    FLAKES, FLAKE_EVERY = 160, 14  # najwięcej płatków; jeden płatek na tyle px szerokości
    SNOW_FPS, BALL_FPS = 25, 60  # spokojny śnieg; śnieżka w ręce i w locie
    FLAKE_R = 2.4  # px – promień największego płatka
    DRIFT, DRIFT_MAX = 96, 17.0  # punkty powierzchni zaspy; px – najwyższe miejsce, do którego sama narasta
    DRIFT_TOP = 18.0  # px – wyżej śnieg się nie spiętrzy, nawet zgarnięty kursorem
    DRIFT_ADD = 4.4  # px² śniegu z jednego płatka – pełna zaspa po kilku minutach
    PUSH_R, PUSH = 42.0, 26.0  # px – zasięg kursora i największe odsunięcie płatka
    PUFFS, SHARDS = 24, 70  # najwięcej płatków w powietrzu: wzbitych z zaspy; razem z odpryskami śnieżek
    BALLS, BALL_MIN, BALL_R = 3, 5.0, 16.0  # ile śnieżek naraz; px – najmniejsza, która się trzyma, i największa
    GRAVITY, THROW, BREAK = 900.0, 1800.0, 330.0  # px/s²; px/s – najszybszy rzut i uderzenie, które rozbija

    def __init__(self):
        super().__init__(objectName="head")
        self.logo = self.edge = None  # edge – widżet, przed którym kończy się widmo
        self.gains = [0] * len(EQ_BANDS)
        self.level = Smooth(self, ms=900, curve=QEasingCurve.InOutSine)
        self.ticker = Ticker(self, self._tick)
        rnd = random.Random(7)
        self.seeds = [(rnd.uniform(1.2, 3.6), rnd.uniform(0, 2 * math.pi), rnd.uniform(.7, 1.3))
                      for _ in range(self.BARS)]
        self.h = [0.0] * self.BARS
        self.t0 = time.monotonic()
        self.rnd = rnd
        self.flakes = []  # [x, y, promień, px/s, kołysanie px, rad/s, faza, kolor, odsunięcie x, y];
        # x i y jako część panelu (0…1), odsunięcie od kursora w px
        for _ in range(self.FLAKES):
            d = rnd.random() ** 1.8  # bliskość: 0 – daleki (mały, blady, wolny), 1 – bliski; dalekich jest więcej
            self.flakes.append([rnd.random(), rnd.random(), .7 + (self.FLAKE_R - .7) * d, rnd.uniform(9, 13) + 20 * d,
                                rnd.uniform(2, 5) + 5 * d, rnd.uniform(.5, 1.2), rnd.uniform(0, 2 * math.pi),
                                alpha("#e6ecff", .11 + .21 * d), 0.0, 0.0])
        a, b = rnd.uniform(0, 6), rnd.uniform(0, 6)  # pełna zaspa też jest nierówna: 9…17 px
        self.drift_cap = [self.DRIFT_MAX - 4 + 2.4 * math.sin(i * .13 + a) + 1.6 * math.sin(i * .31 + b)
                          for i in range(self.DRIFT)]
        self.drift = [0.0] * self.DRIFT  # px; punkty rozłożone równo na szerokości panelu
        self.drift_pm, self.drift_key = None, None  # gotowy obrazek i rozmiar panelu, dla którego powstał
        self.drift_dirty, self.drift_built = False, 0.0
        self.settle = 0.0  # s – jak długo rozgarnięta zaspa będzie się jeszcze wyrównywać
        self.puffs = []  # wzbite płatki: [x, y, vx, vy, promień, px² śniegu]
        self.balls = []
        self.hand = None  # śnieżka toczona albo trzymana
        self.trace = []  # ostatnie położenia ręki (czas, x, y) – z nich wynika prędkość rzutu
        self.burst = False  # czy lecą odpryski rozbitej śnieżki
        self.grip = None  # ustawiony kształt kursora
        self.puff_color = alpha("#e6ecff", .5)
        self.mouse = None  # poprzednie położenie kursora (None – nie ma z czego liczyć ruchu)
        self.pushed = False  # czy któryś płatek jest jeszcze odsunięty
        self.snow_t = 0.0  # czas śniegu – stoi, gdy okna nie widać
        self.snow_last = time.monotonic()
        self.snow = Ticker(self, self._snow_tick, fps=self.SNOW_FPS)

    # --- śnieg ---

    def _snow_check(self):
        """Śnieg pada tylko, gdy okno widać (nie jest ukryte, zminimalizowane ani całkiem zasłonięte)."""
        win = self.window()
        handle = win.windowHandle()
        on = self.isVisible() and not win.isMinimized() and handle is not None and handle.isExposed()
        if on and not self.snow.timer.isActive():
            self.mouse = None
            self.snow_last = time.monotonic()  # przerwa się nie liczy – płatki ruszają z miejsca, w którym stanęły
        if not on:
            self._let_go(False)
        self.snow.run(on)

    def showEvent(self, e):
        super().showEvent(e)
        for w in (self.window(), self.window().windowHandle()):  # Expose przychodzi do QWindow, nie do widżetu
            if w is not None:
                w.installEventFilter(self)
        self._snow_check()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._let_go(False)
        self.snow.run(False)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Expose, QEvent.WindowStateChange):
            self._snow_check()
        return False

    def _snow_tick(self):
        now = time.monotonic()
        dt = min(.1, now - self.snow_last)  # po uśpieniu komputera bez skoku
        self.snow_last = now
        self.snow_t += dt
        k = dt / (self.height() + 2 * self.FLAKE_R)
        seen = self._flakes_seen()
        trail = self._trail()
        trail_ok = self.mouse is not None  # okno jest aktywne
        if trail or self.pushed:
            self._push(trail, dt, seen)
        if self.hand and not (trail_ok and QApplication.mouseButtons() & Qt.LeftButton):
            self._let_go(False)  # okno straciło fokus albo puszczenie przycisku przepadło
        if trail and not self.hand and not self._ball_at(*trail[2:]):
            self._dig(*trail)
        if self.balls:
            self._move_balls(dt)
        if self.puffs:
            self._fly(dt)
        else:
            self.burst = False
        self._set_grip()
        self._set_pace()
        if self.settle > 0:
            self._level(dt)
        for i, f in enumerate(self.flakes):
            f[1] += f[3] * k
            if f[1] >= 1:  # spadł – dokłada się do zaspy i wraca nad panel w innym miejscu
                if i < seen:
                    self._land(f)
                f[1] -= 1
                f[8] = f[9] = 0.0
                f[0] = self.rnd.random()
        if not self.ticker.timer.isActive():  # podczas grania panel i tak odświeża _tick
            self.update()

    def _flakes_seen(self):
        return max(1, self.width() // self.FLAKE_EVERY)

    def _land(self, f):
        """Płatek dokłada się do zaspy tam, gdzie spadł (większy – więcej)."""
        self._deposit(f[0] * self.width() + f[4] * math.sin(self.snow_t * f[5] + f[6]) + f[8], self.DRIFT_ADD * f[2])

    def _deposit(self, x, amount):
        """Dokłada amount px² śniegu w miejscu x; im bliżej pełnej zaspy, tym wolniej."""
        w, last = max(1, self.width()), self.DRIFT - 1
        c = round(x / w * last)
        add = amount * last / w
        for i, part in ((c - 2, .1), (c - 1, .24), (c, .32), (c + 1, .24), (c + 2, .1)):
            if 0 <= i <= last and self.drift[i] < self.drift_cap[i]:
                cap = self.drift_cap[i]
                self.drift[i] = min(cap, self.drift[i] + add * part * (1.15 - (self.drift[i] / cap) ** 2))
                self.drift_dirty = True

    # kursor: położenie jest odczytywane raz na klatkę śniegu, a nie ze zdarzeń myszy – działa więc tak samo
    # nad przyciskami i napisami, a one dostają swoje kliknięcia i podpowiedzi bez zmian

    def _trail(self):
        """Odcinek (x0, y0, x1, y1), który kursor przebył od poprzedniej klatki, przycięty do panelu, albo None."""
        if not self.isActiveWindow():
            self.mouse = None
            return None
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        x1, y1 = pos.x(), pos.y()
        x0, y0 = self.mouse or (x1, y1)
        self.mouse = (x1, y1)
        a, b, dx, dy = 0.0, 1.0, x1 - x0, y1 - y0
        for d, q in ((-dx, x0), (dx, self.width() - x0), (-dy, y0), (dy, self.height() - y0)):
            if d == 0:
                if q < 0:
                    return None
            elif d < 0:
                a = max(a, q / d)
            else:
                b = min(b, q / d)
        return (x0 + a * dx, y0 + a * dy, x0 + b * dx, y0 + b * dy) if a <= b else None

    def _push(self, trail, dt, seen):
        """Płatki przy drodze kursora płynnie się odsuwają, a gdy odjedzie – wracają na swój tor."""
        w, h, t = self.width(), self.height() + 2 * self.FLAKE_R, self.snow_t
        away, back = 1 - math.exp(-dt * 9), 1 - math.exp(-dt * 2.5)
        self.pushed = False
        if trail:
            x0, y0, x1, y1 = trail
            dx, dy = x1 - x0, y1 - y0
            len2 = dx * dx + dy * dy
        for f in self.flakes[:seen]:
            tx = ty = 0.0
            if trail:
                x = f[0] * w + f[4] * math.sin(t * f[5] + f[6])
                y = f[1] * h - self.FLAKE_R
                s = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / len2)) if len2 else 0.0
                ex, ey = x - x0 - s * dx, y - y0 - s * dy
                dist = math.hypot(ex, ey)
                if dist < self.PUSH_R:
                    force = self.PUSH * (1 - dist / self.PUSH_R) / max(dist, 4.0)  # bez szarpnięć tuż przy kursorze
                    tx, ty = ex * force, ey * force
            if tx or ty or f[8] or f[9]:
                k = away if tx or ty else back
                f[8] += (tx - f[8]) * k
                f[9] += (ty - f[9]) * k
                if not (tx or ty) and abs(f[8]) + abs(f[9]) < .05:
                    f[8] = f[9] = 0.0
                else:
                    self.pushed = True

    def _dig(self, x0, y0, x1, y1):
        """Kursor żłobi w zaspie rowek wzdłuż całej swojej drogi; część śniegu trafia na boki, część się wzbija."""
        k, h, last = self._drift_scale(), self.height(), self.DRIFT - 1
        if abs(x1 - x0) + abs(y1 - y0) < 1 or max(y0, y1) < h - self.DRIFT_TOP * k - 6 or k <= 0:
            return
        step = self.width() / last
        r = max(16.0, 1.6 * step)
        lo, hi = min(x0, x1), max(x0, x1)
        first, end = max(0, math.ceil((lo - r) / step)), min(last, int((hi + r) / step))
        gone = 0.0
        for i in range(first, end + 1):
            x = i * step
            c = max(lo, min(hi, x))
            y = y0 + (y1 - y0) * (c - x0) / (x1 - x0) if x1 != x0 else max(y0, y1)
            floor = max(1.5, (h - y) / k - 5) + 14 * ((x - c) / r) ** 2
            if self.drift[i] > floor:
                cut = (self.drift[i] - floor) * .6
                self.drift[i] -= cut
                gone += cut
        if gone < .05:
            return
        ahead = .5 + .3 * max(-1.0, min(1.0, (x1 - x0) / 8))  # więcej śniegu ląduje po stronie, w którą jedzie kursor
        for start, way, part in ((end + 1, 1, ahead), (first - 1, -1, 1 - ahead)):
            for j, share in enumerate((.35, .3, .2, .15)):
                i = start + way * j
                if 0 <= i <= last and self.drift[i] < self.DRIFT_TOP:
                    self.drift[i] = min(self.DRIFT_TOP, self.drift[i] + gone * .7 * part * share)
        rnd = self.rnd
        for _ in range(min(self.PUFFS - len(self.puffs), 3, math.ceil(gone / 3))):
            x = rnd.uniform(lo, hi)
            i = max(0, min(last, round(x / step)))
            self.puffs.append([x, h - self.drift[i] * k - 1, rnd.uniform(-22, 22) + max(-40.0, min(40.0, x1 - x0)),
                               rnd.uniform(-85, -40), rnd.uniform(.8, 1.7), self.DRIFT_ADD])
        self.settle = 30.0
        self.drift_dirty, self.drift_built = True, 0.0  # dołek ma być widać od razu

    def _fly(self, dt):
        """Wzbite płatki lecą łukiem i wracają do zaspy."""
        k, h, last, w = self._drift_scale(), self.height(), self.DRIFT - 1, max(1, self.width())
        fly = []
        for q in self.puffs:
            q[3] += 150 * dt
            q[0] += q[2] * dt
            q[1] += q[3] * dt
            if not 0 <= q[0] <= w:  # odprysk odbija się od boku panelu
                q[0], q[2] = max(0.0, min(float(w), q[0])), -.3 * q[2]
            i = max(0, min(last, round(q[0] / w * last)))
            if q[3] > 0 and q[1] >= h - self.drift[i] * k:
                self._deposit(q[0], q[5])
            else:
                fly.append(q)
        self.puffs = fly

    # śnieżka: Head dostaje tylko te naciśnięcia, których nie przyjęły przyciski (napisy i logo je przepuszczają)

    def _surface(self, x):
        """Wysokość (y) powierzchni śniegu w miejscu x."""
        last = self.DRIFT - 1
        i = max(0, min(last, round(x / max(1, self.width()) * last)))
        return self.height() - self.drift[i] * self._drift_scale()

    def _ball_at(self, x, y):
        near = [(math.hypot(b.x - x, b.y - y), i) for i, b in enumerate(self.balls) if b is not self.hand]
        d, i = min(near, default=(0, None))
        return self.balls[i] if i is not None and d <= self.balls[i].r + 5 else None

    def _on_button(self, x, y):
        """Czy w tym miejscu jest przycisk – także wyłączony, bo taki przepuszcza naciśnięcia do panelu."""
        return isinstance(self.childAt(round(x), round(y)), QAbstractButton)

    def mousePressEvent(self, e):
        x, y = e.position().x(), e.position().y()
        if e.button() != Qt.LeftButton or self.hand or self._on_button(x, y):
            e.ignore()
            return
        ball = self._ball_at(x, y)
        if ball:
            ball.state = "held"
        elif y >= min(self._surface(x) - 4, self.height() - 10):
            ball = Snowball(x, y)
            self.balls.append(ball)
        else:
            e.ignore()
            return
        self.hand = ball
        self.trace = [(time.monotonic(), x, y)]
        self._set_grip()
        self._set_pace()

    def mouseMoveEvent(self, e):
        if not self.hand:
            e.ignore()
            return
        self.trace = self.trace[-15:] + [(time.monotonic(), e.position().x(), e.position().y())]

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or not self.hand:
            e.ignore()
            return
        self.mouseMoveEvent(e)
        self._let_go(True)

    def _let_go(self, throw):
        """Koniec trzymania: rzut z prędkością ręki z ostatniej 0,1 s albo (throw=False) zwykłe upuszczenie."""
        b, self.hand = self.hand, None
        if b is None:
            return
        if b.state == "roll":
            if b.r < self.BALL_MIN:
                self._smash(b, 0, 0)  # za mało śniegu – rozsypuje się
            else:
                b.state = "rest"
        else:
            b.state, b.age, b.vx, b.vy = "fly", 0.0, 0.0, 0.0
            now = time.monotonic()
            last = [s for s in self.trace if now - s[0] < .1]
            if throw and len(last) > 1:
                (t0, x0, y0), (t1, x1, y1) = last[0], last[-1]
                b.vx, b.vy = (x1 - x0) / max(.016, t1 - t0), (y1 - y0) / max(.016, t1 - t0)
                k = min(1.0, self.THROW / max(1.0, math.hypot(b.vx, b.vy)))
                b.vx, b.vy = b.vx * k, b.vy * k
        self.trace = []
        self._set_grip()

    def _set_grip(self):
        """Rączka nad śnieżką, zaciśnięta – gdy jest w ręce."""
        shape = None
        if self.hand:
            shape = Qt.ClosedHandCursor
        elif self.balls and self.mouse and self._ball_at(*self.mouse) and not self._on_button(*self.mouse):
            shape = Qt.OpenHandCursor
        if shape != self.grip:
            self.grip = shape
            self.unsetCursor() if shape is None else self.setCursor(shape)

    def _set_pace(self):
        """Więcej klatek tylko wtedy, gdy śnieżka jest w ręce, leci albo właśnie się rozbiła."""
        fast = self.burst or any(b.state != "rest" for b in self.balls)
        ms = round(1000 / (self.BALL_FPS if fast else self.SNOW_FPS))
        if self.snow.timer.interval() != ms:
            self.snow.timer.setInterval(ms)

    def _obstacles(self):
        """Tarcza logo i przyciski jako koła (x, y, promień) – śnieżka ich nie przenika."""
        out = []
        if self.logo is not None:
            c = self.logo.geometry().center()
            out.append((c.x(), c.y(), self.logo.DISC))
        for b in self.findChildren(QAbstractButton, options=Qt.FindDirectChildrenOnly):
            g = b.geometry()
            out.append((g.center().x(), g.center().y(), min(g.width(), g.height()) / 2))
        return out

    def _move_balls(self, dt):
        w, h = self.width(), self.height()
        for b in list(self.balls):
            if b not in self.balls:  # rozsypała się przed chwilą, robiąc miejsce nowej
                continue
            if b.state == "roll":
                self._roll(b)
            if b.state == "held":
                _, x, y = self.trace[-1]
                for ox, oy, r in self._obstacles():  # zsuwa się po logo i przyciskach, zamiast chować się za nimi
                    d = math.hypot(x - ox, y - oy)
                    if d < r + b.r:
                        nx, ny = ((x - ox) / d, (y - oy) / d) if d > .5 else (0.0, -1.0)
                        x, y = ox + nx * (r + b.r), oy + ny * (r + b.r)
                x = max(b.r, min(w - b.r, x))
                b.x, b.y = x, max(b.r, min(self._surface(x) - .8 * b.r, y))
            elif b.state == "fly":
                self._throw_step(b, dt)
            else:  # leży: trzyma się powierzchni, także po zmianie rozmiaru okna
                b.x = max(b.r, min(w - b.r, b.x))
                b.y = self._surface(b.x) - .8 * b.r

    def _roll(self, b):
        """Toczenie: kulka zabiera część śniegu z drogi, którą przebyła, i od niego rośnie."""
        _, x, y = self.trace[-1]
        x = max(b.r, min(self.width() - b.r, x))
        moved = abs(x - b.x)
        if moved > .5:
            last = self.DRIFT - 1
            step, k = max(1, self.width()) / last, self._drift_scale()
            lo, hi = min(x, b.x) - .7 * b.r, max(x, b.x) + .7 * b.r
            part = .4 * min(1.0, moved / (1.4 * b.r + step))
            room = math.pi * (self.BALL_R ** 2 - b.r ** 2)  # px² śniegu, które jeszcze się zmieszczą
            snow = 0.0
            for i in range(max(0, math.ceil(lo / step)), min(last, int(hi / step)) + 1):
                cut = min(max(0.0, self.drift[i] - 1) * part, (room - snow) / (step * max(k, .01)))
                if cut > 0:
                    self.drift[i] -= cut
                    snow += cut * step * k
            if snow > 0:
                b.r = min(self.BALL_R, math.sqrt(b.r ** 2 + snow / math.pi))
                if b.r >= self.BALL_MIN and len(self.balls) > self.BALLS:
                    self._smash(self.balls[0], 0, 0)  # miejsce na nową robi najstarsza
                self.settle = 30.0
                self.drift_dirty, self.drift_built = True, 0.0
            b.turn += (x - b.x) / b.r
            b.x = x
        b.y = self._surface(b.x) - .8 * b.r
        if b.r >= self.BALL_MIN and y < b.y - b.r - 24:  # ręka poszła w górę – podnosi kulkę
            b.state = "held"

    def _throw_step(self, b, dt):
        """Lot małymi krokami (najwyżej 0,4 promienia), żeby nawet szybki rzut nie przeskoczył ściany."""
        w, h = self.width(), self.height()
        b.age += dt
        if b.age > 4:  # zaklinowała się między przyciskiem a ścianą
            self._smash(b, 0, 0)
            return
        n = math.ceil(max((math.hypot(b.vx, b.vy) + self.GRAVITY * dt) * dt / (.4 * b.r), 1))
        walls, s = self._obstacles(), dt / n
        for _ in range(n):
            b.vy += self.GRAVITY * s
            b.x += b.vx * s
            b.y += b.vy * s
            b.turn += b.vx * s / b.r
            hits = [(1, 0, b.r - b.x), (-1, 0, b.x + b.r - w), (0, 1, b.r - b.y)]  # normalna i głębokość
            for ox, oy, r in walls:
                d = math.hypot(b.x - ox, b.y - oy)
                nx, ny = ((b.x - ox) / d, (b.y - oy) / d) if d > .5 else (0.0, -1.0)
                hits.append((nx or .05, ny, r + b.r - d))  # .05: nie zostanie w równowadze na czubku
            for nx, ny, deep in hits:
                if deep <= 0:
                    continue
                b.x += nx * deep
                b.y += ny * deep
                speed = -(b.vx * nx + b.vy * ny)
                if speed > self.BREAK:
                    self._smash(b, nx, ny)
                    return
                if speed > 0:  # lekkie uderzenie – odbija się
                    b.vx += 1.25 * speed * nx
                    b.vy += 1.25 * speed * ny
            ground = self._surface(b.x) - .8 * b.r
            if b.y >= ground:
                b.y = ground
                if math.hypot(b.vx, b.vy) > self.BREAK:
                    self._smash(b, 0, -1)
                else:
                    b.state = "rest"
                return

    def _smash(self, b, nx, ny):
        """Śnieżka rozpryskuje się na płatki, odbite w stronę (nx, ny); po upadku wracają do zaspy."""
        self.balls.remove(b)
        rnd, w = self.rnd, self.width()
        n = min(self.SHARDS - len(self.puffs), round(4 + 1.6 * b.r))
        if n <= 0:
            return
        hit = min(1.0, math.hypot(b.vx, b.vy) / 900)
        dot = min(0.0, b.vx * nx + b.vy * ny)
        vx, vy = .25 * (b.vx - 1.6 * dot * nx), .25 * (b.vy - 1.6 * dot * ny)
        for _ in range(n):
            a, v, r = rnd.uniform(0, 2 * math.pi), rnd.uniform(15, 50 + 130 * hit), b.r * math.sqrt(rnd.random())
            self.puffs.append([max(0.0, min(float(w), b.x + r * math.cos(a))), b.y + r * math.sin(a),
                               vx + v * math.cos(a), vy + v * math.sin(a), rnd.uniform(.9, 2.8),
                               math.pi * b.r ** 2 * .7 / n])
        self.burst = True
        self.settle = 30.0

    def _paint_balls(self, p):
        for b in self.balls:
            c = QPointF(b.x, b.y)
            g = QRadialGradient(c - QPointF(b.r * .35, b.r * .4), b.r * 1.5)
            g.setColorAt(0, mix(PANEL, "#e6ecff", .92))
            g.setColorAt(1, mix(PANEL, "#e6ecff", .58))
            p.setBrush(g)
            p.drawEllipse(c, .94 * b.r, .94 * b.r)
            for a, r in ((0, .34), (.9, .25), (1.7, .36), (2.8, .28), (3.6, .37), (4.5, .24), (5.3, .33)):
                # grudki na brzegu: kulka nie jest idealnie okrągła i widać, że się toczy
                p.drawEllipse(c + QPointF(math.cos(a + b.turn), math.sin(a + b.turn)) * ((1.02 - r) * b.r),
                              r * b.r, r * b.r)

    def _level(self, dt):
        """Rozgarnięty śnieg powoli się osypuje: górki maleją, dołki się wypełniają."""
        self.settle -= dt
        d, k = self.drift, .5 * dt
        self.drift = [v + k * (d[max(0, i - 1)] + d[min(self.DRIFT - 1, i + 1)] - 2 * v) for i, v in enumerate(d)]
        self.drift_dirty = True

    def _drift_scale(self):
        return min(1.0, self.height() / 170)  # w niższym panelu zaspa jest odpowiednio niższa

    def _drift_image(self):
        """Obrazek zaspy – rysowany od nowa, gdy zmienił się rozmiar panelu albo śniegu przybyło (wtedy najwyżej
        4 razy na sekundę, bo przyrost i tak jest niewidoczny; po ruchu kursora od razu)."""
        dpr, now = self.devicePixelRatioF(), time.monotonic()
        key = (self.width(), self.height(), dpr)
        if self.drift_key != key or self.drift_dirty and now - self.drift_built > .25:
            self.drift_dirty, self.drift_built = False, now
            k, w = self._drift_scale(), self.width()
            step, h = w / (self.DRIFT - 1), math.ceil(self.DRIFT_TOP * k) + 1
            ys = [h - d * k for d in self.drift]
            path = QPainterPath(QPointF(0, h))
            path.lineTo(0, ys[0])
            for i in range(self.DRIFT - 1):  # łuki przez środki odcinków – powierzchnia bez załamań
                path.quadTo(i * step, ys[i], (i + .5) * step, (ys[i] + ys[i + 1]) / 2)
            path.lineTo(w, ys[-1])
            path.lineTo(w, h)
            path.closeSubpath()
            pm = QPixmap(math.ceil(w * dpr), math.ceil(h * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            g = QLinearGradient(0, h - self.DRIFT_MAX * k, 0, h)
            g.setColorAt(0, mix(PANEL, "#e6ecff", .46))
            g.setColorAt(1, mix(PANEL, "#e6ecff", .20))
            q = QPainter(pm)
            q.setRenderHint(QPainter.Antialiasing)
            q.fillPath(path, g)
            q.end()
            self.drift_pm, self.drift_key = pm, key
        return self.drift_pm

    def _paint_drift(self, p):
        """Zaspa jest nieprzezroczysta: chowa lądujące płatki i podstawy słupków widma, które z niej wyrastają."""
        pm = self._drift_image()
        p.drawPixmap(QPointF(0, self.height() - pm.deviceIndependentSize().height()), pm)
        p.setBrush(self.puff_color)
        for x, y, _, _, r, _ in self.puffs:
            p.drawEllipse(QPointF(x, y), r, r)

    def _paint_snow(self, p):
        w, h, t, r0 = self.width(), self.height() + 2 * self.FLAKE_R, self.snow_t, self.FLAKE_R
        for x, y, r, _, sway, freq, ph, color, ox, oy in self.flakes[:self._flakes_seen()]:
            p.setBrush(color)
            p.drawEllipse(QPointF(x * w + sway * math.sin(t * freq + ph) + ox, y * h - r0 + oy), r, r)

    # --- poświata i widmo ---

    def set_state(self, state):
        self.level.to(state == "playing")
        self.ticker.run(True)

    def _gain(self, pos):
        """Wzmocnienie EQ (dB) w miejscu pos = 0…1 osi częstotliwości (pasma są co oktawę)."""
        x = pos * (len(self.gains) - 1)
        i = min(int(x), len(self.gains) - 2)
        return self.gains[i] + (self.gains[i + 1] - self.gains[i]) * (x - i)

    def _tick(self):
        t = time.monotonic() - self.t0
        lvl = self.level.value
        kick = max(0.0, math.sin(t * 2 * math.pi * 2.0)) ** 8  # „stopa” ok. 120 BPM
        for i, (f, ph, amp) in enumerate(self.seeds):
            pos = i / (self.BARS - 1)
            n = .5 + .5 * math.sin(t * f * 2.1 + ph) * math.cos(t * f * .73 + ph * 2)
            target = (.18 + .55 * n * amp * (1 - .45 * pos) + .45 * kick * (1 - pos) ** 2)
            target = max(0.0, min(1.0, target * (1 + self._gain(pos) / 16))) * lvl
            self.h[i] += (target - self.h[i]) * (.5 if target > self.h[i] else .12)
        if self.level.resting() and max(self.h) < .005:
            self.h = [0.0] * self.BARS
            self.ticker.run(False)
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        self._paint_snow(p)
        lvl = self.level.value
        if (lvl > 0 or max(self.h) > 0) and self.logo is not None:
            self._paint_music(p, lvl)
        self._paint_balls(p)
        self._paint_drift(p)

    def _paint_music(self, p, lvl):
        c = QPointF(self.logo.geometry().center())
        glow = lvl * (.75 + .25 * self.logo.breath())
        g = QRadialGradient(c, 190)
        g.setColorAt(0, alpha(ACCENT, .22 * glow))
        g.setColorAt(.5, alpha(ACCENT, .06 * glow))
        g.setColorAt(1, alpha(ACCENT, 0))
        p.setBrush(g)
        p.drawRect(self.rect())

        x0 = self.logo.geometry().right() + 22
        x1 = self.edge.geometry().left() - 22
        if x1 - x0 < 60:
            return
        step = (x1 - x0) / self.BARS
        k = self._drift_scale()
        snow = sum(self.drift) / self.DRIFT * k
        # słupki stoją na zaspie, więc są przy niej trochę niższe – nie wchodzą na tekst
        bw, top_h, bottom = max(2.0, step * .55), 30.0 - .4 * snow, self.height() - snow
        grad = QLinearGradient(0, bottom - top_h, 0, bottom)
        grad.setColorAt(0, alpha(ACCENT_HI, .30))
        grad.setColorAt(1, alpha(ACCENT, .05))
        p.setBrush(grad)
        for i, h in enumerate(self.h):
            hh = 2 + h * top_h
            x = x0 + i * step + (step - bw) / 2
            y = self.height() - self.drift[round((x + bw / 2) / self.width() * (self.DRIFT - 1))] * k
            p.drawRoundedRect(QRectF(x, y - hh, bw, hh + 3), bw / 2, bw / 2)


class PlayButton(QAbstractButton):
    """Okrągły przycisk: rośnie po najechaniu, wciska się przy kliknięciu, trójkąt płynnie zmienia się w kwadrat."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(68, 68)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.playing = False
        self.hover = Smooth(self, ms=160)
        self.press = Smooth(self, ms=90)
        self.morph = Smooth(self, ms=320, curve=QEasingCurve.InOutCubic)

    def set_playing(self, on):
        self.playing = on
        self.morph.to(on)

    def enterEvent(self, e):
        self.hover.to(1)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.hover.to(0)
        self.press.to(0)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self.press.to(1)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self.press.to(0, ms=260)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        m = w / 2
        s = 1 + .055 * self.hover.value - .09 * self.press.value
        p.translate(m, m)
        p.scale(s, s)
        p.translate(-m, -m)
        p.setPen(Qt.NoPen)
        p.setBrush(mix(ACCENT, ACCENT_HI, self.hover.value))
        p.drawEllipse(QRectF(2, 2, w - 4, w - 4))

        # trójkąt (play) i kwadrat (stop) jako 4 punkty – wierzchołek trójkąta rozdziela się na dwa rogi
        u, k = w * .17, self.morph.value
        q = u * .84
        tri = [(m - u * .6, m - u * 1.05), (m + u * 1.2, m), (m + u * 1.2, m), (m - u * .6, m + u * 1.05)]
        sq = [(m - q, m - q), (m + q, m - q), (m + q, m + q), (m - q, m + q)]
        path = QPainterPath()
        for i, ((ax, ay), (bx, by)) in enumerate(zip(tri, sq)):
            pt = QPointF(ax + (bx - ax) * k, ay + (by - ay) * k)
            path.lineTo(pt) if i else path.moveTo(pt)
        path.closeSubpath()
        pen = QPen(QColor("white"), u * .3)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QColor("white"))
        p.drawPath(path)


def heart_path(cx, cy, s):
    """Serce o „promieniu” s wokół (cx, cy)."""
    pts = [(-.2, .6, -1, .1, -1, -.3), (-1, -.8, -.35, -1, 0, -.55),
           (.35, -1, 1, -.8, 1, -.3), (1, .1, .2, .6, 0, .8)]
    path = QPainterPath(QPointF(cx, cy + .8 * s))
    for x1, y1, x2, y2, x3, y3 in pts:
        path.cubicTo(cx + x1 * s, cy + y1 * s, cx + x2 * s, cy + y2 * s, cx + x3 * s, cy + y3 * s)
    return path


class HeartButton(QAbstractButton):
    """Serce „dodaj do Polubionych na Spotify”: kontur → zielone wypełnienie z podskokiem;
    podczas pracy (logowanie, wyszukiwanie) kontur pulsuje."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(48, 48)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.liked = False
        self.busy = False
        self.fill = Smooth(self, ms=260)
        self.hover = Smooth(self, ms=160)
        self.pop = Smooth(self, ms=520)
        self.pulse = Ticker(self, self.update, fps=30)
        self.t0 = time.monotonic()

    def set_liked(self, on, animate=True):
        if on and not self.liked and animate:
            self.pop.jump(1)
            self.pop.to(0)
        self.liked = on
        self.fill.to(on) if animate else self.fill.jump(on)

    def set_busy(self, on):
        self.busy = on
        self.pulse.run(on)
        self.update()

    def enterEvent(self, e):
        self.hover.to(1)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.hover.to(0)
        super().leaveEvent(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        self.update()  # wyszarzenie po setEnabled

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        c = QPointF(w / 2, h / 2)
        hov = self.hover.value if self.isEnabled() else 0
        if hov > 0:
            p.setPen(Qt.NoPen)
            p.setBrush(alpha(PANEL_HI, hov))
            p.drawEllipse(c, w / 2 - 1, h / 2 - 1)
        v = self.pop.value
        if 0 < v < 1:  # przy polubieniu z serca rozpryskują się kropki
            k = 1 - v
            p.setPen(Qt.NoPen)
            for i in range(8):
                a = i * math.pi / 4 + math.pi / 8
                d = 9 + 13 * k
                p.setBrush(alpha(SPOTIFY if i % 2 else ACCENT_HI, v * 1.4))
                p.drawEllipse(QPointF(c.x() + d * math.cos(a), c.y() + d * math.sin(a)), 2.2 * v + .4, 2.2 * v + .4)
        s = 11 * (1 + 1.4 * v * (1 - v))  # podskok przy polubieniu
        path = heart_path(c.x(), c.y() + 1, s)
        fill = self.fill.value
        if not self.isEnabled():
            line = QColor("#3a3a44")
        elif self.busy:
            line = alpha(TEXT, .35 + .65 * (.5 + .5 * math.sin((time.monotonic() - self.t0) * 6)))
        else:
            line = mix(mix(MUTED, TEXT, hov), SPOTIFY, fill)
        pen = QPen(line, 2)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(alpha(SPOTIFY, fill) if fill > 0 else Qt.NoBrush)
        p.drawPath(path)


def bookmark_path(c, s):
    """Zakładka (wstążka z wcięciem na dole) wokół punktu c, wysokość ok. 2s."""
    hw, top, bottom, notch = s * .62, c.y() - s * .92, c.y() + s * .95, c.y() + s * .42
    path = QPainterPath(QPointF(c.x() - hw, bottom))
    path.lineTo(QPointF(c.x() - hw, top + s * .18))
    path.quadTo(QPointF(c.x() - hw, top), QPointF(c.x() - hw + s * .18, top))
    path.lineTo(QPointF(c.x() + hw - s * .18, top))
    path.quadTo(QPointF(c.x() + hw, top), QPointF(c.x() + hw, top + s * .18))
    path.lineTo(QPointF(c.x() + hw, bottom))
    path.lineTo(QPointF(c.x(), notch))
    path.closeSubpath()
    return path


def draw_bookmark(p, c, s, m, color, width=1.7):
    """Ikonka zakładki: m = 0 – sam kontur (niezapisana), m = 1 – wypełniona (zapisana);
    wartości pośrednie – wypełnienie podnosi się od dołu."""
    path = bookmark_path(c, s)
    if m > 0:
        r = path.boundingRect()
        p.save()
        p.setClipRect(QRectF(r.left() - 2, r.bottom() - r.height() * m, r.width() + 4, r.height() * m + 2))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawPath(path)
        p.restore()
    pen = QPen(color, width)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)


def heart_icon(color, filled, size=40):
    """Pixmapa z sercem (do przycisku „Dla Ciebie”)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), size / 14)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(QColor(color) if filled else Qt.NoBrush)
    p.drawPath(heart_path(size / 2, size / 2 + 1, size * .36))
    p.end()
    return pm


def bookmark_icon(m, color, size=40):
    """Pixmapa z zakładką (do przycisku filtra)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    draw_bookmark(p, QPointF(size / 2, size / 2), size * .38, m, QColor(color), width=size / 14)
    p.end()
    return pm


class SpotifyDialog(QDialog):
    """Jednorazowa konfiguracja: Client ID własnej aplikacji Spotify."""

    def __init__(self, parent, client_id=""):
        super().__init__(parent)
        self.setWindowTitle("Spotify – Polubione utwory")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        info = QLabel(
            "Żeby serce dodawało grany utwór do <b>Polubionych</b> na Spotify, potrzebny jest Client ID "
            "Twojej własnej aplikacji Spotify (jednorazowo, za darmo):<ol style='margin-left:-20px'>"
            f"<li>Wejdź na <a style='color:{SPOTIFY}' href='{spotify.DASHBOARD}'>developer.spotify.com/dashboard</a>"
            " i kliknij <i>Create app</i>.</li>"
            f"<li>Jako <i>Redirect URI</i> wpisz <b>{spotify.REDIRECT}</b>, zaznacz <i>Web API</i> i zapisz.</li>"
            "<li>Skopiuj <i>Client ID</i> z ustawień aplikacji i wklej poniżej.</li></ol>"
            f"<span style='color:{MUTED}'>Potem przy pierwszym kliknięciu serca otworzy się przeglądarka "
            "z logowaniem do Spotify.</span>")
        info.setWordWrap(True)
        info.setTextFormat(Qt.RichText)
        info.setOpenExternalLinks(True)
        info.setTextInteractionFlags(Qt.TextBrowserInteraction)
        lay.addWidget(info)
        self.edit = QLineEdit(client_id)
        self.edit.setPlaceholderText("Client ID (32 znaki)")
        lay.addWidget(self.edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText("Anuluj")
        self.ok = buttons.button(QDialogButtonBox.Ok)
        self.ok.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.edit.textChanged.connect(lambda t: self.ok.setEnabled(spotify.valid_client_id(t)))
        self.ok.setEnabled(spotify.valid_client_id(client_id))

    def client_id(self):
        return self.edit.text().strip()


class ElidedLabel(QLabel):
    """Etykieta, która zamiast rozpychać okno skraca tekst wielokropkiem – albo (marquee=True) powoli go przewija.
    Zmiana tekstu jest animowana (stary odpływa w górę, nowy wjeżdża od dołu), a zmiana koloru płynna."""
    PAUSE, SPEED = 2.2, 32.0  # s postoju na końcach przewijania, px/s

    def __init__(self, color, size, bold=False, spacing=0, marquee=False):
        super().__init__()
        f = QFont(FONT, size)
        f.setBold(bold)
        if spacing:
            f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
        self.setFont(f)
        self.color = self.old_color = QColor(color)
        self.tint = Smooth(self, 1, ms=350)
        self.old = ""
        self.swap = Smooth(self, 1, ms=420)
        self.marquee = marquee
        self.scroll = Ticker(self, self.update)
        self.m0 = time.monotonic()

    def setText(self, text):
        old = self.text()
        if text == old:
            return
        super().setText(text)
        if self.isVisible():
            self.old = old
            self.swap.jump(0)
            self.swap.to(1)
        self.m0 = time.monotonic() + self.swap.ms / 1000
        self._check_scroll()

    def set_color(self, color):
        color = QColor(color)
        if color == self.color:
            return
        self.old_color = mix(self.old_color, self.color, self.tint.value)
        self.color = color
        self.tint.jump(0)
        self.tint.to(1)

    def _overflow(self):
        return QFontMetrics(self.font()).horizontalAdvance(self.text()) - self.width()

    def _check_scroll(self):
        self.scroll.run(self.marquee and self.isVisible() and self._overflow() > 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._check_scroll()

    def showEvent(self, e):
        super().showEvent(e)
        self._check_scroll()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.scroll.run(False)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def _offset(self, over):
        """Przesunięcie tekstu: postój – płynnie do końca – postój – płynnie z powrotem."""
        travel = over / self.SPEED
        x = max(0.0, time.monotonic() - self.m0) % (2 * self.PAUSE + 2 * travel)
        if x < self.PAUSE:
            return 0.0
        x -= self.PAUSE
        if x < travel:
            return smoothstep(x / travel) * over
        x -= travel
        if x < self.PAUSE:
            return float(over)
        return (1 - smoothstep((x - self.PAUSE) / travel)) * over

    def _draw(self, p, text, color, opacity, dy):
        if not text or opacity <= 0:
            return
        p.setOpacity(opacity)
        p.setPen(color)
        p.setFont(self.font())
        text = QFontMetrics(self.font()).elidedText(text, Qt.ElideRight, self.width())
        p.drawText(QRectF(self.rect()).translated(0, dy), Qt.AlignVCenter | Qt.AlignLeft, text)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        color = mix(self.old_color, self.color, self.tint.value)
        s, h = self.swap.value, self.height()
        if s < 1:
            self._draw(p, self.old, color, 1 - s, -h * .5 * s)
            self._draw(p, self.text(), color, s, h * .5 * (1 - s))
            return
        over = self._overflow()
        if not (self.marquee and over > 0):
            self._draw(p, self.text(), color, 1, 0)
            return
        # przewijanie: rysuj na boku i wygaszaj brzegi, za którymi coś jest schowane
        off = self._offset(over)
        dpr = self.devicePixelRatioF()
        pm = QPixmap(self.size() * dpr)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        q = QPainter(pm)
        q.setRenderHint(QPainter.TextAntialiasing)
        q.setPen(color)
        q.setFont(self.font())
        w = self.width()
        q.drawText(QRectF(-off, 0, w + over + 4, h), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        fade = min(28.0, w / 5)
        g = QLinearGradient(0, 0, w, 0)
        g.setColorAt(0, alpha("black", 1 - min(1.0, off / fade)))
        g.setColorAt(fade / w, QColor("black"))
        g.setColorAt(1 - fade / w, QColor("black"))
        g.setColorAt(1, alpha("black", 1 - min(1.0, (over - off) / fade)))
        q.fillRect(QRectF(0, 0, w, h), g)
        q.end()
        p.drawPixmap(0, 0, pm)


class StationDelegate(QStyledItemDelegate):
    NAME_FONT = QFont(FONT, 11)
    SONG_FONT = QFont(FONT, 10)
    PILL_FONT = QFont(FONT, 7, QFont.Bold)

    ROW = 44

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.state = "idle"  # stan odtwarzania – przy granej stacji: kropka, pulsująca kropka albo słupki
        self.t0 = time.monotonic()

    def sizeHint(self, option, index):
        return QSize(0, self.ROW)

    def _marker(self, p, x, cy):
        p.setPen(Qt.NoPen)
        t = time.monotonic() - self.t0
        if self.state == "playing":  # trzy podskakujące słupki
            p.setBrush(QColor(ACCENT_HI))
            for k in range(3):
                v = .5 + .3 * math.sin(t * (6.1 + 1.9 * k) + k * 2.1) + .2 * math.sin(t * (2.3 + .8 * k) + k)
                hh = 3 + 11 * max(0.0, min(1.0, v))
                p.drawRoundedRect(QRectF(x - 1 + k * 4.5, cy + 7 - hh, 3, hh), 1.5, 1.5)
        elif self.state in ("connecting", "reconnecting"):
            p.setBrush(alpha(ACCENT, .35 + .65 * (.5 + .5 * math.sin(t * 7))))
            p.drawEllipse(QPointF(x + 3, cy), 3.5, 3.5)
        else:
            p.setBrush(QColor(ACCENT))
            p.drawEllipse(QPointF(x + 3, cy), 3.5, 3.5)

    @staticmethod
    def icon_rect(rect):
        """Pole zakładki „ulubiona” przy prawej krawędzi wiersza."""
        r = QRectF(rect).adjusted(2, 2, -2, -2)
        return QRectF(r.right() - 42, r.center().y() - 16, 32, 32)

    def _bookmark(self, p, rect, sid, hov):
        v = self.view
        fav = sid in v.favs
        over = v.icon_hover == sid
        vis = 1.0 if fav else hov * (.45 + .55 * over)
        pop = v.fx_phase(sid, "pop")  # 0…1 po zapisaniu / usunięciu, inaczej None
        if vis <= 0 and pop is None:
            return
        r = self.icon_rect(rect)
        c = r.center()
        if over:  # okrągłe tło pod kursorem
            p.setPen(Qt.NoPen)
            p.setBrush(alpha("#ffffff", .07))
            p.drawEllipse(c, 15, 15)
        s = 8.0
        m = 1.0 if fav else 0.0
        if pop is not None:
            m = smoothstep(min(1.0, pop * 1.5))
            m = m if fav else 1 - m  # wypełnienie podnosi się / opada
            s *= 1 + .35 * math.sin(math.pi * min(1.0, pop * 1.4)) * (1 - pop)  # podskok
            if fav:  # przy zapisaniu od ikonki rozchodzi się pierścień
                k = 1 - (1 - pop) ** 3
                p.setPen(QPen(alpha(FAV, .55 * (1 - pop)), 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(c, 6 + 14 * k, 6 + 14 * k)
        p.setOpacity(p.opacity() * (1.0 if pop is not None else vis))
        draw_bookmark(p, c, s, m, QColor(FAV) if fav else mix(MUTED, TEXT, over))

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        station = idx.data(ROLE_STATION)
        sid = str(station["id"])
        v = self.view
        a = v.reveal(opt.rect.top())
        if a < 1:  # wiersze wjeżdżają po kolei po wczytaniu listy
            p.setOpacity(a)
            p.translate(24 * (1 - a), 0)
        dy, ap = v.fx_offset(sid)
        if dy or ap < 1:  # wiersz przejeżdża na nowe miejsce albo właśnie się pojawił
            p.setOpacity(p.opacity() * ap)
            p.translate(18 * (1 - ap), dy)
        r = QRectF(opt.rect).adjusted(2, 2, -2, -2)
        playing = bool(idx.data(ROLE_PLAYING))
        # podświetlenia i wciśnięcie płynnie dochodzą do stanu z Qt (animuje je StationList)
        hov = v.fx_track(sid, "hover", bool(opt.state & QStyle.State_MouseOver))
        sel = v.fx_track(sid, "sel", bool(opt.state & QStyle.State_Selected))
        press = v.fx_value(sid, "press")
        if press > 0:  # wiersz lekko się „wciska”
            k = 1 - .025 * press
            p.translate(r.center())
            p.scale(k, k)
            p.translate(-r.center())
        shape = QPainterPath()
        shape.addRoundedRect(r, 10, 10)
        p.setPen(Qt.NoPen)
        if hov > 0:
            p.setBrush(alpha(PANEL_HI, hov))
            p.drawPath(shape)
        if sel > 0:
            p.setBrush(alpha(ROW_SEL, sel))
            p.drawPath(shape)
            bar = (r.height() - 20) * smoothstep(sel)  # czerwony pasek przy zaznaczonym wierszu
            p.setBrush(alpha(ACCENT, sel))
            p.drawRoundedRect(QRectF(r.left() + 3, r.center().y() - bar / 2, 3, bar), 1.5, 1.5)
        glow = v.fx_phase(sid, "glow")  # rozbłysk wiersza po przeniesieniu (ulubione)
        if glow is not None:
            p.setBrush(alpha(FAV, .16 * (1 - glow)))
            p.drawPath(shape)
        rip = v.fx_ripple(sid)  # fala od miejsca kliknięcia
        if rip is not None:
            k, pt = rip
            e = 1 - (1 - k) ** 3
            p.save()
            p.setClipPath(shape)
            g = QRadialGradient(pt, max(1.0, r.width() * 1.05 * e))
            g.setColorAt(0, alpha(ACCENT, .30 * (1 - k)))
            g.setColorAt(.8, alpha(ACCENT, .16 * (1 - k)))
            g.setColorAt(1, alpha(ACCENT, 0))
            p.setBrush(g)
            p.drawEllipse(pt, r.width() * 1.05 * e, r.width() * 1.05 * e)
            p.restore()

        x = r.left() + 16
        if playing:  # znacznik granej stacji
            self._marker(p, x, r.center().y())
        x += 16

        name_w = min(320.0, r.width() * .42)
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
            sx = x + name_w + 12
            end = r.right() - 50  # miejsce na zakładkę
            match = idx.data(ROLE_MATCH)
            kind = match[1] if match else None
            badge = v.fx_change(sid, "badge", kind)
            if kind in MATCH_PILLS:  # plakietka „♥ TERAZ” / „♥ ZA CHWILĘ” / „TWÓJ WYKONAWCA”
                label = MATCH_PILLS[kind]
                pw = QFontMetrics(self.PILL_FONT).horizontalAdvance(label) + 16
                pill = QRectF(sx, r.center().y() - 9, pw, 18)
                p.save()
                if badge is not None:  # nowa plakietka wskakuje z lekkim podskokiem
                    k = badge[0]
                    s = .55 + .45 * (1 - (1 - k) ** 3) + .18 * math.sin(math.pi * k) * (1 - k)
                    p.setOpacity(p.opacity() * min(1.0, k * 2.5))
                    p.translate(pill.center())
                    p.scale(s, s)
                    p.translate(-pill.center())
                if kind == "now":
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(SPOTIFY))
                else:
                    p.setPen(QPen(alpha(SPOTIFY, .9 if kind == "soon" else .45), 1))
                    p.setBrush(alpha(SPOTIFY, .08))
                p.drawRoundedRect(pill, 9, 9)
                p.setFont(self.PILL_FONT)
                p.setPen(QColor("#06210f") if kind == "now" else alpha(SPOTIFY, 1 if kind == "soon" else .75))
                p.drawText(pill, Qt.AlignCenter, label)
                p.restore()
                sx += pw + 10
            p.setFont(self.SONG_FONT)
            p.setPen(QColor(SPOTIFY) if kind == "now" else QColor(MUTED if not playing else TEXT))
            fm = QFontMetrics(self.SONG_FONT)
            box = QRectF(sx, r.top(), end - sx, r.height())
            ch = v.fx_change(sid, "song", song)
            if ch is None:
                p.drawText(box, Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText("♪  " + song, Qt.ElideRight, int(box.width())))
            else:  # nowy utwór: stary tytuł odpływa w górę, nowy wjeżdża od dołu
                k, old = ch
                e = 1 - (1 - k) ** 3
                h = r.height() * .55
                base = p.opacity()
                p.save()
                p.setClipRect(box.adjusted(0, 4, 0, -4))
                if old:
                    p.setOpacity(base * (1 - e))
                    p.drawText(box.translated(0, -h * e), Qt.AlignVCenter | Qt.AlignLeft,
                               fm.elidedText("♪  " + old, Qt.ElideRight, int(box.width())))
                p.setOpacity(base * e)
                p.drawText(box.translated(0, h * (1 - e)), Qt.AlignVCenter | Qt.AlignLeft,
                           fm.elidedText("♪  " + song, Qt.ElideRight, int(box.width())))
                p.restore()
        self._bookmark(p, opt.rect, sid, hov)
        p.restore()


class StationFilter(QSortFilterProxyModel):
    """Filtr po nazwie lub slugu – działa bez polskich znaków ('zlote' znajdzie 'Złote').
    Ulubione są na górze (w kolejności alfabetycznej), fav_only – tylko ulubione."""

    def __init__(self):
        super().__init__()
        self.q = ""
        self.fav_only = False
        self.for_you = False  # tylko stacje pasujące do Polubionych, od najlepszego dopasowania

    def set_query(self, text):
        self.q = openfm.norm(text.strip())
        self.invalidateFilter()

    def set_fav_only(self, on):
        self.fav_only = on
        self.invalidateFilter()

    def set_for_you(self, on):
        self.for_you = on
        self.invalidate()

    def filterAcceptsRow(self, row, parent):
        idx = self.sourceModel().index(row, 0, parent)
        if self.fav_only and not idx.data(ROLE_FAV):
            return False
        if self.for_you and not idx.data(ROLE_MATCH):
            return False
        if not self.q:
            return True
        s = idx.data(ROLE_STATION)
        return self.q in openfm.norm(s["name"]) or self.q in s["slug"]

    def lessThan(self, left, right):
        if self.for_you:
            ls, rs = (left.data(ROLE_MATCH) or [0])[0], (right.data(ROLE_MATCH) or [0])[0]
            if ls != rs:
                return ls > rs
        lf, rf = bool(left.data(ROLE_FAV)), bool(right.data(ROLE_FAV))
        if lf != rf:
            return lf
        return left.row() < right.row()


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
    """Lista stacji: jedno kliknięcie gra stację (picked), kliknięcie zakładki – ulubiona (save_clicked).
    Animuje interakcje z wierszami: płynne podświetlenie i zaznaczenie, wciśnięcie, falę od kliknięcia,
    wypełnianie zakładki i rozbłysk wiersza (efekty liczone tu, rysowane w StationDelegate)."""
    top_up = Signal()
    picked = Signal(object)  # QModelIndex
    save_clicked = Signal(object)  # QModelIndex
    INTRO, STAGGER = .45, .035  # s animacji jednego wiersza, s opóźnienia na kolejny wiersz
    TAU = {"hover": .07, "sel": .09, "press": .05}  # s – stała czasowa dochodzenia do stanu
    LIFE = {"ripple": .6, "pop": .55, "glow": 1.1,  # s trwania efektów jednorazowych
            "move": .42, "appear": .38, "song": .45, "badge": .5}
    GHOST = .28  # s – znikający wiersz odpływa w lewo i gaśnie

    def __init__(self):
        super().__init__()
        self.intro_t = None
        self.ticker = Ticker(self, self._tick)
        self.favs = set()  # id ulubionych (str) – wspólny zbiór z oknem
        self.fx = {}  # id stacji -> {"hover": [wartość, cel], …, "ripple": (t0, punkt), "pop": t0, "glow": t0}
        self.icon_hover = None  # id stacji, nad której zakładką jest kursor
        self._press = None  # (id, czy na zakładce)
        self._last = time.monotonic()
        self._before = None  # (id -> wiersz, przewinięcie) sprzed zmiany listy
        self._settle_pending = False
        self.ghosts = []  # znikające wiersze: {"sid", "pm" (obraz wiersza), "pos", "t0"}

    # --- zmiany listy: wiersze przejeżdżają na nowe miejsca, nowe wjeżdżają ---

    def setModel(self, model):
        # przed widokiem: QListView przy usuwaniu wierszy od razu czyści swój układ (visualRect przestaje działać)
        model.rowsAboutToBeRemoved.connect(self._ghost_rows)
        super().setModel(model)
        for sig in (model.layoutAboutToBeChanged, model.rowsAboutToBeRemoved, model.rowsAboutToBeInserted,
                    model.modelAboutToBeReset):
            sig.connect(self._snapshot)
        for sig in (model.layoutChanged, model.rowsRemoved, model.rowsInserted, model.modelReset):
            sig.connect(self._schedule_settle)

    def _ghost_rows(self, parent, first, last):
        """Zanim wiersze znikną z listy – zapamiętaj ich wygląd, żeby mogły się płynnie rozpłynąć."""
        if not self.isVisible():
            return
        vp, now = self.viewport().rect(), time.monotonic()
        m = self.model()
        for r in range(first, last + 1):
            idx = m.index(r, 0, parent)
            rect = self.visualRect(idx)
            if not rect.isValid() or not rect.intersects(vp):
                continue
            self._grabbing = True  # obraz samego wiersza – bez innych znikających duchów
            pm = self.viewport().grab(rect)
            self._grabbing = False
            self.ghosts.append({"sid": self._sid(idx), "pm": pm,
                                "pos": QPointF(rect.topLeft()), "t0": now})
        if self.ghosts:
            self._wake()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.ghosts or getattr(self, "_grabbing", False):
            return
        p = QPainter(self.viewport())
        now = time.monotonic()
        for g in self.ghosts:
            k = (now - g["t0"]) / self.GHOST
            if k >= 1:
                continue
            e_ = 1 - (1 - k) ** 3
            p.setOpacity((1 - k) ** 2.2)
            p.drawPixmap(g["pos"] + QPointF(-32 * e_, 0), g["pm"])
        p.end()

    def _snapshot(self, *_):
        """Położenie wierszy przed zmianą (sortowanie, filtr) – zapamiętane raz na całą serię zmian."""
        if self._before is not None:
            return
        m = self.model()
        self._before = ({self._sid(m.index(r, 0)): r for r in range(m.rowCount())},
                        self.verticalScrollBar().value())

    def _schedule_settle(self, *_):
        if not self._settle_pending:
            self._settle_pending = True
            QTimer.singleShot(0, self._settle)

    def _settle(self):
        self._settle_pending = False
        before, self._before = self._before, None
        if before is None:
            return
        try:
            self.executeDelayedItemsLayout()  # przewinięcie po zmianie musi być już policzone
        except Exception:
            pass
        old, old_scroll = before
        m, now, row = self.model(), time.monotonic(), StationDelegate.ROW
        if self.ghosts:
            present = {self._sid(m.index(r, 0)) for r in range(m.rowCount())}
            self.ghosts = [g for g in self.ghosts if g["sid"] not in present]
        scroll = self.verticalScrollBar().value()
        cap = self.viewport().height() + row  # z daleka wiersz wjeżdża zza krawędzi, nie z kilometra
        moved = False
        for r in range(m.rowCount()):
            sid = self._sid(m.index(r, 0))
            if sid in old:
                dy = (old[sid] * row - old_scroll) - (r * row - scroll)
                if dy:
                    self._fx(sid)["move"] = (now, max(-cap, min(cap, float(dy))))
                    moved = True
            elif old:  # nowy wiersz (przy pierwszym wypełnieniu listy działa kaskada intro)
                self._fx(sid)["appear"] = now
                moved = True
        if moved:
            self._wake()

    def fx_offset(self, sid):
        """(przesunięcie w pionie, krycie) wiersza w trakcie przejazdu / pojawiania się."""
        d = self.fx.get(sid)
        if not d:
            return 0.0, 1.0
        now, dy, a = time.monotonic(), 0.0, 1.0
        mv = d.get("move")
        if mv:
            k = (now - mv[0]) / self.LIFE["move"]
            if k < 1:
                dy = mv[1] * (1 - k) ** 3
                if abs(mv[1]) > 1.5 * StationDelegate.ROW:  # daleki przejazd nad innymi wierszami – przygaś
                    a = .45 + .55 * (1 - abs(dy) / abs(mv[1]))
        ap = d.get("appear")
        if ap:
            k = (now - ap) / self.LIFE["appear"]
            if k < 1:
                a *= 1 - (1 - k) ** 3
        return dy, a

    def fx_change(self, sid, key, value):
        """Wykrywa zmianę wartości (np. utworu) w wierszu: (postęp 0…1, poprzednia wartość) albo None."""
        d = self._fx(sid)
        mark = "_" + key
        if mark in d and d[mark] != value:
            d[key] = (time.monotonic(), d[mark])
            self._wake()
        d[mark] = value
        ch = d.get(key)
        if ch is None:
            return None
        k = (time.monotonic() - ch[0]) / self.LIFE[key]
        return (k, ch[1]) if k < 1 else None

    # --- efekty ---

    def _fx(self, sid):
        return self.fx.setdefault(sid, {})

    def fx_track(self, sid, key, on):
        """Zwraca bieżącą wartość key (0…1) i ustawia jej cel; pierwszy odczyt – bez animacji."""
        d = self._fx(sid)
        target = 1.0 if on else 0.0
        if key not in d:
            d[key] = [target, target]
        elif d[key][1] != target:
            d[key][1] = target
            self._wake()
        return d[key][0]

    def fx_value(self, sid, key):
        v = self.fx.get(sid, {}).get(key)
        return v[0] if v else 0.0

    def _set(self, sid, key, target):
        d = self._fx(sid)
        d.setdefault(key, [0.0, 0.0])[1] = float(target)
        self._wake()

    def _once(self, sid, key, value):
        self._fx(sid)[key] = value
        self._wake()

    def fx_phase(self, sid, key):
        """0…1 – postęp jednorazowego efektu key albo None, gdy nie trwa."""
        t0 = self.fx.get(sid, {}).get(key)
        if t0 is None:
            return None
        k = (time.monotonic() - t0) / self.LIFE[key]
        return k if k < 1 else None

    def fx_ripple(self, sid):
        r = self.fx.get(sid, {}).get("ripple")
        if r is None:
            return None
        k = (time.monotonic() - r[0]) / self.LIFE["ripple"]
        if k >= 1:
            return None
        idx = self._index_of(sid)
        if idx is None:
            return None
        return k, QPointF(self.visualRect(idx).topLeft()) + r[1]  # punkt względem wiersza

    def ripple(self, idx, pos=None):
        rect = self.visualRect(idx)
        pt = QPointF(pos) if pos is not None else QPointF(rect.center())
        self._once(self._sid(idx), "ripple", (time.monotonic(), pt - QPointF(rect.topLeft())))

    def pop(self, sid):
        self._once(sid, "pop", time.monotonic())

    def glow(self, sid):
        self._once(sid, "glow", time.monotonic())

    def _sid(self, idx):
        return str(idx.data(ROLE_STATION)["id"])

    def _index_of(self, sid):
        m = self.model()
        for r in range(m.rowCount()):
            i = m.index(r, 0)
            if self._sid(i) == sid:
                return i
        return None

    def _wake(self):
        if not self.ticker.timer.isActive():
            self._last = time.monotonic()
        self.ticker.run(True)

    def _busy(self):
        now = time.monotonic()
        self.ghosts = [g for g in self.ghosts if now - g["t0"] < self.GHOST]
        if self.ghosts:
            return True
        for d in self.fx.values():
            for key, v in d.items():
                if key.startswith("_"):  # zapamiętane wartości (fx_change), nie animacje
                    continue
                if isinstance(v, list):
                    if v[0] != v[1]:
                        return True
                else:
                    t0 = v[0] if isinstance(v, tuple) else v
                    if now - t0 < self.LIFE[key]:
                        return True
        return False

    def _tick(self):
        now = time.monotonic()
        dt, self._last = min(.1, now - self._last), now
        for d in self.fx.values():
            for key, v in d.items():
                if isinstance(v, list) and v[0] != v[1]:
                    v[0] += (v[1] - v[0]) * (1 - math.exp(-dt / self.TAU[key]))
                    if abs(v[1] - v[0]) < .01:
                        v[0] = v[1]
        if self.intro_t is not None:
            rows = self.viewport().height() / StationDelegate.ROW + 1
            if now - self.intro_t > self.INTRO + rows * self.STAGGER:
                self.intro_t = None
        if self.intro_t is None and not self._busy():
            self.ticker.run(False)
        self.viewport().update()

    # --- kaskada po wczytaniu ---

    def intro(self):
        """Wiersze widoczne na ekranie pojawiają się kaskadą."""
        self.intro_t = time.monotonic()
        self._wake()

    def reveal(self, top):
        if self.intro_t is None:
            return 1.0
        x = (time.monotonic() - self.intro_t - max(0, top) / StationDelegate.ROW * self.STAGGER) / self.INTRO
        x = max(0.0, min(1.0, x))
        return 1 - (1 - x) ** 3

    # --- mysz i klawiatura ---

    def _hit(self, pos):
        """(indeks, czy na zakładce) pod kursorem."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return None, False
        return idx, StationDelegate.icon_rect(self.visualRect(idx)).contains(QPointF(pos))

    def mousePressEvent(self, e):
        idx, on_icon = self._hit(e.position().toPoint())
        if idx is None or e.button() != Qt.LeftButton:
            super().mousePressEvent(e)
            return
        sid = self._sid(idx)
        self._press = (sid, on_icon)
        if on_icon:  # zakładka nie zaznacza wiersza
            e.accept()
            return
        self._set(sid, "press", 1)
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        _, on_icon = self._hit(e.position().toPoint())
        if on_icon:  # szybkie dwa kliknięcia ikonki = dwa przełączenia, nie odtwarzanie
            self.mousePressEvent(e)
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        press, self._press = self._press, None
        pos = e.position().toPoint()
        idx, on_icon = self._hit(pos)
        if press is not None:
            self._set(press[0], "press", 0)
        if press is None or e.button() != Qt.LeftButton or idx is None or self._sid(idx) != press[0]:
            super().mouseReleaseEvent(e)
            return
        if press[1]:
            if on_icon:
                self.save_clicked.emit(idx)
            e.accept()
            return
        super().mouseReleaseEvent(e)
        self.ripple(idx, pos)
        self.picked.emit(idx)

    def mouseMoveEvent(self, e):
        idx, on_icon = self._hit(e.position().toPoint())
        over = self._sid(idx) if idx is not None and on_icon else None
        if over != self.icon_hover:
            self.icon_hover = over
            self.viewport().update()
        hand = Qt.PointingHandCursor if idx is not None else Qt.ArrowCursor  # wiersz = przycisk
        if self.viewport().cursor().shape() != hand:
            self.viewport().setCursor(hand)
        if self._press and not self._press[1] and (idx is None or self._sid(idx) != self._press[0]):
            self._set(self._press[0], "press", 0)  # przeciągnięcie poza wiersz – puść wciśnięcie
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self.icon_hover = None
        if self._press:
            self._set(self._press[0], "press", 0)
        self.viewport().update()
        super().leaveEvent(e)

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
        # wybór presetu: suwaki płynnie dojeżdżają do nowych wartości
        self.glide = QVariantAnimation(self, duration=380, startValue=0.0, endValue=1.0)
        self.glide.setEasingCurve(QEasingCurve.OutCubic)
        self.glide.valueChanged.connect(self._glide_step)
        self.glide.finished.connect(lambda: self.set_gains(self.glide_to))
        self.glide_from = self.glide_to = list(gains)
        self.set_gains(gains, emit=False)

    def gains(self):
        return [s.value() for s in self.sliders]

    def _put(self, gains):
        for s in self.sliders:
            s.blockSignals(True)
        for s, g in zip(self.sliders, gains):
            s.setValue(round(g))
        for s in self.sliders:
            s.blockSignals(False)

    def set_gains(self, gains, emit=True):
        self._put(gains)
        self._refresh(emit)

    def _pick(self, name):
        if name in PRESETS:
            self.glide.stop()
            self.glide_from, self.glide_to = self.gains(), list(PRESETS[name])
            self.glide.start()

    def _glide_step(self, k):
        self._put([a + (b - a) * k for a, b in zip(self.glide_from, self.glide_to)])
        self._labels(self.gains())

    def _moved(self):
        self.glide.stop()
        self._refresh(True)

    def _labels(self, g):
        for v, x in zip(self.vals, g):
            v.setText(f"{x:+d}" if x else "0")

    def _refresh(self, emit):
        g = self.gains()
        self._labels(g)
        self.preset.setCurrentText(preset_name(g))
        if emit:
            self.changed.emit(g)


def dark_titlebar(widget):
    """Ciemny pasek tytułu okna (Windows 10/11)."""
    if sys.platform != "win32":
        return
    try:
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(widget.winId()), 20, ctypes.byref(on), 4)
    except Exception:
        pass


def gear_icon(color=TEXT):
    pm = QPixmap(48, 48)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(24, 24)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    for i in range(8):  # zęby
        p.save()
        p.rotate(i * 45)
        p.drawRoundedRect(QRectF(-4.5, -20, 9, 10), 2, 2)
        p.restore()
    ring = QPainterPath()
    ring.addEllipse(QPointF(0, 0), 14.5, 14.5)
    hole = QPainterPath()
    hole.addEllipse(QPointF(0, 0), 6.5, 6.5)
    p.drawPath(ring.subtracted(hole))
    p.end()
    return QIcon(pm)


class Switch(QAbstractButton):
    """Przełącznik wł./wył. z płynnie przesuwaną gałką."""

    def __init__(self, checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(46, 26)
        self.k = 1.0 if checked else 0.0
        self.anim = QVariantAnimation(self, duration=220)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)
        self.toggled.connect(self._go)

    def _go(self, on):
        self.anim.stop()
        self.anim.setStartValue(self.k)
        self.anim.setEndValue(1.0 if on else 0.0)
        self.anim.start()

    def _step(self, v):
        self.k = v
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.NoPen)
        p.setBrush(mix("#3a3a44", ACCENT, self.k))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        p.setBrush(QColor(TEXT))
        p.drawEllipse(QRectF(r.left() + 3 + (r.width() - 6 - d) * self.k, r.top() + 3, d, d))


class SettingsWindow(QWidget):
    """Ustawienia: domyślna stacja i autoodtwarzanie, Spotify, wyjście dźwięku, equalizer, aktualizacje.
    Każda zmiana działa od razu – bez „Zapisz”."""

    def __init__(self, win):
        super().__init__(win, Qt.Window)
        self.win = win
        self.setObjectName("settings")
        self.setWindowTitle(f"Ustawienia – {openfm.APP_NAME}")
        self.setMinimumWidth(660)
        self._dark_done = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        card, box = self._card("ODTWARZANIE")
        row = QHBoxLayout()
        row.addWidget(self._text("Domyślna stacja"), 1)
        self.station_box = QComboBox()
        self.station_box.setMinimumWidth(320)
        self.station_box.setMaxVisibleItems(18)
        self.station_box.addItem("Ostatnio grana stacja", "last")
        self.station_box.activated.connect(self._station_picked)
        row.addWidget(self.station_box)
        box.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self._text("Włączaj radio od razu po uruchomieniu"), 1)
        self.autoplay = Switch(win.autoplay())
        self.autoplay.toggled.connect(lambda on: win.settings.setValue("player/autoplay", "true" if on else "false"))
        row.addWidget(self.autoplay)
        box.addLayout(row)
        lay.addWidget(card)

        card, box = self._card("SPOTIFY")
        self.sp_status = self._text("")
        self.sp_status.setWordWrap(True)
        box.addWidget(self.sp_status)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.sp_connect = self._button("Połącz ze Spotify", win._connect_spotify)
        self.sp_client = self._button("Zmień Client ID…", win._change_client_id)
        self.sp_logout = self._button("Wyloguj", win._spotify_logout)
        for b in (self.sp_connect, self.sp_client, self.sp_logout):
            row.addWidget(b)
        row.addStretch()
        box.addLayout(row)
        lay.addWidget(card)

        card, box = self._card("WYJŚCIE DŹWIĘKU")
        box.addWidget(win.device_box)
        lay.addWidget(card)

        lay.addWidget(win.eq)

        # wersja i aktualizacje obok „Zamknij”, bez osobnej karty – okno musi się zmieścić na niskich ekranach
        row = QHBoxLayout()
        row.setContentsMargins(24, 0, 0, 0)
        row.setSpacing(10)
        self.up_status = self._text("")
        self.up_status.setWordWrap(True)
        self.up_status.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.up_status.setMinimumHeight(self.up_status.fontMetrics().lineSpacing() * 3)  # dłuższy błąd nie ściska okna
        row.addWidget(self.up_status, 1)
        self.up_check = self._button("Sprawdź aktualizacje", lambda: win._check_updates(manual=True))
        self.up_go = self._button("Aktualizuj", win._start_update)
        row.addWidget(self.up_check)
        row.addWidget(self.up_go)
        self.close_btn = self._button("Zamknij", self.close)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        QShortcut(QKeySequence("Esc"), self, activated=self.close)

    def _card(self, title):
        card = QFrame(objectName="card")
        box = QVBoxLayout(card)
        box.setContentsMargins(24, 16, 24, 18)
        box.setSpacing(12)
        lab = QLabel(title)
        f = QFont(FONT, 9)
        f.setBold(True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1)
        lab.setFont(f)
        lab.setStyleSheet(f"color: {MUTED};")
        box.addWidget(lab)
        return card, box

    @staticmethod
    def _text(text):
        lab = QLabel(text)
        lab.setFont(QFont(FONT, 10))
        lab.setStyleSheet(f"color: {TEXT};")
        return lab

    @staticmethod
    def _button(text, slot):
        b = QPushButton(text, objectName="eqbtn")
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda: slot())
        return b

    def set_stations(self, stations):
        """Lista do wyboru domyślnej stacji (bez premium) i zaznaczenie obecnego ustawienia."""
        box = self.station_box
        box.blockSignals(True)
        while box.count() > 1:
            box.removeItem(1)
        for s in stations:
            if not s.get("premium"):
                box.addItem(s["name"], s["slug"])
        key = self.win.default_key()
        if key and key != "last":
            match = openfm.find_station(stations, key)
            key = match["slug"] if match else "last"
        box.setCurrentIndex(max(box.findData(key or "last"), 0))
        box.blockSignals(False)

    def _station_picked(self, _):
        self.win.settings.setValue("player/default", self.station_box.currentData())

    def refresh(self):
        """Stan połączenia ze Spotify."""
        w = self.win
        has_id = spotify.valid_client_id(str(w.settings.value("spotify/client_id", "") or ""))
        logged = bool(w.settings.value("spotify/refresh_token", ""))
        color = MUTED
        if not has_id:
            text = ("Nie połączono. Po połączeniu serce dodaje grany utwór do Polubionych, "
                    "a „Dla Ciebie” poleca stacje pod Twoje Polubione.")
        elif not logged:
            text = ("Zaloguj się w przeglądarce, która się otworzyła…" if w.liked_loading else
                    "Nie zalogowano – „Połącz ze Spotify” otworzy przeglądarkę z logowaniem.")
        elif w.liked_loading and w.liked is None:
            text, color = "Połączono · wczytuję Polubione…", SPOTIFY
        else:
            n = f" · {len(w.liked.tracks)} Polubionych" if w.liked is not None else ""
            text, color = f"Połączono ze Spotify{n}", SPOTIFY
        self.sp_status.setText(text)
        self.sp_status.setStyleSheet(f"color: {color};")
        self.sp_connect.setVisible(not logged)
        self.sp_connect.setEnabled(not w.liked_loading)
        self.sp_client.setEnabled(has_id)
        self.sp_logout.setEnabled(logged)

    def refresh_update(self):
        """Wersja aplikacji i stan aktualizacji."""
        w = self.win
        text, color = w.upd_text, w.upd_color
        if not text and w.upd:
            text, color = f"Dostępna wersja {w.upd['version']}", SPOTIFY
        if text:
            text = f"<br><span style='color:{color}'>{text}</span>"
        if w.upd_page:  # po błędzie: wyjście awaryjne, żeby dało się zaktualizować ręcznie
            text += f" <a style='color:{TEXT}' href='{w.upd_page}'>Strona wydania</a>"
        self.up_status.setText(f"Wersja {openfm.APP_VERSION}{text}")
        self.up_check.setVisible(w.upd is None)
        self.up_check.setEnabled(not w.upd_checking and not w.upd_loading)
        self.up_go.setText("Aktualizuj" if not w.upd or w.upd["mode"] != "page" else "Strona wydania")
        self.up_go.setVisible(w.upd is not None)
        self.up_go.setEnabled(not w.upd_loading)

    def open(self):
        self.refresh()
        self.refresh_update()
        if self.isVisible():
            self.raise_()
            self.activateWindow()
            return
        self.adjustSize()
        self.move(self.win.frameGeometry().center() - self.rect().center())
        self.show()
        self.close_btn.setFocus()  # bez czerwonej ramki na pierwszej liście

    def showEvent(self, e):
        super().showEvent(e)
        if not self._dark_done:
            self._dark_done = True
            dark_titlebar(self)


def download_icon(color=ACCENT_HI):
    """Strzałka w dół nad kreską – przycisk „Aktualizuj”."""
    pm = QPixmap(48, 48)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 4.5)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(QPointF(24, 8), QPointF(24, 29))
    p.drawPolyline([QPointF(15, 21), QPointF(24, 30), QPointF(33, 21)])
    p.drawLine(QPointF(10, 40), QPointF(38, 40))
    p.end()
    return QIcon(pm)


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
        self.setWindowTitle(openfm.APP_NAME)
        self.resize(940, 760)
        self.setMinimumSize(860, 520)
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
        self.song_key = None  # (artysta, tytuł) granego utworu – do Spotify
        self.sp = None  # klient Spotify (tworzony, gdy jest Client ID)
        self.sp_jobs = queue.Queue()  # operacje na Spotify idą po kolei w jednym wątku (logowanie bywa długie)
        threading.Thread(target=self._sp_worker, daemon=True).start()

        self.devices = list_devices() if self.has_mpv else []
        self.device = self.settings.value("audio/device", "auto")
        self.device_label = self.settings.value("audio/label", "")
        saved = str(self.settings.value("eq/gains", ""))
        try:
            gains = [max(-12, min(12, int(x))) for x in saved.split(",")]
            assert len(gains) == len(EQ_BANDS)
        except Exception:
            gains = PRESETS[DEFAULT_PRESET]

        self.favs = set(str(self.settings.value("favorites/ids", "") or "").split())  # id ulubionych stacji
        self.liked = None  # spotify.LikedIndex – Polubione ze Spotify (po wczytaniu)
        self.liked_path = Path(self.settings.fileName()).with_name("liked.json")  # wspólne z collector.py
        self.liked_loading = False
        self.last_liked_flash = 0.0
        self.upd = None  # nowsze wydanie z updater.check() albo None
        self.upd_path = None  # pobrany i sprawdzony plik – ponowne kliknięcie nie pobiera go drugi raz
        self.upd_checking = self.upd_loading = False  # jedno sprawdzanie i jedno pobieranie naraz
        self.upd_manual = False  # wynik sprawdzania ma być widoczny (automatyczne nie pokazuje błędów)
        self.upd_text, self.upd_color = "", MUTED  # komunikat w Ustawieniach
        self.upd_page = None  # po błędzie: adres strony wydania do ręcznej aktualizacji
        self.upd_cancel = threading.Event()  # zamknięcie okna przerywa pobieranie i blokuje instalację
        self.upd_thread = self.upd_box = None
        self.hist = {}  # id stacji (int) -> (utworów, % Polubionych, % Twoich wykonawców)
        self.history_dirty = False  # przelicz historię przy najbliższym odczycie (np. po wczytaniu Polubionych)
        self.row_ticker = Ticker(self, self._tick_row, fps=30)  # słupki przy granej stacji
        self._build(gains)
        self._fill_devices()
        self._push_extra()
        self.set_state("idle")
        self.name_lbl.setText("Wczytuję stacje…")

        for sig, slot in ((self.bus.status, self.on_status), (self.bus.error, self.on_error),
                          (self.bus.stations, self.on_stations), (self.bus.playlists, self.on_playlists),
                          (self.bus.fatal, self.on_fatal), (self.bus.spotify, self.on_spotify),
                          (self.bus.sp_token, self._sp_save_token), (self.bus.liked, self.on_liked), (self.bus.history, self.on_history),
                          (self.bus.update, self.on_update)):
            sig.connect(slot)
        self.flash_timer = QTimer(self, singleShot=True)  # chwilowy komunikat w miejscu statusu
        self.flash_timer.timeout.connect(self._unflash)
        self.flash_text = None
        self.setWindowOpacity(0)  # okno pojawia się płynnie (showEvent)
        self.fade_in = QPropertyAnimation(self, b"windowOpacity", self, duration=260, startValue=0.0, endValue=1.0)
        self.eq_timer = QTimer(self, singleShot=True, interval=80)  # nie zasypuj mpv podczas przeciągania suwaka
        self.eq_timer.timeout.connect(self._apply_eq_live)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self._fav_shortcut)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self.settings_win.open())
        self.liked_timer = QTimer(self, interval=spotify.LIKED_MAX_AGE * 1000)  # odświeżanie Polubionych
        self.liked_timer.timeout.connect(lambda: self._load_liked(force=True))
        self.liked_timer.start()
        self.upd_timer = QTimer(self, interval=UPDATE_EVERY * 1000)
        self.upd_timer.timeout.connect(self._check_updates)
        if autoload:
            self.upd_timer.start()
            QTimer.singleShot(UPDATE_FIRST * 1000, self._check_updates)
            threading.Thread(target=self._load, daemon=True).start()

    # --- budowa ---

    def _build(self, gains):
        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        head = self.head = Head()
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
        self.name_lbl = ElidedLabel(TEXT, 22, bold=True, marquee=True)
        self.song_lbl = ElidedLabel(TEXT, 13, marquee=True)
        self.prev_lbl = ElidedLabel(MUTED, 10, marquee=True)
        for w in (self.status_lbl, self.name_lbl, self.song_lbl, self.prev_lbl):
            text.addWidget(w)
        text.addStretch()
        row.addLayout(text, 1)
        self.heart = HeartButton()
        self.heart.setToolTip("Dodaj do Polubionych na Spotify (prawy przycisk – ustawienia Spotify)")
        self.heart.setEnabled(False)
        self.heart.clicked.connect(self.like)
        self.heart.setContextMenuPolicy(Qt.CustomContextMenu)
        self.heart.customContextMenuRequested.connect(lambda _: self.settings_win.open())
        row.addWidget(self.heart)
        self.btn = PlayButton()
        self.btn.clicked.connect(self.toggle)
        row.addWidget(self.btn)
        head.logo, head.edge, head.gains = self.logo, self.heart, list(gains)
        col.addWidget(head)

        body = QVBoxLayout()
        body.setContentsMargins(24, 16, 24, 24)
        body.setSpacing(0)  # odstępy dodawane ręcznie – equalizer wysuwa się razem ze swoim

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
        self.fav_btn = QPushButton("  Ulubione", objectName="eqbtn")
        icon = QIcon(bookmark_icon(0, TEXT))
        icon.addPixmap(bookmark_icon(1, ACCENT_HI), QIcon.Normal, QIcon.On)
        self.fav_btn.setIcon(icon)
        self.fav_btn.setCheckable(True)
        self.fav_btn.setCursor(Qt.PointingHandCursor)
        self.fav_btn.setToolTip("Pokaż tylko ulubione stacje (zakładka przy stacji albo " + MOD + "D)")
        self.fav_btn.setChecked(str(self.settings.value("favorites/only", "false")).lower() == "true")
        self.fav_btn.toggled.connect(self._fav_only)
        bar.addWidget(self.fav_btn)
        self.you_btn = QPushButton("  Dla Ciebie", objectName="eqbtn")
        icon = QIcon(heart_icon(TEXT, False))
        icon.addPixmap(heart_icon(SPOTIFY, True), QIcon.Normal, QIcon.On)
        self.you_btn.setIcon(icon)
        self.you_btn.setCheckable(True)
        self.you_btn.setCursor(Qt.PointingHandCursor)
        self.you_btn.setToolTip("Stacje, które grają teraz albo za chwilę Twoje Polubione ze Spotify\n"
                                "(albo Twoich wykonawców) – od najlepszego dopasowania")
        self.you_btn.toggled.connect(self._for_you)
        bar.addWidget(self.you_btn)
        self.upd_btn = QPushButton("  Aktualizuj", objectName="eqbtn")  # widoczny tylko, gdy jest nowsza wersja
        self.upd_btn.setIcon(download_icon())
        self.upd_btn.setCursor(Qt.PointingHandCursor)
        self.upd_btn.clicked.connect(lambda: self._start_update())
        self.upd_btn.hide()
        bar.addWidget(self.upd_btn)
        self.set_btn = QPushButton("  Ustawienia", objectName="eqbtn")
        self.set_btn.setIcon(gear_icon())
        self.set_btn.setCursor(Qt.PointingHandCursor)
        self.set_btn.setToolTip("Domyślna stacja, Spotify, głośnik, equalizer i aktualizacje (" + MOD + ",)")
        self.set_btn.clicked.connect(lambda: self.settings_win.open())
        bar.addWidget(self.set_btn)
        body.addLayout(bar)
        body.addSpacing(12)

        # w oknie Ustawienia (SettingsWindow)
        self.device_box = DeviceCombo()
        self.device_box.about_to_open.connect(self._refresh_devices)
        self.device_box.activated.connect(self._device_picked)
        self.eq = EqPanel(gains)
        self.eq.changed.connect(self._eq_changed)

        self.model = QStandardItemModel(self)
        self.proxy = StationFilter()
        self.proxy.setSourceModel(self.model)
        self.proxy.fav_only = self.fav_btn.isChecked()
        self.proxy.sort(0)  # ulubione na górze; sortowanie odświeża się samo po zmianie ROLE_FAV
        self.view = StationList()
        self.view.favs = self.favs
        self.view.setModel(self.proxy)
        self.delegate = StationDelegate(self.view)
        self.view.setItemDelegate(self.delegate)
        self.view.setMouseTracking(True)
        self.view.setUniformItemSizes(True)  # wszystkie wiersze równe – układ i przewijanie liczone od razu
        self.view.setEditTriggers(QListView.NoEditTriggers)
        self.view.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.view.viewport().setAutoFillBackground(False)
        self.view.picked.connect(lambda i: self.play(i.data(ROLE_STATION)))  # jedno kliknięcie
        self.view.activated.connect(self._activated)  # Enter (i dwuklik)
        self.view.save_clicked.connect(lambda i: self.toggle_fav(i.data(ROLE_STATION)))
        self.view.top_up.connect(self.search.setFocus)
        body.addWidget(self.view, 1)
        col.addLayout(body, 1)

        self.settings_win = SettingsWindow(self)
        if not self.has_mpv:
            install = "brew install mpv" if MAC else "winget install mpv"
            hint = f"Wymaga odtwarzacza mpv ({install}) – ffplay nie obsługuje tej funkcji."
            for w in (self.device_box, self.eq):
                w.setEnabled(False)
                w.setToolTip(hint)

    def showEvent(self, e):
        super().showEvent(e)
        if self.windowOpacity() == 0 and self.fade_in.state() != QPropertyAnimation.Running:
            self.fade_in.start()
        if not self._dark_done:
            self._dark_done = True
            dark_titlebar(self)

    # --- wyjście dźwięku ---

    def _effective_device(self):
        """Zapisane urządzenie, jeśli jest teraz dostępne; inaczej domyślne systemowe (żeby radio nie milczało)."""
        return self.device if any(d == self.device for d, _ in self.devices) else "auto"

    def _fill_devices(self):
        box = self.device_box
        box.blockSignals(True)
        box.clear()
        box.addItem("Domyślne urządzenie", "auto")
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

    def _eq_changed(self, gains):
        self.head.gains = list(gains)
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
            it.setData(str(s["id"]) in self.favs, ROLE_FAV)
            self.model.appendRow(it)
            self.items[str(s["id"])] = it

    def _activated(self, idx):
        if self.view.fx_ripple(str(idx.data(ROLE_STATION)["id"])) is None:  # dwuklik ma już falę z kliknięcia
            self.view.ripple(idx)
        self.play(idx.data(ROLE_STATION))

    # --- ulubione ---

    def toggle_fav(self, station):
        sid = str(station["id"])
        if sid in self.favs:
            self.favs.discard(sid)
            self.view.pop(sid)
            self._flash(f"USUNIĘTO Z ULUBIONYCH: {station['name'].upper()}", color=MUTED, ms=2500)
        else:
            self.favs.add(sid)
            self.view.pop(sid)
            self._flash(f"DODANO DO ULUBIONYCH: {station['name'].upper()}", color=FAV, ms=2500)
        self.settings.setValue("favorites/ids", " ".join(sorted(self.favs, key=int)))
        self.view.viewport().update()
        # przenieś wiersz (na górę / z powrotem) dopiero po animacji ikonki, żeby nie „uciekał” spod kursora
        QTimer.singleShot(450, lambda: self._resort(sid))

    def _resort(self, sid):
        it = self.items.get(sid)
        if it is None or bool(it.data(ROLE_FAV)) == (sid in self.favs):
            return
        it.setData(sid in self.favs, ROLE_FAV)
        if self.proxy.mapFromSource(it.index()).isValid():
            self.view.glow(sid)

    def _load_liked(self, force=False, interactive=False):
        """Polubione ze Spotify w tle: z pamięci podręcznej (12 h) albo pobrane od nowa."""
        sp = self._spotify(ask=False)
        if sp is None or self.liked_loading or (not sp.logged_in and not interactive):
            return
        self.liked_loading = True
        path = self.liked_path

        def job():
            try:
                tracks = None if force else spotify.load_liked(path)
                if tracks is None:
                    tracks = sp.liked_tracks(interactive=interactive)
                    spotify.save_liked(path, tracks)
                self.bus.liked.emit(tracks)
            except Exception as e:
                self.bus.liked.emit(None)
                if interactive:
                    msg = str(e) if isinstance(e, spotify.SpotifyError) else f"Spotify: {e}"
                    self.bus.spotify.emit({"msg": msg, "error": True})
        self.sp_jobs.put(job)

    def on_liked(self, tracks):
        self.liked_loading = False
        self.settings_win.refresh()
        if tracks is None:
            return
        first = self.liked is None
        self.liked = spotify.LikedIndex(tracks)
        self.history_dirty = True
        self._update_matches(notify=not first)
        self._sp_check()
        if self.you_btn.isChecked():
            n = self.proxy.rowCount()
            self._flash(f"{len(tracks)} POLUBIONYCH · PASUJE TERAZ {n} STACJI" if n else
                        "TERAZ NIC NIE PASUJE DO TWOICH POLUBIONYCH – LISTA ODŚWIEŻA SIĘ SAMA",
                        color=SPOTIFY if n else MUTED)

    def _update_matches(self, notify=True):
        """Plakietki przy stacjach grających (teraz / za chwilę) Twoje Polubione; nowe „teraz” – komunikat."""
        if self.liked is None:
            return
        changed, fresh = False, []
        for sid, it in self.items.items():
            entry = self.playlists.get(sid) or {}
            live, kind, why = spotify.recommend(self.liked, entry.get("currentSong"), entry.get("playlist"))
            # o miejscu decyduje to, co stacja gra na co dzień (historia); bieżący utwór tylko rozstrzyga remisy
            h = self.hist.get(int(sid))
            fits = bool(h) and h[1] + h[2] >= collector.HISTORY_FIT
            if h:
                n, ps, pa = h
                why = "\n".join(x for x in (f"Na co dzień ({n} zapisanych utworów): {ps:.0%} z Twoich Polubionych, "
                                            f"{pa:.0%} od Twoich wykonawców", why) if x)
            if kind in ("artist", "queue"):  # pojedynczy wykonawca teraz nie robi ze stacji „Twojej”
                kind = "hist" if fits else (kind if not self.hist else None)
            elif kind is None and fits:
                kind = "hist"
            score = collector.station_score(live, h)
            val = [round(score, 3), kind, why] if kind is not None else None
            old = it.data(ROLE_MATCH)
            old = list(old) if old else None
            if val != old:
                if val and kind == "now" and not (old and old[1] == "now"):
                    fresh.append(sid)
                it.setData(val, ROLE_MATCH)
                it.setData(why or None, Qt.ToolTipRole)
                changed = True
        if changed and self.proxy.for_you:
            self.proxy.invalidate()
        cur = str(self.current["id"]) if self.current else None
        fresh = [s for s in fresh if s != cur and s in self.by_id]
        if notify and fresh and time.monotonic() - self.last_liked_flash > 45 and not self.flash_text:
            self.last_liked_flash = time.monotonic()
            s = self.by_id[fresh[0]]
            song = openfm.now_playing(self.playlists, s)
            self._flash(f"♥ TWÓJ POLUBIONY NA „{s['name'].upper()}”: {song.upper()}", color=SPOTIFY, ms=7000)

    def on_history(self, scores):
        self.hist = scores
        self._update_matches(notify=False)

    def _clear_matches(self):
        self.liked = None
        for it in self.items.values():
            it.setData(None, ROLE_MATCH)
            it.setData(None, Qt.ToolTipRole)
        if self.proxy.for_you:
            self.proxy.invalidate()

    def _fav_shortcut(self):
        idx = self.view.currentIndex()
        station = idx.data(ROLE_STATION) if idx.isValid() else self.current
        if station is not None:
            self.toggle_fav(station)

    def _for_you(self, on):
        if on and self.fav_btn.isChecked():
            self.fav_btn.setChecked(False)
        self.proxy.set_for_you(on)
        if not on:
            return
        if self.liked is None:
            sp = self._spotify(ask=True)
            if sp is None:
                self.you_btn.setChecked(False)
                return
            if not sp.logged_in:
                self._flash("ZALOGUJ SIĘ DO SPOTIFY W PRZEGLĄDARCE…", ms=spotify.LOGIN_TIMEOUT * 1000)
            else:
                self._flash("WCZYTUJĘ POLUBIONE ZE SPOTIFY…", ms=60000)
            self._load_liked(interactive=True)
        elif not self.proxy.rowCount():
            self._flash("TERAZ NIC NIE PASUJE DO TWOICH POLUBIONYCH – LISTA ODŚWIEŻA SIĘ SAMA", color=MUTED)

    def _fav_only(self, on):
        if on and self.you_btn.isChecked():
            self.you_btn.setChecked(False)
        self.settings.setValue("favorites/only", on)
        self.proxy.set_fav_only(on)
        if on and not self.favs:
            self._flash("NIE MASZ JESZCZE ULUBIONYCH – KLIKNIJ ZAKŁADKĘ PRZY STACJI", color=MUTED)

    # --- sterowanie ---

    def play(self, station):
        if self.current is not None and self.current["id"] == station["id"] and self.state != "idle":
            return
        self.set_current(station)
        self.set_state("connecting")
        self.player.play(station)
        self.settings.setValue("player/last", station["slug"])

    def toggle(self):
        if self.state != "idle":
            self.player.stop()
            self.link.detach()
            self.set_state("idle")
        elif self.current:
            self.play(self.current)
        elif self.view.currentIndex().isValid():
            self.play(self.view.currentIndex().data(ROLE_STATION))

    def set_current(self, station):
        for s, flag in ((self.current, False), (station, True)):
            it = self._item(s) if s is not None else None
            if it is not None:
                it.setData(flag, ROLE_PLAYING)
        self.current = station
        self.show_header()
        self.setWindowTitle(f"{openfm.APP_NAME} – {station['name']}")

    def set_state(self, state):
        self.state = state
        text, color = STATUS[state]
        self.status_lbl.setText(text)
        self.status_lbl.set_color(color)
        self.logo.set_state(state)
        self.head.set_state(state)
        self.delegate.state = state
        self.row_ticker.run(state != "idle")
        self._tick_row()
        self.btn.set_playing(state != "idle")
        if state == "idle":
            self.setWindowTitle(openfm.APP_NAME)

    def _tick_row(self):
        """Odświeża tylko wiersz granej stacji (animowany znacznik)."""
        it = self._item(self.current) if self.current is not None else None
        if it is not None:
            self.view.viewport().update(self.view.visualRect(self.proxy.mapFromSource(it.index())))

    def show_header(self):
        s = self.current
        if s is None:
            self.name_lbl.setText(openfm.APP_NAME)
            self.song_lbl.setText("")
            self.prev_lbl.setText("")
            self._set_song_key(None)
            return
        self.name_lbl.setText(s["name"])
        data = self.playlists.get(str(s["id"])) or {}
        cur = data.get("currentSong") or {}
        song = cur.get("string")
        artist, title = (cur.get("artist") or "").strip(), (cur.get("title") or "").strip()
        self._set_song_key((artist, title) if artist and title else None)
        self.song_lbl.setText(f"♪  {song}" if song else "")
        nxt = [p["string"] for p in data.get("playlist", []) if p.get("string")][:3]  # kolejka, nie historia
        self.prev_lbl.setText("Za chwilę:  " + "   •   ".join(nxt) if nxt else "")

    # --- zdarzenia z wątków w tle ---

    def _load(self):
        try:
            stations = openfm.load_stations()
        except Exception:
            self.bus.fatal.emit("Brak połączenia z open.fm.")
            return
        self.bus.stations.emit(stations)
        ev = threading.Event()
        tracker = openfm.SongTracker()
        db = self._history_db(stations)
        saved_at = scored_at = pruned_at = 0.0
        while True:
            data = tracker.filter(openfm.load_playlists())
            if data:
                self.bus.playlists.emit(data)
            now = time.monotonic()
            if db is not None and data and now - saved_at >= HISTORY_EVERY:
                saved_at = now
                try:
                    collector.collect(db, data)
                    if now - pruned_at >= collector.PRUNE_EVERY or not pruned_at:
                        pruned_at = now
                        if collector.prune(db):  # historia trzyma ostatnie 30 dni
                            self.history_dirty = True
                except Exception:
                    pass  # historia to dodatek – błąd zapisu nie może zatrzymać odświeżania listy
            liked = self.liked
            if db is not None and liked is not None and (self.history_dirty or now - scored_at >= HISTORY_SCORE_EVERY):
                self.history_dirty, scored_at = False, now
                try:
                    self.bus.history.emit(collector.history_scores(db, liked))
                except Exception:
                    pass
            ev.wait(openfm.POLL_SECONDS)

    def _history_db(self, stations):
        """Baza historii (ta sama co collector.py) – w folderze ustawień okienka."""
        try:
            db = collector.connect(self.liked_path.with_name("historia.sqlite"))
            collector.save_stations(db, stations)
            return db
        except Exception:
            return None

    def on_stations(self, stations):
        # stacje premium (wymagają konta w Open FM) są ukryte – nie ma ich na liście ani w „Dla Ciebie”
        self.stations = [s for s in stations if not s.get("premium")]
        self.by_id = {str(s["id"]): s for s in self.stations}
        self.name_lbl.setText(openfm.APP_NAME)
        self._fill()
        self.view.intro()
        self._load_liked()
        self.settings_win.set_stations(stations)
        match = self._default_station(stations)
        if match and not match.get("premium"):
            if self.autoplay():
                self.play(match)
            else:  # bez autoodtwarzania: stacja czeka w nagłówku na play
                self.set_current(match)
                self.set_state("idle")
            idx = self.proxy.mapFromSource(self._item(match).index())
            self.view.setCurrentIndex(idx)
            # po chwili, gdy lista zdąży się ułożyć – inaczej scrollTo nie ma efektu
            QTimer.singleShot(150, lambda: self.view.scrollTo(idx, QListView.PositionAtCenter))

    def autoplay(self):
        return str(self.settings.value("player/autoplay", "true")).lower() == "true"

    def default_key(self):
        """Slug domyślnej stacji albo "last" (ostatnio grana); bez ustawienia – stacja z openfm.ini."""
        return str(self.settings.value("player/default", "") or "") or openfm.default_station()

    def _default_station(self, stations):
        key = self.default_key()
        if key == "last":
            key = str(self.settings.value("player/last", "") or "")
        # numer z openfm.ini odnosi się do pełnej listy (jak w menu konsolowym), więc szukaj w niej
        return openfm.find_station(stations, key) if key else None

    def on_playlists(self, data):
        self.playlists = data
        for r in range(self.model.rowCount()):
            it = self.model.item(r)
            song = openfm.now_playing(data, it.data(ROLE_STATION))
            if it.data(ROLE_SONG) != song:
                it.setData(song, ROLE_SONG)
        self._update_matches()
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
        self.name_lbl.setText(openfm.APP_NAME)
        self.status_lbl.setText(msg.upper())
        self.status_lbl.set_color(ACCENT)

    # --- Spotify ---

    def _spotify(self, ask=False):
        """Klient Spotify; ask=True – bez Client ID pokaż okno konfiguracji."""
        if self.sp is None:
            cid = str(self.settings.value("spotify/client_id", "") or "")
            if not spotify.valid_client_id(cid):
                if not ask or not self._ask_client_id():
                    return None
                cid = str(self.settings.value("spotify/client_id", ""))
            self.sp = spotify.Spotify(cid, str(self.settings.value("spotify/refresh_token", "") or ""),
                                      on_tokens=self.bus.sp_token.emit)
        return self.sp

    def _ask_client_id(self):
        old = str(self.settings.value("spotify/client_id", "") or "")
        dlg = SpotifyDialog(self, old)
        if not dlg.exec():
            return False
        cid = dlg.client_id()
        if cid != old:
            self.settings.setValue("spotify/client_id", cid)
            self.settings.setValue("spotify/refresh_token", "")  # token jest związany z aplikacją
            self.sp = None
        return True

    def _sp_save_token(self, token):
        self.settings.setValue("spotify/refresh_token", token)
        self.settings_win.refresh()

    def _connect_spotify(self):
        """Logowanie do Spotify (przeglądarka) i wczytanie Polubionych – z okna Ustawienia."""
        sp = self._spotify(ask=True)
        if sp is None:
            return
        if not sp.logged_in:
            self._flash("ZALOGUJ SIĘ DO SPOTIFY W PRZEGLĄDARCE…", ms=spotify.LOGIN_TIMEOUT * 1000)
        self._load_liked(force=True, interactive=True)
        self.settings_win.refresh()

    def _change_client_id(self):
        if self._ask_client_id():
            self._spotify()
            self._sp_check()
        self.settings_win.refresh()

    def _spotify_logout(self):
        if self.sp is not None:
            self.sp_jobs.put(self.sp.logout)  # po bieżącej operacji, żeby jej nie przerwać w połowie
        self.settings.setValue("spotify/refresh_token", "")
        self.heart.set_liked(False, animate=False)
        self._clear_matches()
        self.you_btn.setChecked(False)
        self._flash("WYLOGOWANO ZE SPOTIFY")
        self.settings_win.refresh()

    def _set_song_key(self, key):
        if key == self.song_key:
            return
        self.song_key = key
        self.heart.setEnabled(key is not None)
        self.heart.set_liked(False, animate=False)
        self._sp_check()

    def _sp_check(self):
        """Czy grany utwór już jest w Polubionych – tylko po zalogowaniu (bez otwierania przeglądarki)."""
        sp, key = self._spotify(), self.song_key
        if sp is None or key is None or not sp.logged_in:
            return
        if self.liked is not None and self.liked.match(*key)[0]:
            # utwór jest w Polubionych (może w innej wersji niż ta, którą znajduje wyszukiwanie)
            self.heart.set_liked(True, animate=False)
            return

        def job():
            try:
                track = sp.find_track(*key, interactive=False)
                liked = bool(track) and sp.is_saved(track["uri"], interactive=False)
            except Exception:
                return  # sprawdzenie to tylko podpowiedź – błędy pokazuje dopiero kliknięcie
            self.bus.spotify.emit({"key": key, "liked": liked})
        self.sp_jobs.put(job)

    def like(self):
        """Dodaje grany utwór do Polubionych (albo usuwa, gdy serce jest już pełne)."""
        key = self.song_key
        if key is None or self.heart.busy:
            return
        sp = self._spotify(ask=True)
        if sp is None:
            return
        on = not self.heart.liked
        saved = self.liked.uris(*key) if self.liked is not None and not on else set()
        self.heart.set_busy(True)
        if not sp.logged_in:
            self._flash("ZALOGUJ SIĘ DO SPOTIFY W PRZEGLĄDARCE…", ms=spotify.LOGIN_TIMEOUT * 1000)

        def job():
            res = {"key": key, "done": True}
            try:
                if saved:  # usuń wersje, które naprawdę są w Polubionych
                    for uri in saved:
                        sp.remove(uri)
                    res.update(liked=False, removed=sorted(saved), msg=f"Usunięto z Polubionych: {key[0]} – {key[1]}")
                    self.bus.spotify.emit(res)
                    return
                track = sp.find_track(*key)
                if track is None:
                    res.update(error=True, msg=f"Nie znaleziono na Spotify: {key[0]} – {key[1]}")
                else:
                    (sp.save if on else sp.remove)(track["uri"])
                    name = f"{track['artists']} – {track['name']}"
                    res.update(track=[track.get("artist_list") or [track["artists"]], track["name"], track["uri"]])
                    res.update(liked=on, msg=("Dodano do Polubionych: " if on else "Usunięto z Polubionych: ") + name)
            except spotify.SpotifyError as e:
                res.update(error=True, msg=str(e))
            except Exception as e:
                res.update(error=True, msg=f"Spotify: {e}")
            self.bus.spotify.emit(res)
        self.sp_jobs.put(job)

    def _sp_worker(self):
        while True:
            job = self.sp_jobs.get()
            try:
                job()
            except Exception:
                pass

    def on_spotify(self, res):
        if res.get("done"):
            self.heart.set_busy(False)
            if (res.get("track") or res.get("removed")) and "liked" in res:
                if self.liked is not None:  # Polubione w okienku od razu, bez czekania na odświeżenie
                    if res.get("removed"):
                        self.liked.remove_uris(res["removed"])
                    elif res["liked"]:
                        self.liked.add(*res["track"])
                    else:
                        self.liked.remove_uris([res["track"][2]])
                    try:
                        spotify.save_liked(self.liked_path, self.liked.tracks)
                    except OSError:
                        pass
                    self._update_matches(notify=False)
                else:
                    self._load_liked()  # właśnie zalogowano – wczytaj Polubione
        if res.get("key") == self.song_key and "liked" in res:
            liked = res["liked"]
            if not res.get("done") and not liked and self.liked is not None and self.liked.match(*res["key"])[0]:
                liked = True  # samo sprawdzenie (nie kliknięcie): lista Polubionych ma tu pierwszeństwo
            self.heart.set_liked(liked, animate=bool(res.get("done")))
        self.settings_win.refresh()
        if res.get("msg"):
            self._flash(res["msg"].upper(), error=res.get("error", False))
            self.heart.setToolTip(res["msg"])

    # --- aktualizacje (updater.py) ---

    def _check_updates(self, manual=False):
        """Pyta GitHuba o najnowsze wydanie; manual=True – pokaż wynik i ewentualny błąd w Ustawieniach."""
        if self.upd_loading or self.upd_cancel.is_set():
            return
        if manual:
            self.upd_manual = True
            self.upd_text, self.upd_color, self.upd_page = "Sprawdzam…", MUTED, None
        if not self.upd_checking:
            self.upd_checking = True

            def job():
                res = {"kind": "check"}
                try:
                    updater.cleanup()
                    res["release"] = updater.check()
                except updater.UpdateError as e:
                    res["error"] = str(e)
                except Exception:
                    res["error"] = "Nie udało się sprawdzić aktualizacji."
                self._emit_update(res)
            threading.Thread(target=job, daemon=True).start()
        self._show_update()

    def _emit_update(self, res):
        if self.upd_cancel.is_set():
            return
        try:
            self.bus.update.emit(res)
        except RuntimeError:
            pass  # okno zostało właśnie zamknięte

    def _start_update(self):
        """Kliknięcie „Aktualizuj”: ponowne sprawdzenie wydania (znalezione mogło być kilka godzin temu), pobranie
        i weryfikacja pliku, a potem instalator (Windows) albo DMG (macOS)."""
        rel = self.upd
        if rel is None or self.upd_loading or self.upd_cancel.is_set():
            return
        if rel["mode"] == "page":
            QDesktopServices.openUrl(QUrl(rel["page"]))
            return
        self.upd_loading = True
        self.upd_text, self.upd_color, self.upd_page = "Sprawdzam…", MUTED, None
        ready = self.upd_path

        def job():
            res = {"kind": "ready"}
            try:
                fresh = updater.check()
                self._emit_update({"kind": "fresh", "release": fresh})
                if fresh is None:
                    return
                if fresh["mode"] == "page":
                    raise updater.UpdateError("Nowe wydanie nie ma pliku dla tego systemu.")
                res["mode"] = fresh["mode"]
                path = ready
                if path is None or not updater.verify(path, fresh["asset"]):
                    path = updater.download(fresh["asset"], cancelled=self.upd_cancel.is_set,
                                            progress=lambda pct: self._emit_update({"kind": "progress", "pct": pct}))
                res["path"] = path
                if fresh["mode"] == "dmg" and not self.upd_cancel.is_set():
                    updater.open_dmg(path)
            except updater.Cancelled:
                return
            except updater.UpdateError as e:
                res["error"] = str(e)
            except Exception:
                res["error"] = "Aktualizacja się nie udała – spróbuj ponownie."
            self._emit_update(res)
        self.upd_thread = threading.Thread(target=job, daemon=True)
        self.upd_thread.start()
        self._show_update()

    def on_update(self, res):
        if self.upd_cancel.is_set():  # okno już zamknięte – niczego nie instaluj
            return
        if res["kind"] == "progress":
            if self.upd_loading:
                self.upd_text = f"Pobieram wersję {self.upd['version']}… {res['pct']}%"
                self.upd_btn.setText(f"  Pobieram {res['pct']}%")
                self.settings_win.refresh_update()
            return
        if res["kind"] == "fresh":  # wynik ponownego sprawdzenia po kliknięciu „Aktualizuj”
            self.upd = res["release"]
            if self.upd is None:  # wydanie wycofano
                self.upd_loading, self.upd_path = False, None
                self.upd_text, self.upd_color = "Masz najnowszą wersję.", MUTED
                self._flash("MASZ NAJNOWSZĄ WERSJĘ", color=MUTED)
            else:
                self.upd_text = f"Pobieram wersję {self.upd['version']}…"
        elif res["kind"] == "check":
            manual, self.upd_manual = self.upd_manual, False
            self.upd_checking = False
            if self.upd_loading:  # w trakcie pobierania nie podmieniaj wydania
                return
            if "error" not in res:
                if res["release"] != self.upd:
                    self.upd_path = None
                self.upd = res["release"]
                self.upd_text = "" if self.upd else "Masz najnowszą wersję." if manual else self.upd_text
                self.upd_color = MUTED
                if self.upd or manual:
                    self.upd_page = None
            elif manual:
                self.upd_text, self.upd_color = res["error"], ACCENT_HI
                self.upd_page = self.upd["page"] if self.upd else updater.RELEASES
        else:
            self.upd_loading = False
            self.upd_path = res.get("path")
            self.upd_text = ""
            if "error" in res:
                self._update_failed(res["error"])
            elif res["mode"] == "setup":
                self._run_installer(res["path"])
            else:
                self._show_dmg_help()
        self._show_update()

    def _update_failed(self, msg):
        """Błąd po kliknięciu „Aktualizuj” – razem z wyjściem awaryjnym: stroną wydania do ręcznej instalacji."""
        page = self.upd_page = self.upd["page"] if self.upd else updater.RELEASES
        self.upd_text, self.upd_color = msg, ACCENT_HI
        self._flash(msg.upper(), error=True)
        box = self._update_box("Aktualizacja się nie udała", f"{msg}\n\nMożesz też pobrać nową wersję ze strony wydania.")
        page_btn = box.addButton("Strona wydania", QMessageBox.AcceptRole)
        page_btn.setStyleSheet("min-width: 120px;")  # okno jest wąskie jak tekst i ucinałoby napis
        page_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(page)))
        box.setEscapeButton(box.addButton("Zamknij", QMessageBox.RejectRole))
        box.setDefaultButton(page_btn)
        box.open()

    def _update_box(self, title, text):
        """Okno z komunikatem o aktualizacji – najwyżej jedno naraz; nie blokuje programu."""
        if self.upd_box is not None:
            self.upd_box.close()
            self.upd_box.deleteLater()
        box = self.upd_box = QMessageBox(self)
        box.setWindowTitle("Aktualizacja")
        box.setText(title)
        box.setInformativeText(text)
        return box

    def _show_update(self):
        rel = self.upd
        if not self.upd_loading:
            page = rel is not None and rel["mode"] == "page"
            self.upd_btn.setText("  Nowa wersja" if page else "  Aktualizuj")
            if rel is not None:
                self.upd_btn.setToolTip(f"Jest nowa wersja {rel['version']} – " + (
                    "kliknij, żeby otworzyć stronę wydania" if page else
                    "kliknij, żeby ją pobrać i otworzyć obraz DMG" if rel["mode"] == "dmg" else
                    "kliknij, żeby ją pobrać i zainstalować.\nAplikacja sama się zamknie i uruchomi ponownie."))
        else:
            self.upd_btn.setText("  Pobieram…")
        self.upd_btn.setEnabled(not self.upd_loading)
        self.upd_btn.setVisible(rel is not None)
        self.settings_win.refresh_update()

    def _run_installer(self, path):
        """Windows: zatrzymaj radio, uruchom instalator i zamknij aplikację – instalator czeka na jej koniec,
        podmienia pliki i uruchamia nową wersję."""
        playing = self.current if self.state != "idle" else None
        self.player.stop(wait=3)
        self.link.detach()
        self.set_state("idle")
        try:
            updater.run_installer(path)
        except Exception:
            self._update_failed("Nie udało się uruchomić instalatora – spróbuj ponownie.")
            if playing is not None:
                self.play(playing)
            return
        self.settings.sync()
        self.close()
        QApplication.quit()  # także wtedy, gdy otwarte jest okno dialogowe

    def _show_dmg_help(self):
        """macOS: aplikacja nie podmienia się sama – pokaż, co zrobić z otwartym obrazem DMG."""
        box = self._update_box(
            f"Pobrano Open FM App {self.upd['version']}",
            "1. Zamknij Open FM App.\n"
            "2. W otwartym oknie przeciągnij Open FM App do Applications i wybierz „Zastąp”.\n"
            "3. Uruchom aplikację z folderu Aplikacje.\n\n"
            "Przy pierwszym uruchomieniu macOS może ją zablokować. Wejdź wtedy w Ustawienia systemowe → "
            "Prywatność i ochrona i kliknij „Otwórz mimo to”.")
        quit_btn = box.addButton("Zamknij Open FM App", QMessageBox.AcceptRole)
        box.setEscapeButton(box.addButton("Później", QMessageBox.RejectRole))
        box.setDefaultButton(quit_btn)
        quit_btn.clicked.connect(self.close)
        box.open()

    def _flash(self, text, error=False, ms=5000, color=None):
        self.flash_text = text
        self.status_lbl.setText(text)
        self.status_lbl.set_color(color or (ACCENT if error else SPOTIFY))
        self.flash_timer.start(ms)

    def _unflash(self):
        if self.status_lbl.text() == self.flash_text:  # nie nadpisuj komunikatu, który pojawił się w międzyczasie
            text, color = STATUS[self.state]
            self.status_lbl.setText(text)
            self.status_lbl.set_color(color)
        self.flash_text = None

    def closeEvent(self, e):
        self.upd_cancel.set()
        self.settings_win.close()
        self.player.stop()
        self.link.detach()
        if self.upd_thread is not None:
            self.upd_thread.join(1)  # zwykle zdąży usunąć niepełny plik; resztę posprząta updater.cleanup()
        super().closeEvent(e)


def main():
    if sys.platform == "win32":
        try:  # własna tożsamość w pasku zadań (nie grupuj z innymi programami Pythona)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenFM.Player")
        except Exception:
            pass
    if MAC:  # macOS liczy punkty czcionek przy 72 dpi – bez tego napisy są o 1/4 mniejsze niż w Windows
        QApplication.setAttribute(Qt.AA_Use96Dpi)
    app = QApplication(sys.argv)
    app.setApplicationName(openfm.APP_NAME)
    if MAC:
        app.setStyle("Fusion")  # natywny styl macOS gryzie się z własnymi arkuszami stylów
        if hasattr(app.styleHints(), "setColorScheme"):  # Qt 6.8+: ciemny pasek tytułu
            app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setFont(QFont(FONT, 10))
    app.setStyleSheet(stylesheet(arrow_png()))
    if ICON.exists() and not (MAC and getattr(sys, "frozen", False)):  # .app ma w Docku własną, ostrzejszą ikonę
        app.setWindowIcon(QIcon(str(ICON)))
    win = Window()
    app.aboutToQuit.connect(win.player.stop)  # ⌘Q i „Zakończ” z Docka nie mogą zostawić grającego mpv
    if MAC:
        QShortcut(QKeySequence(QKeySequence.Close), win, activated=win.close)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
