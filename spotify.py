"""
Spotify – dodawanie granego utworu do „Polubionych” (Web API).

Logowanie: OAuth 2.0 z PKCE – potrzebny jest tylko Client ID własnej aplikacji ze strony
https://developer.spotify.com/dashboard (bez sekretu). Przeglądarka wraca na lokalny adres
REDIRECT, gdzie czeka na nią mały serwer HTTP. Tylko biblioteka standardowa.

Endpointy wg zmian Spotify z lutego 2026: zapis/usuwanie/sprawdzanie przez /me/library (uris=…),
wyszukiwanie z limitem maks. 10.
"""
import base64
import hashlib
import http.server
import json
import re
import secrets
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from openfm import norm

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
PORT = 8888
REDIRECT = f"http://127.0.0.1:{PORT}/callback"  # Spotify nie przyjmuje już „localhost” – tylko 127.0.0.1
SCOPES = "user-library-read user-library-modify"
LOGIN_TIMEOUT = 180  # s na zalogowanie w przeglądarce
DASHBOARD = "https://developer.spotify.com/dashboard"

PAGE = """<!doctype html><meta charset="utf-8"><title>Open FM</title>
<body style="background:#101013;color:#f3f3f5;font:16px 'Segoe UI',sans-serif;display:grid;place-items:center;height:90vh">
<div style="text-align:center"><h2>{title}</h2><p style="color:#8d8d99">Możesz zamknąć tę kartę i wrócić do Open FM.</p></div>"""


class SpotifyError(Exception):
    pass


def valid_client_id(text):
    return bool(re.fullmatch(r"[0-9a-fA-F]{32}", text.strip()))


def _detail(err):
    """Krótki opis błędu z odpowiedzi Spotify (JSON) – albo sam kod HTTP."""
    try:
        body = json.loads(err.read() or b"{}")
    except Exception:
        return str(err.code)
    e = body.get("error")
    if isinstance(e, dict):
        return e.get("message") or str(err.code)
    return body.get("error_description") or e or str(err.code)


class _Server(socketserver.TCPServer):
    """Bez socket.getfqdn() z HTTPServer – na niektórych Windowsach trwa to kilka sekund."""
    allow_reuse_address = False


