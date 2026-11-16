#!/usr/bin/env pythonw
"""
Open FM – proste okienko zamiast terminala (tkinter, bez dodatkowych zależności).

Użycie:
    pythonw openfm_gui.py      # bez okna konsoli (python openfm_gui.py też działa)

Korzysta z logiki z openfm.py (lista stacji, podpisywanie adresu, odtwarzacz mpv/ffplay/VLC)
i z tego samego openfm.ini – jeśli jest w nim domyślna stacja, zaczyna grać od razu.
"""
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import openfm

ICON = Path(__file__).with_name("openfm.ico")

BG = "#101013"
PANEL = "#18181d"
PANEL_HI = "#202027"
ROW_SEL = "#2d1218"
TEXT = "#f3f3f5"
MUTED = "#8d8d99"
ACCENT = "#ef0025"
ACCENT_HI = "#ff2a4a"
DOT_IDLE, DOT_PULSE = "#6b6b6b", "#d8d8d8"
FONT = "Segoe UI"

STATUS = {
    "idle": ("WYBIERZ STACJĘ", MUTED),
    "connecting": ("ŁĄCZĘ…", MUTED),
    "playing": ("GRA TERAZ", ACCENT),
    "reconnecting": ("POŁĄCZENIE ZERWANE – ŁĄCZĘ PONOWNIE…", MUTED),
}


class Player:
    """Odtwarzacz w tle: gra wybraną stację i sam łączy się ponownie po zerwaniu streamu."""

    def __init__(self, events):
        self.events = events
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

    def _emit(self, ev, *msg):
        if not ev.is_set():  # spóźnione komunikaty po zmianie stacji są pomijane
            self.events.put(msg)

    def _run(self, station, ev):
        title = f"Open FM – {station['name']}"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._emit(ev, "status", "connecting")
        while not ev.is_set():
            try:
                cmd = openfm.player_cmd(openfm.signed_url(station["streamUrl"]), title)
            except SystemExit:
                self._emit(ev, "error", "Nie znaleziono odtwarzacza – zainstaluj mpv, ffplay lub VLC.")
                return
            except Exception:
                self._emit(ev, "status", "reconnecting")
                if ev.wait(5):
                    return
                continue
            with self.lock:
                if ev.is_set():
                    return
                proc = self.proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=flags)
            self._emit(ev, "status", "playing")
            proc.wait()
            if ev.wait(2):  # nie zasypuj serwera, gdy odtwarzacz od razu się kończy
                return
            self._emit(ev, "status", "reconnecting")


