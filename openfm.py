#!/usr/bin/env python3
"""
Open FM w terminalu – bez przeglądarki, bez reklam.

Użycie:
    python openfm.py              # domyślna stacja z openfm.ini (jeśli ustawiona), potem menu
    python openfm.py --menu       # samo menu wyboru stacji (z tym, co teraz gra)
    python openfm.py praca        # od razu konkretna stacja (slug z URL-a open.fm albo numer z menu)
    python openfm.py --list       # lista wszystkich stacji

W menu:  wpisz numer -> gra | wpisz tekst -> filtruje | Enter -> wszystkie | q -> wyjście
Podczas grania:  q (w mpv) albo Ctrl+C -> powrót do menu

Wymaga odtwarzacza w PATH: mpv (zalecany), ffplay (z ffmpeg) albo VLC.
Brak zależności Pythona – tylko biblioteka standardowa.
"""
import configparser
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

APP_NAME = "Open FM App"
APP_VERSION = "1.8.0"  # to samo co AppVersion w installer.iss (przy wydaniu sprawdza to GitHub Actions)
API = "https://open.fm/api"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128 Safari/537.36"
POLL_SECONDS = 3  # z gzipem to tyle danych, co dawniej co 10 s bez kompresji


def _setup_macos():
    """Aplikacja uruchomiona z Findera ma w PATH tylko katalogi systemowe, więc nie widzi mpv z Homebrew
    ani odtwarzaczy z /Applications. Spakowana (.app) nie zna też certyfikatów – bez nich nie działa HTTPS."""
    extra = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin",
             "/Applications/mpv.app/Contents/MacOS", "/Applications/VLC.app/Contents/MacOS"]
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(path + [d for d in extra if d not in path])
    if getattr(sys, "frozen", False):
        os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/cert.pem")


if sys.platform == "darwin":
    _setup_macos()


def _config_path():
    """openfm.ini obok skryptu; dla skompilowanego exe (dist/OpenFM/OpenFM.exe) – obok exe
    albo w folderze projektu kilka poziomów wyżej, żeby przebudowa nie kasowała ustawień."""
    if getattr(sys, "frozen", False):
        here = Path(sys.executable).resolve().parent
        for d in (here, *list(here.parents)[:3]):
            if (d / "openfm.ini").exists():
                return d / "openfm.ini"
        return here / "openfm.ini"
    return Path(__file__).with_name("openfm.ini")


CONFIG = _config_path()


def set_console_icon():
    """Ikona okna konsoli (pasek zadań, Alt+Tab) – żeby odróżnić radio od innych programów Pythona.
    Działa w klasycznej konsoli Windows; w Windows Terminal ikonę okna wyznacza sam terminal."""
    icon = Path(__file__).with_name("openfm.ico")
    if sys.platform != "win32" or not icon.exists():
        return
    try:
        import ctypes
        from ctypes import wintypes
        kernel32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
        for kind, size in ((0, 16), (1, 32)):  # ICON_SMALL (pasek tytułu), ICON_BIG (pasek zadań)
            h = user32.LoadImageW(None, str(icon), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if h:
                user32.SendMessageW(hwnd, WM_SETICON, kind, h)
    except Exception:
        pass  # ikona to tylko ozdoba – nie może przeszkodzić w odtwarzaniu


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw)


def load_stations():
    # przy autostarcie sieć bywa jeszcze niegotowa – ponawiaj przez ok. 2 minuty
    for attempt in range(24):
        try:
            st = get_json(f"{API}/radio/stations").values()
            return sorted(st, key=lambda s: norm(s["name"]))
        except Exception as e:
            if attempt == 23:
                raise
            print(f"Brak połączenia ({e}) – ponawiam za 5 s…", flush=True)
            time.sleep(5)


# Stacje partnerskie (VOX FM, ESKA…) mają w API inną postać utworów: „VOX FM: Ava Max” zamiast „Ava Max”,
# znaki zapisane jako tekst „\u0026” zamiast „&” i dżingle nadawcy („VOX FM – W Rytmie Hitów”) w miejscu utworu.
_ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")
_BRAND = re.compile(r"^([^:]{2,40}):\s+(\S.*)$")
BRANDS = {"246": "VOX FM", "247": "ESKA Warszawa"}  # id stacji -> nadawca; kolejne wykrywane z przedrostka


def _unescape(text):
    return _ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), text)