class Spotify:
    """Klient Web API. Metody są blokujące – wywołuj je z wątku w tle.
    on_tokens(refresh_token) – wywoływane po każdej zmianie tokenu odświeżania (do zapisania w ustawieniach)."""

    def __init__(self, client_id, refresh_token="", on_tokens=None):
        self.client_id = client_id.strip()
        self.refresh_token = refresh_token or ""
        self.access_token = ""
        self.expires = 0.0
        self.on_tokens = on_tokens
        self.lock = threading.RLock()
        self.cache = {}  # (artysta, tytuł) -> utwór ze Spotify albo None

    @property
    def logged_in(self):
        return bool(self.refresh_token)

    def logout(self):
        with self.lock:
            self.refresh_token = self.access_token = ""
            self.expires = 0.0
            self._tokens_changed()

    # ---------- tokeny ----------

    def _tokens_changed(self):
        if self.on_tokens:
            self.on_tokens(self.refresh_token)

    def _token_request(self, data):
        body = urllib.parse.urlencode({**data, "client_id": self.client_id}).encode()
        req = urllib.request.Request(TOKEN_URL, body, {"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                tok = json.load(r)
        except urllib.error.HTTPError as e:
            err = SpotifyError(f"Logowanie do Spotify nie powiodło się ({_detail(e)}).")
            err.status = e.code
            raise err
        except urllib.error.URLError as e:
            raise SpotifyError(f"Brak połączenia ze Spotify ({e.reason}).")
        self.access_token = tok["access_token"]
        self.expires = time.time() + int(tok.get("expires_in", 3600)) - 60
        new_refresh = tok.get("refresh_token") or self.refresh_token  # odświeżenie nie zawsze zwraca nowy
        if new_refresh != self.refresh_token:
            self.refresh_token = new_refresh
            self._tokens_changed()

    def token(self, interactive=True):
        """Ważny token dostępu; interactive=True pozwala otworzyć przeglądarkę do zalogowania."""
        with self.lock:
            if self.access_token and time.time() < self.expires:
                return self.access_token
            if self.refresh_token:
                try:
                    self._token_request({"grant_type": "refresh_token", "refresh_token": self.refresh_token})
                    return self.access_token
                except SpotifyError as e:
                    if getattr(e, "status", None) not in (400, 401):
                        raise  # np. brak sieci – nie wylogowuj
                    self.refresh_token = ""  # dostęp odwołany albo zmieniony Client ID – zaloguj od nowa
                    self._tokens_changed()
            if not interactive:
                raise SpotifyError("Nie zalogowano do Spotify.")
            self.login()
            return self.access_token

    def login(self):
        """Otwiera stronę logowania Spotify i czeka (do LOGIN_TIMEOUT s) na powrót przeglądarki."""
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        result = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(url.query))
                if url.path != "/callback" or q.get("state") != state:
                    self.send_error(404)
                    return
                result.update(q)
                title = "Zalogowano do Spotify ✓" if "code" in q else "Nie zalogowano do Spotify"
                page = PAGE.format(title=title).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):  # pythonw nie ma stderr
                pass

        try:
            srv = _Server(("127.0.0.1", PORT), Handler)
        except OSError:
            raise SpotifyError(f"Port {PORT} jest zajęty – zamknij program, który go używa, i spróbuj ponownie.")
        with srv:
            srv.timeout = 1
            webbrowser.open(AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": self.client_id, "response_type": "code", "redirect_uri": REDIRECT,
                "code_challenge_method": "S256", "code_challenge": challenge, "state": state, "scope": SCOPES,
            }))
            end = time.monotonic() + LOGIN_TIMEOUT
            while not result and time.monotonic() < end:
                srv.handle_request()
        if "code" not in result:
            why = result.get("error", "minął czas na zalogowanie")
            if why == "access_denied":
                why = "odmówiono dostępu"
            raise SpotifyError(f"Nie zalogowano do Spotify ({why}).")
        self._token_request({"grant_type": "authorization_code", "code": result["code"],
                             "redirect_uri": REDIRECT, "code_verifier": verifier})

    # ---------- API ----------

    def _api(self, method, path, params=None, interactive=True, retry=True):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if method == "GET" else b""  # PUT/DELETE bez treści – inaczej 411 Length Required
        req = urllib.request.Request(url, data, method=method,
                                     headers={"Authorization": f"Bearer {self.token(interactive)}"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry:  # token wygasł wcześniej, niż zakładaliśmy
                self.access_token = ""
                return self._api(method, path, params, interactive, retry=False)
            if e.code == 403:
                why = _detail(e)
                if "scope" in why.lower():  # token bez potrzebnego uprawnienia – zaloguj od nowa
                    self.logout()
                    raise SpotifyError("Spotify: brak uprawnień – kliknij serce jeszcze raz, żeby zalogować się ponownie.")
                raise SpotifyError(f"Spotify odmówił dostępu ({why}) – sprawdź, czy Twoje konto jest w „User "
                                   "Management” aplikacji na developer.spotify.com.")
            if e.code == 429:
                raise SpotifyError("Spotify: za dużo zapytań – spróbuj za chwilę.")
            raise SpotifyError(f"Spotify: błąd {e.code} ({_detail(e)}).")
        except urllib.error.URLError as e:
            raise SpotifyError(f"Brak połączenia ze Spotify ({e.reason}).")
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            return None

    def find_track(self, artist, title, interactive=True):
        """Najlepiej pasujący utwór: {"uri", "name", "artists", "url"} albo None."""
        key = (artist, title)
        if key in self.cache:
            return self.cache[key]
        main = re.split(r"\s*(?:&|,|/|\+|\bfeat\.?|\bft\.?|\bx\b|\bvs\.?)\s*", artist, flags=re.I)[0].strip() or artist
        clean = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", title).strip() or title  # bez „(Radio Edit)” itp.
        found = None
        for q, strict in ((f'track:"{clean}" artist:"{main}"', False), (f"{main} {clean}", True)):
            # bez market=from_token – ten wymaga dodatkowego uprawnienia user-read-private (inaczej 403)
            res = self._api("GET", "/search", {"q": q, "type": "track", "limit": 10}, interactive) or {}
            items = [t for t in (res.get("tracks") or {}).get("items") or [] if t]
            found = self._pick(items, artist, clean, strict)
            if found:
                break
        self.cache[key] = found
        return found

    @staticmethod
    def _pick(items, artist, title, strict):
        """Pierwszy wynik, którego tytuł i wykonawca zgadzają się z Open FM.
        Bez strict (zapytanie z polami track:/artist:) – w ostateczności pierwszy wynik."""
        a, t = norm(artist), norm(title)

        def title_ok(it):
            # bez „(Remastered)”, „ - Radio Edit” itp.
            n = norm(re.sub(r"\s*(?:[\(\[].*|\s-\s.*)$", "", it["name"]).strip() or it["name"])
            return n == t or n in t or t in n

        def artist_ok(it):
            return any(norm(x["name"]) in a or a in norm(x["name"]) for x in it.get("artists", []))

        best = next((it for it in items if title_ok(it) and artist_ok(it)), None)
        if best is None and not strict and items:
            best = items[0]
        if best is None:
            return None
        return {"uri": best["uri"], "name": best["name"],
                "artists": ", ".join(x["name"] for x in best.get("artists", [])),
                "url": (best.get("external_urls") or {}).get("spotify", "")}

    def is_saved(self, uri, interactive=True):
        res = self._api("GET", "/me/library/contains", {"uris": uri}, interactive)
        return bool(res and res[0])

    def save(self, uri):
        self._api("PUT", "/me/library", {"uris": uri})

    def remove(self, uri):
        self._api("DELETE", "/me/library", {"uris": uri})
