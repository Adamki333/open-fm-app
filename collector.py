#!/usr/bin/env python3
"""
Zbieracz historii Open FM i ranking stacji pod Twoje Polubione na Spotify.

Open FM nie publikuje pełnej listy utworów stacji – API podaje tylko bieżący utwór i 3 następne
w kolejce (dla wszystkich stacji jednym zapytaniem). Zbieracz zapisuje je co minutę do bazy SQLite,
więc z czasem powstaje lista tego, co naprawdę grają wszystkie stacje.

Użycie:
    python collector.py                # zbiera bez końca (co 60 s), Ctrl+C kończy
    python collector.py --once         # jeden odczyt i koniec (np. z Harmonogramu zadań)
    python collector.py --status       # ile już zebrano
    python collector.py --ranking      # ranking stacji wg Polubionych na Spotify (z zebranej historii)
    python collector.py --now          # stacje grające teraz Twój polubiony utwór + polecane stacje
    python collector.py --live         # to samo, odświeżane na bieżąco
    python collector.py --songs SLUG   # najczęściej grane utwory stacji (slug albo id)

Baza: %APPDATA%\\OpenFM\\historia.sqlite (inne systemy: ~/.config/OpenFM/historia.sqlite), albo --db.
Do rankingu potrzebne jest logowanie do Spotify z okienka (serce) – ten sam Client ID i token.
Tylko biblioteka standardowa.
"""
import argparse
import configparser
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import openfm
from openfm import API, get_json, norm

INTERVAL = 60  # s; kolejka (bieżący + 3 następne) obejmuje ok. 12 min, ale niektóre stacje nie mają kolejki
STATIONS_REFRESH = 6 * 3600  # s; co tyle odświeżana jest lista nazw stacji
MIN_PLAYS = 30  # stacje z mniejszą liczbą zebranych utworów nie trafiają do rankingu


