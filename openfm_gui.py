#!/usr/bin/env pythonw
"""
Open FM – okienko (PySide6) zamiast terminala.

Użycie:
    pythonw openfm_gui.py      # bez okna konsoli (python openfm_gui.py też działa)
    OpenFM.exe                 # wersja skompilowana (patrz README: build.bat)

Korzysta z logiki z openfm.py (lista stacji, podpisywanie adresu, odtwarzacz mpv/ffplay/VLC)
i z tego samego openfm.ini – jeśli jest w nim domyślna stacja, zaczyna grać od razu.
Wymaga: pip install PySide6
"""
import ctypes
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import (QObject, QPointF, QRectF, QSize, QSortFilterProxyModel, Qt, QTimer,
                            Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QKeySequence, QPainter, QPainterPath,
                           QPen, QPixmap, QShortcut, QStandardItem, QStandardItemModel)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListView, QMainWindow, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

import openfm

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # _MEIPASS = wersja z PyInstallera
ICON = BASE / "openfm.ico"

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

STYLE = f"""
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
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._status(ev, "connecting")
        while not ev.is_set():
            try:
                cmd = openfm.player_cmd(openfm.signed_url(station["streamUrl"]), title)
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
                    stderr=subprocess.DEVNULL, creationflags=flags)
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
    def __init__(self, autoload=True):
        super().__init__()
        self.setWindowTitle("Open FM")
        self.resize(940, 680)
        self.setMinimumSize(720, 480)
        self.bus = Bus()
        self.player = Player(self.bus)
        self.stations, self.by_id, self.items = [], {}, {}
        self.playlists = {}
        self.current = None
        self.state = "idle"
        self._dark_done = False

        self._build()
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
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        if autoload:
            threading.Thread(target=self._load, daemon=True).start()

    # --- budowa ---

    def _build(self):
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
        self.search = SearchEdit()
        self.search.setPlaceholderText("Szukaj stacji…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(search_icon(), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda t: self.proxy.set_query(t))
        self.search.returnPressed.connect(self._search_enter)
        self.search.down.connect(self._to_list)
        body.addWidget(self.search)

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

    def showEvent(self, e):
        super().showEvent(e)
        if not self._dark_done and sys.platform == "win32":  # ciemny pasek tytułu (Windows 10/11)
            self._dark_done = True
            try:
                on = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(int(self.winId()), 20, ctypes.byref(on), 4)
            except Exception:
                pass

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
        if self.state != "idle":  # po „stop” spóźnione komunikaty nie wznawiają statusu
            self.set_state(state)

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
    app.setStyleSheet(STYLE)
    if ICON.exists():
        app.setWindowIcon(QIcon(str(ICON)))
    win = Window()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