def clean_song(sid, song):
    """Wpis utworu z API bez przedrostka nadawcy i z poprawnymi znakami. Dżingiel dostaje "jingle": True."""
    if not isinstance(song, dict):
        return song
    artist, title, text = (_unescape(str(song.get(k) or "")).strip() for k in ("artist", "title", "string"))
    m = _BRAND.match(artist)
    if m:
        brand, artist = m.group(1).strip(), m.group(2).strip()
        BRANDS[str(sid)] = brand
        if text.startswith(m.group(1) + ":"):
            text = text[len(m.group(1)) + 1:].strip()
    out = dict(song, artist=artist, title=title, string=text)
    if artist and artist == BRANDS.get(str(sid)):
        out["jingle"] = True  # zapowiedź / reklama nadawcy, nie utwór
    return out


def clean_playlists(data):
    for sid, entry in (data or {}).items():
        if isinstance(entry, dict):
            entry["currentSong"] = clean_song(sid, entry.get("currentSong"))
            entry["playlist"] = [clean_song(sid, e) for e in entry.get("playlist") or []]
    return data


def load_playlists():
    """{station_id(str): {"currentSong": {...}, "playlist": [3 następne utwory w kolejce]}}"""
    try:
        return clean_playlists(get_json(f"{API}/radio/playlist"))
    except Exception:
        return {}


class SongTracker:
    """API Open FM tuż po zmianie utworu potrafi przez chwilę oddawać poprzedni (nieaktualna kopia w cache).
    Taki powrót do poprzedniego utworu w ciągu FLAP_SECONDS od zmiany jest ignorowany – tytuł nie miga."""
    FLAP_SECONDS = 30

    def __init__(self):
        self.state = {}  # id stacji -> (utwór, poprzedni utwór, czas zmiany, wpis z API)

    def filter(self, data):
        now = time.monotonic()
        for sid, entry in data.items():
            song = ((entry or {}).get("currentSong") or {}).get("string")
            cur = self.state.get(sid)
            if not song or cur is None:
                if song:
                    self.state[sid] = (song, None, now, entry)
                continue
            last, prev, changed, last_entry = cur
            if song == last:
                self.state[sid] = (last, prev, changed, entry)
            elif song == prev and now - changed < self.FLAP_SECONDS:
                data[sid] = last_entry  # nieaktualna odpowiedź – zostaw nowszy utwór
            else:
                self.state[sid] = (song, last, now, entry)
        return data


def now_playing(playlists, station):
    song = (playlists.get(str(station["id"])) or {}).get("currentSong") or {}
    return song.get("string", "")


def signed_url(stream_url):
    q = urllib.parse.quote(stream_url, safe=":/")
    return get_json(f"{API}/user/token?fp={q}")["url"]


def norm(text):
    """małe litery bez polskich znaków – żeby 'zlote' znalazło 'Złote'"""
    text = text.lower().replace("ł", "l")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def find_mpv(console=True):
    """mpv z PATH albo – gdy PATH jeszcze się nie odświeżył po `winget install` – z folderu pakietów winget.
    console=True woli mpv.com (klawisz q w terminalu); console=False – mpv.exe, który działa bez okna
    i bez procesu pośredniczącego (mpv.com tylko uruchamia mpv.exe, więc jego zabicie zostawiałoby grający mpv)."""
    names = ("mpv.com", "mpv.exe") if console else ("mpv.exe",)
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    for name in names:
        for exe in packages.glob(f"mpv*/{name}"):
            return str(exe)
    return shutil.which("mpv")  # inne systemy


def player_cmd(url, title, extra=(), console=True):
    """extra – dodatkowe opcje mpv (urządzenie wyjściowe, equalizer, gniazdo IPC); ffplay/VLC je pomijają.
    console=False – dla programów z oknem (GUI), patrz find_mpv."""
    # odtwarzacze wyciszone, żeby nie zamazywały informacji o utworze;
    # przy zerwanym/zawieszonym streamie mają się zakończyć, żeby play() mógł połączyć ponownie
    mpv = find_mpv(console)
    if mpv:
        return [mpv, "--no-video", "--really-quiet", "--network-timeout=20",
                f"--force-media-title={title}", *extra, url]
    if shutil.which("ffplay"):
        # bez -autoexit ffplay po końcu streamu wisi w ciszy zamiast wyjść;
        # rw_timeout (µs) przerywa odczyt, który utknął (np. po uśpieniu komputera)
        return ["ffplay", "-nodisp", "-nostats", "-loglevel", "error", "-autoexit",
                "-rw_timeout", "20000000", "-window_title", title, url]
    for vlc in ("cvlc", "vlc"):
        if shutil.which(vlc):
            return [vlc, "--intf", "dummy", "--quiet", "--play-and-exit", url]
    sys.exit("Nie znaleziono odtwarzacza. Zainstaluj mpv (np. `winget install mpv` / `brew install mpv`).")