def settings_dir():
    """Ten sam folder, którego używa okienko (QSettings, IniFormat, UserScope)."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "OpenFM"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "OpenFM"


# ---------- baza ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY,
    station_id INTEGER NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    song TEXT NOT NULL,
    played_at INTEGER NOT NULL,   -- czas odczytu (unix); dla utworów wywnioskowanych z kolejki przybliżony
    inferred INTEGER NOT NULL     -- 1 = nie widziany jako bieżący, ale był w kolejce między odczytami
);
CREATE INDEX IF NOT EXISTS plays_station ON plays(station_id);
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY, name TEXT, slug TEXT, premium INTEGER, updated INTEGER
);
CREATE TABLE IF NOT EXISTS state (
    station_id INTEGER PRIMARY KEY,
    window TEXT NOT NULL,         -- JSON: [bieżący, następny, …] z ostatniego odczytu
    prev TEXT,                    -- poprzedni bieżący utwór (do odsiewania nieaktualnych odpowiedzi API)
    updated INTEGER NOT NULL
);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.executescript(SCHEMA)
    return db


def save_stations(db):
    now = int(time.time())
    rows = [(s["id"], s["name"], s["slug"], int(bool(s.get("premium"))), now)
            for s in get_json(f"{API}/radio/stations").values()]
    with db:
        db.executemany("INSERT OR REPLACE INTO stations VALUES (?, ?, ?, ?, ?)", rows)
    return len(rows)


def _item(entry):
    """(artysta, tytuł, napis) z wpisu API albo None."""
    song = (entry or {}).get("string") or ""
    if not song.strip():
        return None
    return ((entry.get("artist") or "").strip(), (entry.get("title") or "").strip(), song.strip())


def new_plays(window, old, prev):
    """Które utwory z odczytu `window` ([bieżący, następne…]) są nowe względem poprzedniego odczytu `old`.
    Zwraca (lista (utwór, wywnioskowany?), czy zapisać nowy stan)."""
    cur = window[0]
    if not old:
        return [(cur, False)], True
    if cur[2] == old[0][2]:
        return [], True  # ten sam utwór – odśwież tylko kolejkę
    if prev and cur[2] == prev:
        return [], False  # API chwilowo oddało poprzedni utwór (patrz openfm.SongTracker) – pomiń
    played = [o[2] for o in old]
    if cur[2] in played[1:]:
        i = played.index(cur[2])
        # utwory między poprzednim a obecnym bieżącym były w kolejce, więc musiały zostać zagrane
        return [(o, True) for o in old[1:i]] + [(cur, False)], True
    return [(cur, False)], True  # przerwa w odczytach albo stacja bez kolejki


def collect(db):
    """Jeden odczyt wszystkich stacji. Zwraca liczbę dopisanych utworów."""
    data = get_json(f"{API}/radio/playlist")
    now = int(time.time())
    states = {sid: (json.loads(w), p) for sid, w, p in db.execute("SELECT station_id, window, prev FROM state")}
    added = 0
    with db:
        for sid, entry in data.items():
            if not isinstance(entry, dict) or not str(sid).isdigit():
                continue
            cur = _item(entry.get("currentSong"))
            if not cur:
                continue
            window = [cur] + [x for x in map(_item, entry.get("playlist") or []) if x]
            old, prev = states.get(int(sid), ([], None))
            old = [tuple(o) for o in old]
            plays, keep = new_plays(window, old, prev)
            for (artist, title, song), inferred in plays:
                db.execute("INSERT INTO plays (station_id, artist, title, song, played_at, inferred) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (int(sid), artist, title, song, now, int(inferred)))
            added += len(plays)
            if keep:
                new_prev = old[0][2] if old and old[0][2] != cur[2] else prev
                db.execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?)",
                           (int(sid), json.dumps(window, ensure_ascii=False), new_prev, now))
    return added


def run_loop(db, interval):
    print(f"Zbieram historię wszystkich stacji co {interval} s – Ctrl+C kończy.", flush=True)
    stations_at = 0.0
    while True:
        try:
            if time.time() - stations_at > STATIONS_REFRESH:
                save_stations(db)
                stations_at = time.time()
            added = collect(db)
            total = db.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
            print(f"{time.strftime('%H:%M')}  +{added} utworów (razem {total})", flush=True)
        except KeyboardInterrupt:
            raise
        except Exception as e:  # brak sieci, nietypowa odpowiedź – spróbuj przy następnym odczycie
            print(f"{time.strftime('%H:%M')}  Błąd: {e}", flush=True)
        time.sleep(interval)


def status(db):
    total, first, last, n_st = db.execute(
        "SELECT COUNT(*), MIN(played_at), MAX(played_at), COUNT(DISTINCT station_id) FROM plays").fetchone()
    if not total:
        print("Baza jest pusta – uruchom najpierw: python collector.py")
        return
    unique = db.execute("SELECT COUNT(DISTINCT song) FROM plays").fetchone()[0]
    hours = (last - first) / 3600
    fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    print(f"Utworów: {total} (różnych: {unique}) ze {n_st} stacji")
    print(f"Od {fmt(first)} do {fmt(last)} ({hours:.1f} h)")
    enough = db.execute("SELECT COUNT(*) FROM (SELECT station_id FROM plays GROUP BY station_id "
                        "HAVING COUNT(*) >= ?)", (MIN_PLAYS,)).fetchone()[0]
    print(f"Stacji z co najmniej {MIN_PLAYS} utworami (wejdą do rankingu): {enough}")


def find_station_id(db, key):
    if key.isdigit():
        return int(key)
    row = db.execute("SELECT id FROM stations WHERE slug = ?", (key,)).fetchone()
    return row[0] if row else None


def songs(db, key, top):
    sid = find_station_id(db, key)
    if sid is None:
        sys.exit(f"Nie ma stacji '{key}'. Sprawdź: python openfm.py --list")
    name = (db.execute("SELECT name FROM stations WHERE id = ?", (sid,)).fetchone() or [key])[0]
    rows = db.execute("SELECT song, COUNT(*) c FROM plays WHERE station_id = ? GROUP BY song "
                      "ORDER BY c DESC, song LIMIT ?", (sid, top)).fetchall()
    total = db.execute("SELECT COUNT(*) FROM plays WHERE station_id = ?", (sid,)).fetchone()[0]
    print(f"{name}: {total} zebranych utworów\n")
    for song, c in rows:
        print(f"  {c:>4}×  {song}")


# ---------- Spotify ----------

SPLIT_ARTISTS = re.compile(r"\s*(?:&|,|/|\+|;|\bfeat\.?|\bft\.?|\bfeaturing\b|\bx\b|\bvs\.?|\bwith\b)\s*", re.I)


def artist_keys(artist):
    return {k for k in (re.sub(r"[^\w]+", " ", norm(a)).strip() for a in SPLIT_ARTISTS.split(artist)) if k}


def title_key(title):
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", title)  # bez „(Radio Edit)”, „[feat. …]”
    t = re.sub(r"\s+-\s+.*$", "", t)  # bez „ - Remastered 2011”
    t = re.split(r"\s+(?:feat\.?|ft\.?)\s+", t, flags=re.I)[0]
    return re.sub(r"[^\w]+", " ", norm(t)).strip() or norm(title).strip()


class GuiSettings:
    """Client ID i token Spotify z ustawień okienka (%APPDATA%\\OpenFM\\OpenFM.ini).
    Zapis zmienia tylko linię refresh_token, żeby nie naruszyć reszty pliku QSettings."""

    def __init__(self):
        self.path = settings_dir() / "OpenFM.ini"
        cfg = configparser.ConfigParser(interpolation=None, strict=False)
        cfg.read(self.path, encoding="utf-8")
        get = lambda k: cfg.get("spotify", k, fallback="").strip().strip('"')
        self.client_id, self.refresh_token = get("client_id"), get("refresh_token")

    def save_token(self, token):
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return
        m = re.search(r"(?ms)^\[spotify\]\s*$(.*?)(?=^\[|\Z)", text)
        if not m:
            return
        section = re.sub(r"(?m)^refresh_token=.*$", lambda _: f"refresh_token={token}", m.group(1), count=1)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text[:m.start(1)] + section + text[m.end(1):], encoding="utf-8")
        os.replace(tmp, self.path)


LIKED_MAX_AGE = 12 * 3600  # s; po tym czasie Polubione są pobierane ze Spotify od nowa


def fetch_liked():
    """[[artyści], tytuł] z Polubionych na Spotify (pobiera wszystkie strony)."""
    import spotify
    gs = GuiSettings()
    if not spotify.valid_client_id(gs.client_id):
        sys.exit("Brak Client ID Spotify – zaloguj się najpierw w okienku (serce obok przycisku play).")
    sp = spotify.Spotify(gs.client_id, gs.refresh_token, on_tokens=gs.save_token)
    out, offset, total = [], 0, None
    while total is None or offset < total:
        try:
            page = sp._api("GET", "/me/tracks", {"limit": 50, "offset": offset}) or {}
        except spotify.SpotifyError as e:
            sys.exit(str(e))
        items = page.get("items") or []
        total = page.get("total", 0)
        for it in items:
            t = (it or {}).get("track") or (it or {}).get("item") or {}
            if t.get("name"):
                out.append([[a["name"] for a in t.get("artists") or []], t["name"]])
        print(f"\rPobieram Polubione ze Spotify… {min(offset + 50, total)}/{total}", end="", flush=True)
        if not items:
            break
        offset += 50
    print()
    return out


class Liked:
    """Polubione ze Spotify (z pamięci podręcznej liked.json, odświeżanej co LIKED_MAX_AGE)
    i dopasowywanie do napisów z Open FM."""

    def __init__(self, refresh=False):
        cache = settings_dir() / "liked.json"
        data = None
        if not refresh:
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                if time.time() - data["fetched"] > LIKED_MAX_AGE:
                    data = None
            except (OSError, ValueError, KeyError, TypeError):
                data = None
        if data is None:
            data = {"fetched": int(time.time()), "tracks": fetch_liked()}
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.tracks = data["tracks"]
        if not self.tracks:
            sys.exit("Brak Polubionych na Spotify – nie ma do czego porównać.")
        self.artists, self.songs = set(), set()
        for artists, name in self.tracks:
            t = title_key(name)
            for a in artists:
                for k in artist_keys(a):
                    self.artists.add(k)
                    self.songs.add((k, t))
        self._memo = {}

    def match(self, artist, title):
        """(utwór z Polubionych?, wykonawca z Polubionych?)"""
        key = (artist, title)
        if key not in self._memo:
            arts, t = artist_keys(artist), title_key(title)
            self._memo[key] = (any((a, t) in self.songs for a in arts), bool(arts & self.artists))
        return self._memo[key]


def history_scores(db, liked, min_plays):
    """{id stacji: (utworów, % z Polubionych, % od Twoich wykonawców)} dla stacji z min. min_plays utworami."""
    stats = {}
    rows = db.execute("SELECT station_id, artist, title, COUNT(*) FROM plays WHERE artist != '' "
                      "GROUP BY station_id, artist, title")
    for sid, artist, title, n in rows:
        song_hit, artist_hit = liked.match(artist, title)
        s = stats.setdefault(sid, [0, 0, 0])
        s[0] += n
        s[1] += n * song_hit
        s[2] += n * artist_hit
    return {sid: (n, hs / n, ha / n) for sid, (n, hs, ha) in stats.items() if n >= min_plays}


def ranking(db, min_plays, top, refresh):
    liked = Liked(refresh)
    scores = history_scores(db, liked, min_plays)
    # utwór z Polubionych liczy się podwójnie (jest też od Twojego wykonawcy)
    ranked = sorted(((sid, *v) for sid, v in scores.items()), key=lambda r: r[2] + r[3], reverse=True)
    names = dict(db.execute("SELECT id, name FROM stations"))
    skipped = db.execute("SELECT COUNT(DISTINCT station_id) FROM plays").fetchone()[0] - len(ranked)

    print(f"\n{len(liked.tracks)} Polubionych, {len(liked.artists)} wykonawców. Ranking {len(ranked)} stacji "
          f"(min. {min_plays} zebranych utworów):\n")
    print(f"  {'#':>3}  {'Stacja':<34} {'utworów':>7}  {'Polubione':>9}  {'Twoi wyk.':>9}")
    for i, (sid, n, ps, pa) in enumerate(ranked[:top], 1):
        print(f"  {i:>3}. {(names.get(sid) or str(sid))[:34]:<34} {n:>7}  {ps:>8.0%}  {pa:>9.0%}")
    if skipped:
        print(f"\nPominięto {skipped} stacji z mniej niż {min_plays} utworami – zbieraj dłużej.")
    if not ranked:
        print("Za mało danych – zbieraj przez kilka dni (python collector.py --status).")


# ---------- na żywo ----------

NOW_REFRESH = 15  # s między odświeżeniami w trybie --live


def now_report(db, liked, data, top, min_plays, hist=None):
    """Tekst: stacje grające teraz utwór z Polubionych + polecane stacje (teraz, kolejka, historia)."""
    stations = {sid: (name, slug, prem) for sid, name, slug, prem in
                db.execute("SELECT id, name, slug, premium FROM stations")}
    hist = history_scores(db, liked, min_plays) if hist is None else hist
    playing, recs = [], []
    for sid, entry in data.items():
        if not isinstance(entry, dict) or not str(sid).isdigit() or int(sid) not in stations:
            continue
        cur = _item(entry.get("currentSong"))
        if not cur:
            continue
        nxt = [x for x in map(_item, entry.get("playlist") or []) if x]
        name, slug, prem = stations[int(sid)]
        label = name + (" [premium]" if prem else "")
        cur_song, cur_artist = liked.match(cur[0], cur[1])
        score, why = 0.0, []
        if cur_song:
            playing.append((label, slug, cur[2]))
            score += 3
        elif cur_artist:
            score += 1.5
            why.append("teraz Twój wykonawca")
        soon = [(x, *liked.match(x[0], x[1])) for x in nxt]
        soon_songs = [x[2] for x, s, _ in soon if s]
        soon_artists = sum(1 for _, s, a in soon if a and not s)
        score += len(soon_songs) + 0.4 * soon_artists
        if soon_songs:
            why.append("za chwilę ♥ " + ", ".join(soon_songs))
        if soon_artists:
            why.append(f"w kolejce {soon_artists}× Twój wykonawca")
        if int(sid) in hist:
            n, ps, pa = hist[int(sid)]
            score += 2 * (ps + pa)
            why.append(f"historia: {ps:.0%} Polubionych, {pa:.0%} Twoich wykonawców")
        if score > 0:
            recs.append((score, label, slug, cur[2], why))

    lines = [f"{time.strftime('%H:%M:%S')}  –  {len(liked.tracks)} Polubionych ze Spotify", ""]
    if playing:
        lines.append("♥ Teraz grają Twoje Polubione:")
        lines += [f"    {label} ({slug})  –  {song}" for label, slug, song in sorted(playing)]
    else:
        lines.append("♥ Żadna stacja nie gra teraz utworu z Twoich Polubionych.")
    lines += ["", "Polecane teraz:"]
    recs.sort(key=lambda r: r[0], reverse=True)
    for i, (score, label, slug, song, why) in enumerate(recs[:top], 1):
        lines.append(f"  {i:>2}. {label} ({slug})  ♪ {song}")
        if why:
            lines.append("      " + " · ".join(why))
    if not recs:
        lines.append("    nic pasującego w tej chwili")
    lines += ["", "Granie: python openfm.py <slug>"]
    return "\n".join(lines)


def now(db, top, min_plays, live, refresh):
    liked = Liked(refresh)
    if not db.execute("SELECT 1 FROM stations LIMIT 1").fetchone():
        save_stations(db)
    if not live:
        print(now_report(db, liked, get_json(f"{API}/radio/playlist"), top, min_plays))
        return
    tracker = openfm.SongTracker()
    hist, hist_at, last = None, 0.0, None
    while True:
        try:
            data = tracker.filter(get_json(f"{API}/radio/playlist"))
            if time.time() - hist_at > 600:  # historia zmienia się powoli – licz ją co 10 min
                hist, hist_at = history_scores(db, liked, min_plays), time.time()
            text = now_report(db, liked, data, top, min_plays, hist)
            body = text.split("\n", 1)[1]  # bez godziny – drukuj tylko przy zmianie
            if body != last:
                print("\n" + "─" * 70 + "\n" + text, flush=True)
                last = body
        except Exception as e:
            print(f"{time.strftime('%H:%M')}  Błąd: {e}", flush=True)
        time.sleep(NOW_REFRESH)


def main():
    p = argparse.ArgumentParser(description="Historia utworów Open FM i ranking stacji wg Spotify.")
    p.add_argument("--db", default=str(settings_dir() / "historia.sqlite"), help="plik bazy SQLite")
    p.add_argument("--interval", type=int, default=INTERVAL, help="co ile sekund odczyt (domyślnie 60)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true", help="jeden odczyt i koniec")
    g.add_argument("--status", action="store_true", help="podsumowanie zebranych danych")
    g.add_argument("--ranking", action="store_true", help="ranking stacji wg Polubionych na Spotify")
    g.add_argument("--songs", metavar="STACJA", help="najczęściej grane utwory stacji (slug albo id)")
    g.add_argument("--now", action="store_true", help="co teraz gra z Twoich Polubionych + polecane stacje")
    g.add_argument("--live", action="store_true", help="jak --now, ale odświeżane na bieżąco (Ctrl+C kończy)")
    p.add_argument("--min", type=int, default=MIN_PLAYS, help=f"min. utworów stacji w rankingu ({MIN_PLAYS})")
    p.add_argument("--top", type=int, help="ile pozycji pokazać (ranking 30, polecane 5)")
    p.add_argument("--refresh", action="store_true", help="pobierz Polubione ze Spotify od nowa")
    args = p.parse_args()

    db = connect(args.db)
    if args.status:
        status(db)
    elif args.ranking:
        ranking(db, args.min, args.top or 30, args.refresh)
    elif args.now or args.live:
        openfm.set_console_icon()
        try:
            now(db, args.top or 5, args.min, args.live, args.refresh)
        except KeyboardInterrupt:
            print()
    elif args.songs:
        songs(db, args.songs, args.top or 30)
    elif args.once:
        if not db.execute("SELECT 1 FROM stations LIMIT 1").fetchone():
            save_stations(db)
        collect(db)
    else:
        openfm.set_console_icon()
        try:
            run_loop(db, max(10, args.interval))
        except KeyboardInterrupt:
            print()


if __name__ == "__main__":
    main()