class App:
    def __init__(self):
        self._setup_windows()
        self.root = root = tk.Tk()
        self.scale = root.winfo_fpixels("1i") / 96
        root.title("Open FM")
        root.configure(bg=BG)
        root.geometry(f"{self.px(940)}x{self.px(680)}")
        root.minsize(self.px(720), self.px(480))
        if ICON.exists():
            try:
                root.iconbitmap(default=str(ICON))
            except tk.TclError:
                pass

        self.events = queue.Queue()
        self.player = Player(self.events)
        self.stations, self.by_id = [], {}
        self.playlists = {}
        self.current = None
        self.state = "idle"
        self.pulse = False
        self.placeholder = True

        self._styles()
        self._build()
        root.update()
        self._dark_titlebar()

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-f>", lambda e: self.search.focus_set())
        threading.Thread(target=self._load_stations, daemon=True).start()
        self._pump()
        self._animate()

    # ---------- start / system ----------

    @staticmethod
    def _setup_windows():
        if sys.platform != "win32":
            return
        try:
            import ctypes
            # własna tożsamość w pasku zadań (nie grupuj z innymi programami Pythona)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenFM.Player")
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # ostre napisy na ekranach HiDPI
        except Exception:
            pass

    def _dark_titlebar(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            on = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
        except Exception:
            pass

    def px(self, n):
        return int(round(n * self.scale))

    # ---------- wygląd ----------

    def _styles(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                     rowheight=self.px(38), borderwidth=0, relief="flat", font=(FONT, 11))
        st.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        st.map("Treeview", background=[("selected", ROW_SEL)], foreground=[("selected", TEXT)])
        st.configure("Vertical.TScrollbar", background=PANEL_HI, troughcolor=PANEL, bordercolor=PANEL,
                     lightcolor=PANEL_HI, darkcolor=PANEL_HI, arrowcolor=PANEL_HI, relief="flat",
                     gripcount=0, width=self.px(10))
        st.map("Vertical.TScrollbar", background=[("active", "#33333d"), ("pressed", ACCENT)])
        # strzałki na końcach paska przewijania są zbędne
        st.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])

    def _build(self):
        root, px = self.root, self.px
        pad = px(24)

        # --- panel „teraz gra” ---
        head = tk.Frame(root, bg=PANEL, height=px(170))
        head.pack(fill="x")
        head.pack_propagate(False)
        head.grid_propagate(False)
        inner = tk.Frame(head, bg=PANEL)
        inner.pack(fill="both", expand=True, padx=pad, pady=px(20))
        inner.columnconfigure(1, weight=1)
        inner.rowconfigure(0, weight=1)

        size = px(104)
        self.logo = tk.Canvas(inner, width=size, height=size, bg=PANEL, highlightthickness=0)
        self.logo.grid(row=0, column=0, sticky="w")
        self.logo.create_oval(2, 2, size - 2, size - 2, fill=ACCENT, outline="")
        r = (size - 4) / 2 * 0.65
        c = size / 2
        self.logo.create_oval(c - r, c - r, c + r, c + r, fill="#000000", outline="")
        d = (size - 4) / 2 * 0.2
        self.dot = self.logo.create_oval(c - d, c - d, c + d, c + d, fill=DOT_IDLE, outline="")

        text = tk.Frame(inner, bg=PANEL)
        text.grid(row=0, column=1, sticky="nsew", padx=(px(22), px(12)))
        text.pack_propagate(False)
        self.status_lbl = tk.Label(text, bg=PANEL, fg=MUTED, font=(FONT, 9, "bold"), anchor="w")
        self.name_lbl = tk.Label(text, bg=PANEL, fg=TEXT, font=(FONT, 22, "bold"), anchor="w")
        self.song_lbl = tk.Label(text, bg=PANEL, fg=TEXT, font=(FONT, 13), anchor="w")
        self.prev_lbl = tk.Label(text, bg=PANEL, fg=MUTED, font=(FONT, 10), anchor="w")
        for w in (self.status_lbl, self.name_lbl, self.song_lbl, self.prev_lbl):
            w.pack(fill="x", pady=(0, px(2)))

        bs = px(68)
        self.btn = tk.Canvas(inner, width=bs, height=bs, bg=PANEL, highlightthickness=0, cursor="hand2")
        self.btn.grid(row=0, column=2, sticky="e")
        self.btn.bind("<Button-1>", lambda e: self.toggle())
        self.btn.bind("<Enter>", lambda e: self._draw_button(hover=True))
        self.btn.bind("<Leave>", lambda e: self._draw_button())

        # --- wyszukiwarka ---
        body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=pad, pady=(px(16), pad))
        box = tk.Frame(body, bg=PANEL, highlightthickness=1, highlightbackground=PANEL_HI,
                       highlightcolor=ACCENT)
        box.pack(fill="x")
        tk.Label(box, text="🔍", bg=PANEL, fg=MUTED, font=(FONT, 11)).pack(side="left", padx=(px(12), 0))
        self.search = tk.Entry(box, bg=PANEL, fg=MUTED, insertbackground=TEXT, relief="flat",
                               font=(FONT, 12), borderwidth=0)
        self.search.pack(side="left", fill="x", expand=True, padx=px(8), ipady=px(9))
        self._set_placeholder()
        self.search.bind("<FocusIn>", self._search_focus_in)
        self.search.bind("<FocusOut>", self._search_focus_out)
        self.search.bind("<KeyRelease>", lambda e: self.refresh_list())
        self.search.bind("<Escape>", self._search_clear)
        self.search.bind("<Return>", self._search_enter)
        self.search.bind("<Down>", self._to_list)

        # --- lista stacji ---
        listbox = tk.Frame(body, bg=PANEL)
        listbox.pack(fill="both", expand=True, pady=(px(12), 0))
        self.tree = ttk.Treeview(listbox, columns=("name", "song"), show="", selectmode="browse")
        self.tree.column("#0", width=0, stretch=False)
        self.tree.column("name", width=px(300), stretch=False)
        self.tree.column("song", stretch=True)
        self.tree.tag_configure("playing", foreground=ACCENT_HI)
        sb = ttk.Scrollbar(listbox, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(px(6), 0), pady=px(6))
        sb.pack(side="right", fill="y", padx=(0, px(4)), pady=px(6))
        self.tree.bind("<Double-1>", lambda e: self.play_selected())
        self.tree.bind("<Return>", lambda e: self.play_selected())
        self.tree.bind("<Up>", self._list_up)

        self.show_header(None)
        self.set_state("idle")
        self.name_lbl.config(text="Wczytuję stacje…")

    # ---------- wyszukiwarka ----------

    def _set_placeholder(self):
        self.placeholder = True
        self.search.delete(0, "end")
        self.search.insert(0, "Szukaj stacji…")
        self.search.config(fg=MUTED)

    def _search_focus_in(self, _):
        if self.placeholder:
            self.search.delete(0, "end")
            self.search.config(fg=TEXT)
            self.placeholder = False

    def _search_focus_out(self, _):
        if not self.search.get():
            self._set_placeholder()

    def _search_clear(self, _=None):
        self.search.delete(0, "end")
        self.refresh_list()
        self.tree.focus_set()

    def _search_enter(self, _):
        rows = self.tree.get_children()
        if rows:
            self.play(self.by_id[rows[0]])

    def _to_list(self, _):
        rows = self.tree.get_children()
        if rows:
            self.tree.focus_set()
            self.tree.selection_set(rows[0])
            self.tree.focus(rows[0])
        return "break"

    def _list_up(self, _):
        rows = self.tree.get_children()
        sel = self.tree.selection()
        if rows and sel and sel[0] == rows[0]:
            self.search.focus_set()
            return "break"

    def query(self):
        return "" if self.placeholder else openfm.norm(self.search.get().strip())

    # ---------- lista ----------

    def refresh_list(self):
        q = self.query()
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for s in self.stations:
            if q and q not in openfm.norm(s["name"]) and q not in s["slug"]:
                continue
            name = s["name"] + ("   premium" if s.get("premium") else "")
            song = openfm.now_playing(self.playlists, s)
            tags = ("playing",) if s is self.current else ()
            self.tree.insert("", "end", iid=str(s["id"]), values=(name, f"♪  {song}" if song else ""),
                             tags=tags)
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def update_songs(self):
        for iid in self.tree.get_children():
            song = openfm.now_playing(self.playlists, self.by_id[iid])
            self.tree.set(iid, "song", f"♪  {song}" if song else "")

    # ---------- sterowanie ----------

    def play_selected(self):
        sel = self.tree.selection()
        if sel:
            self.play(self.by_id[sel[0]])

    def play(self, station):
        if self.current is station and self.state != "idle":
            return
        self.set_current(station)
        self.set_state("connecting")
        self.player.play(station)

    def toggle(self):
        if self.state != "idle":
            self.player.stop()
            self.set_state("idle")
        elif self.current:
            self.player.play(self.current)
            self.set_state("connecting")
        else:
            self.play_selected()

    def set_current(self, station):
        prev = self.current
        self.current = station
        for s in (prev, station):
            if s is not None and self.tree.exists(str(s["id"])):
                self.tree.item(str(s["id"]), tags=("playing",) if s is station else ())
        self.show_header(station)
        self.root.title(f"Open FM – {station['name']}")

    def set_state(self, state):
        self.state = state
        text, color = STATUS[state]
        self.status_lbl.config(text=text, fg=color)
        self.pulse = False
        self.logo.itemconfig(self.dot, fill=DOT_IDLE)
        self._draw_button()
        if state == "idle":
            self.root.title("Open FM")

    def show_header(self, station):
        if station is None:
            self.name_lbl.config(text="Open FM")
            self.song_lbl.config(text="")
            self.prev_lbl.config(text="")
            return
        self.name_lbl.config(text=station["name"])
        data = self.playlists.get(str(station["id"])) or {}
        song = (data.get("currentSong") or {}).get("string")
        self.song_lbl.config(text=f"♪  {song}" if song else "")
        prev = [p["string"] for p in data.get("playlist", []) if p.get("string")][:3]
        self.prev_lbl.config(text=("Wcześniej:  " + "   •   ".join(prev)) if prev else "")

    def _draw_button(self, hover=False):
        c = self.btn
        c.delete("all")
        s = int(c["width"])
        c.create_oval(2, 2, s - 2, s - 2, fill=ACCENT_HI if hover else ACCENT, outline="")
        m = s / 2
        u = s * 0.17
        if self.state == "idle":
            c.create_polygon(m - u * 0.7, m - u * 1.2, m - u * 0.7, m + u * 1.2, m + u * 1.4, m,
                             fill="white", outline="")
        else:
            c.create_rectangle(m - u, m - u, m + u, m + u, fill="white", outline="")

    def _animate(self):
        if self.state == "playing":
            self.pulse = not self.pulse
            self.logo.itemconfig(self.dot, fill=DOT_PULSE if self.pulse else DOT_IDLE)
        self.root.after(700, self._animate)

    # ---------- wątki w tle ----------

    def _load_stations(self):
        try:
            stations = openfm.load_stations()
        except Exception:
            self.events.put(("fatal", "Brak połączenia z open.fm."))
            return
        self.events.put(("stations", stations))
        while True:
            data = openfm.load_playlists()
            if data:
                self.events.put(("playlists", data))
            threading.Event().wait(openfm.POLL_SECONDS)

    def _pump(self):
        try:
            while True:
                kind, *rest = self.events.get_nowait()
                getattr(self, f"on_{kind}")(*rest)
        except queue.Empty:
            pass
        self.root.after(150, self._pump)

    def on_stations(self, stations):
        self.stations = stations
        self.by_id = {str(s["id"]): s for s in stations}
        self.name_lbl.config(text="Open FM")
        self.refresh_list()
        key = openfm.default_station()
        match = openfm.find_station(stations, key) if key else None
        if match:
            self.tree.selection_set(str(match["id"]))
            self.tree.see(str(match["id"]))
            self.play(match)

    def on_playlists(self, data):
        self.playlists = data
        self.update_songs()
        if self.current:
            self.show_header(self.current)

    def on_status(self, state):
        if self.state != "idle":  # po „stop” spóźnione komunikaty nie wznawiają statusu
            self.set_state(state)

    def on_error(self, msg):
        self.set_state("idle")
        self.status_lbl.config(text=msg.upper(), fg=ACCENT)

    def on_fatal(self, msg):
        self.name_lbl.config(text="Open FM")
        self.status_lbl.config(text=msg.upper(), fg=ACCENT)

    # ---------- koniec ----------

    def close(self):
        self.player.stop()
        self.root.destroy()


def main():
    App().root.mainloop()


if __name__ == "__main__":
    main()