class SongWatcher(threading.Thread):
    """Co kilka sekund sprawdza, co gra na stacji, i wypisuje zmianę utworu."""

    def __init__(self, station):
        super().__init__(daemon=True)
        self.station = station
        self.stop_event = threading.Event()
        self.last = None
        self.tracker = SongTracker()

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.check()
            except Exception:
                pass  # nietypowa odpowiedź API nie może zabić wątku – spróbuj przy następnym odczycie
            self.stop_event.wait(POLL_SECONDS)

    def check(self):
        data = self.tracker.filter(load_playlists()).get(str(self.station["id"])) or {}
        song = (data.get("currentSong") or {}).get("string")
        if song and song != self.last:
            self.last = song
            print(f"  {time.strftime('%H:%M')}  ♪ {song}", flush=True)
            nxt = [p["string"] for p in data.get("playlist", []) if p.get("string")]
            if nxt:  # "playlist" w API to kolejka następnych utworów, nie historia
                print("         Za chwilę: " + "  |  ".join(nxt), flush=True)

    def stop(self):
        self.stop_event.set()


def play(station):
    """Gra do momentu, aż użytkownik wyjdzie (q / Ctrl+C). Przy zerwaniu streamu łączy ponownie."""
    title = f"Open FM – {station['name']}"
    print(f"\n▶ {title}   (q lub Ctrl+C = powrót do menu)\n")
    watcher = SongWatcher(station)
    watcher.start()
    try:
        while True:
            try:
                # świeży podpisany adres przy każdym połączeniu
                cmd = player_cmd(signed_url(station["streamUrl"]), title)
                code = subprocess.run(cmd).returncode
            except KeyboardInterrupt:
                return
            except Exception as e:
                print(f"Błąd: {e} – ponawiam za 5 s", flush=True)
                try:
                    time.sleep(5)
                except KeyboardInterrupt:
                    return
                continue
            # tylko w mpv da się wyjść klawiszem q (kod 0); ffplay (-nodisp) i VLC (dummy)
            # kończą się same wyłącznie wtedy, gdy stream się urwał
            if code == 0 and Path(cmd[0]).stem.lower() == "mpv":
                return
            print(f"{time.strftime('%H:%M')}  Połączenie zerwane – łączę ponownie…", flush=True)
            try:
                time.sleep(2)  # nie zasypuj serwera, gdy odtwarzacz od razu się kończy
            except KeyboardInterrupt:
                return
    finally:
        watcher.stop()
        print()


def show(items):
    playlists = load_playlists()
    width = len(str(len(items)))
    label = lambda s: s["name"] + (" [premium]" if s.get("premium") else "")
    name_w = min(max(len(label(s)) for s in items), 36)
    for i, s in enumerate(items, 1):
        name = label(s)
        song = now_playing(playlists, s)
        line = f"  {i:>{width}}. {name:<{name_w}}"
        if song:
            line += f"  ♪ {song}"
        print(line[:120])


def menu(stations):
    current = stations
    show(current)
    while True:
        try:
            q = input("\nNumer / szukaj / Enter = wszystkie / q = wyjście > ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return
        if q.lower() == "q":
            return
        if q.isdigit():
            n = int(q)
            if 1 <= n <= len(current):
                play(current[n - 1])
                show(current)
            else:
                print("Nie ma takiego numeru.")
            continue
        current = [s for s in stations if norm(q) in norm(s["name"]) or norm(q) in s["slug"]] if q else stations
        if not current:
            print("Nic nie znaleziono.")
            current = stations
        elif len(current) == 1:
            play(current[0])
            current = stations
            show(current)
        else:
            show(current)


def default_station():
    """Domyślna stacja z openfm.ini obok skryptu (numer z menu albo slug) – albo None."""
    cfg = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    cfg.read(CONFIG, encoding="utf-8")
    return cfg.get("openfm", "stacja", fallback="").strip() or None


def find_station(stations, key):
    if key.isdigit():
        n = int(key)
        return stations[n - 1] if 1 <= n <= len(stations) else None
    return next((s for s in stations if s["slug"] == key), None)


def main():
    set_console_icon()
    stations = load_stations()
    arg = sys.argv[1] if len(sys.argv) > 1 else None

    if arg == "--list":
        for s in stations:
            print(f"{s['slug']:<40} {s['name']}")
    elif arg and arg != "--menu":
        match = find_station(stations, arg)
        if not match:
            sys.exit(f"Nie ma stacji '{arg}'. Sprawdź: python openfm.py --list")
        play(match)
    else:
        print(f"{APP_NAME} – {len(stations)} stacji")
        key = default_station() if arg is None else None
        if key:
            match = find_station(stations, key)
            if match:
                play(match)
            else:
                print(f"Nie ma stacji '{key}' z {CONFIG.name} – pokazuję menu.")
        menu(stations)


if __name__ == "__main__":
    main()
