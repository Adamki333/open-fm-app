"""
Aktualizacje Open FM App: sprawdzenie najnowszego wydania na GitHubie, pobranie i uruchomienie instalatora.

Bez Qt, na bibliotece standardowej (certifi to tylko dodatkowe certyfikaty) – okienko woła te funkcje z wątków w tle. Zasady:
- tylko HTTPS i tylko serwery GitHuba (sprawdzane też przy każdym przekierowaniu),
- pobrany plik jest używany dopiero, gdy zgadza się jego rozmiar i sha256 podane przez GitHuba,
- nic nie instaluje się samo: check() tylko informuje, resztę zaczyna kliknięcie w okienku.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import certifi
except ImportError:  # uruchomienie ze źródeł bez pakietów z requirements.txt – wystarczą certyfikaty systemu
    certifi = None

import openfm  # przy okazji ustawia certyfikaty HTTPS w spakowanej aplikacji na macOS (_setup_macos)

REPO = "Adamki333/open-fm-app"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
SETUP_EXE = "Open-FM-App-Windows-setup.exe"
DMG_ARM, DMG_INTEL = "Open-FM-App-macOS-AppleSilicon.dmg", "Open-FM-App-macOS-Intel.dmg"
TIMEOUT = 20  # s bez żadnych danych
MAX_JSON, MAX_FILE = 4 * 1024 ** 2, 1024 ** 3  # B – zabezpieczenie przed zapchaniem pamięci i dysku
TMP_PREFIX = "openfm-update-"
TMP_MAX_AGE = 24 * 3600  # s – starsze katalogi pobierania są usuwane przy starcie aplikacji


class UpdateError(Exception):
    """Błąd z komunikatem gotowym do pokazania użytkownikowi."""


class Cancelled(Exception):
    """Pobieranie przerwane (zamknięto aplikację)."""


# ---------- wersje i platforma ----------

def parse_version(text):
    """„v1.10.0” -> (1, 10); None, gdy to nie jest zwykły numer wersji (np. 1.9.0-beta)."""
    m = re.fullmatch(r"v?([0-9]{1,6}(?:\.[0-9]{1,6}){0,3})", text) if isinstance(text, str) else None
    if not m:
        return None
    nums = [int(x) for x in m.group(1).split(".")]
    while len(nums) > 1 and nums[-1] == 0:  # 1.8 i 1.8.0 to ta sama wersja
        nums.pop()
    return tuple(nums)


def is_newer(tag, current):
    new, cur = parse_version(tag), parse_version(current)
    return new is not None and cur is not None and new > cur


def _apple_silicon():
    """Pyta system, nie Pythona: wersja Intel uruchomiona przez Rosettę widzi się jako x86_64."""
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, timeout=5)
        return out.stdout.strip() == b"1"
    except (OSError, subprocess.SubprocessError):
        return False


def target():
    """(sposób aktualizacji, nazwa pliku): "setup" – instalator Windows, "dmg" – obraz macOS,
    "page" – tylko strona wydania (uruchomienie ze źródeł, kopia bez instalatora, inny system)."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return "dmg", DMG_ARM if _apple_silicon() else DMG_INTEL
        # exe zbudowane ręcznie (dist\OpenFM) nie ma obok deinstalatora – instalator zaktualizowałby inną kopię
        if sys.platform == "win32" and any(Path(sys.executable).resolve().parent.glob("unins*.exe")):
            return "setup", SETUP_EXE
    return "page", None


# ---------- połączenie z GitHubem ----------

def _allowed(url):
    try:
        u = urllib.parse.urlsplit(url)
        host, port = u.hostname or "", u.port
    except ValueError:
        return False
    return (u.scheme == "https" and port in (None, 443) and u.username is None and u.password is None
            and (host in ("github.com", "api.github.com") or host.endswith(".githubusercontent.com")))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise UpdateError("Przerwano: GitHub przekierował pod nieznany adres.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ssl_context():
    """Certyfikaty systemu i dodatkowo certifi: świeży Windows pobiera część głównych certyfikatów dopiero
    na żądanie przeglądarki, więc Python może ich jeszcze nie widzieć."""
    ctx = ssl.create_default_context()
    if certifi is not None:
        try:
            ctx.load_verify_locations(certifi.where())
        except OSError:  # także ssl.SSLError; zostają certyfikaty systemu
            pass
    return ctx


def _open(url, accept):
    if not _allowed(url):
        raise UpdateError("Przerwano: plik aktualizacji ma nieznany adres.")
    req = urllib.request.Request(url, headers={"User-Agent": f"Open-FM-App/{openfm.APP_VERSION}", "Accept": accept})
    try:
        return urllib.request.build_opener(_SafeRedirect, urllib.request.HTTPSHandler(context=_ssl_context())).open(
            req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in (403, 429):
            raise UpdateError("GitHub chwilowo ogranicza liczbę zapytań – spróbuj za godzinę.") from e
        if e.code == 404:
            raise UpdateError("Nie znaleziono wydania albo pliku na GitHubie.") from e
        raise UpdateError(f"GitHub odpowiedział błędem {e.code} – spróbuj później.") from e
    except (OSError, http.client.HTTPException) as e:  # URLError to też OSError
        if isinstance(e, ssl.SSLCertVerificationError) or isinstance(getattr(e, "reason", None),
                                                                     ssl.SSLCertVerificationError):
            raise UpdateError("Błąd certyfikatu GitHuba – sprawdź datę w komputerze i antywirusa.") from e
        raise UpdateError("Brak połączenia z GitHubem.") from e


def check(current=None):
    """Nowsze wydanie: {"version", "page", "mode", "asset"} albo None, gdy zainstalowana wersja jest aktualna.
    asset = {"name", "url", "size", "sha256"}; mode "page" – można tylko otworzyć stronę wydania."""
    try:
        with _open(LATEST, "application/vnd.github+json") as r:
            raw = r.read(MAX_JSON + 1)
    except (OSError, http.client.HTTPException) as e:
        raise UpdateError("Brak połączenia z GitHubem.") from e
    try:
        data = json.loads(raw) if len(raw) <= MAX_JSON else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("tag_name"), str):
        raise UpdateError("Nieprawidłowa odpowiedź GitHuba – spróbuj później.")
    tag = data["tag_name"]
    if data.get("draft") or data.get("prerelease") or not is_newer(tag, current or openfm.APP_VERSION):
        return None
    mode, name = target()
    asset = _find_asset(data.get("assets"), name) if name else None
    return {"version": tag.lstrip("v"), "page": f"{RELEASES}/tag/{tag}",
            "mode": mode if asset else "page", "asset": asset}


def _find_asset(assets, name):
    """Plik dla tej platformy; None, gdy go nie ma albo brakuje danych do sprawdzenia pobranego pliku."""
    for a in assets if isinstance(assets, list) else []:
        if not isinstance(a, dict) or a.get("name") != name or a.get("state", "uploaded") != "uploaded":
            continue
        url, size, digest = a.get("browser_download_url"), a.get("size"), a.get("digest")
        m = re.fullmatch(r"sha256:([0-9a-f]{64})", digest.lower()) if isinstance(digest, str) else None
        if m and isinstance(url, str) and _allowed(url) and type(size) is int and 0 < size <= MAX_FILE:
            return {"name": name, "url": url, "size": size, "sha256": m.group(1)}
    return None


# ---------- pobieranie ----------

def verify(path, asset):
    """Czy plik na dysku ma rozmiar i sha256 podane przez GitHuba."""
    try:
        if os.path.getsize(path) != asset["size"]:
            return False
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest() == asset["sha256"]
    except OSError:
        return False


def download(asset, progress=lambda pct: None, cancelled=lambda: False):
    """Pobiera plik do nowego, unikalnego katalogu tymczasowego i zwraca jego ścieżkę – tylko po weryfikacji.
    Po każdym błędzie albo przerwaniu katalog jest usuwany."""
    try:
        folder = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
    except OSError as e:
        raise UpdateError("Nie udało się utworzyć pliku aktualizacji na dysku.") from e
    try:
        part = folder / (asset["name"] + ".part")
        _fetch(asset, part, progress, cancelled)
        if not verify(part, asset):
            raise UpdateError("Pobrany plik jest niepełny lub uszkodzony – spróbuj ponownie.")
        if cancelled():
            raise Cancelled
        path = folder / asset["name"]
        try:
            os.replace(part, path)
        except OSError as e:
            raise UpdateError("Nie udało się zapisać aktualizacji na dysku.") from e
        return path
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _fetch(asset, part, progress, cancelled):
    done, last = 0, -1
    with _open(asset["url"], "application/octet-stream") as r:
        try:
            out = open(part, "xb")
        except OSError as e:
            raise UpdateError("Nie udało się zapisać aktualizacji na dysku.") from e
        with out:
            while True:
                if cancelled():
                    raise Cancelled
                try:
                    block = r.read(1 << 16)
                except (OSError, http.client.HTTPException) as e:
                    raise UpdateError("Połączenie zerwane podczas pobierania – spróbuj ponownie.") from e
                if not block:
                    return
                done += len(block)
                if done > asset["size"]:  # za dużo danych – i tak nie przejdzie weryfikacji
                    raise UpdateError("Pobrany plik jest niepełny lub uszkodzony – spróbuj ponownie.")
                try:
                    out.write(block)
                except OSError as e:
                    raise UpdateError("Nie udało się zapisać aktualizacji – sprawdź wolne miejsce na dysku.") from e
                pct = done * 100 // asset["size"]
                if pct != last:
                    last = pct
                    progress(pct)


def cleanup():
    """Usuwa stare katalogi pobierania (instalator i DMG są potrzebne jeszcze po zamknięciu aplikacji)."""
    for d in Path(tempfile.gettempdir()).glob(TMP_PREFIX + "*"):
        try:
            if time.time() - d.stat().st_mtime > TMP_MAX_AGE:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


# ---------- uruchomienie pobranego pliku ----------

def installer_command(path, pid, exe):
    """/SILENT – sam pasek postępu (i ewentualne błędy). OPENFMPID: installer.iss czeka, aż ten proces się
    skończy, a po instalacji uruchamia nową wersję. OPENFMEXE: ten plik uruchamia, gdy instalacja się nie uda."""
    return [str(path), "/SILENT", "/SP-", "/NOCANCEL", "/NORESTART", "/CLOSEAPPLICATIONS", f"/OPENFMPID={pid}",
            f"/OPENFMEXE={exe}"]


def _clean_env():
    """Bez zmiennych PyInstallera – inaczej nowa wersja, uruchomiona przez instalator, wzięłaby się za podproces starej."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def run_installer(path):
    """Uruchamia instalator Windows (OSError, gdy się nie da). Zaraz potem aplikacja musi się zamknąć."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # instalator nie może trzymać bibliotek z folderu aplikacji
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # cwd poza folderem aplikacji, żeby instalator mógł go swobodnie podmienić
    subprocess.Popen(installer_command(path, os.getpid(), sys.executable), cwd=str(Path(path).parent),
                     env=_clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, creationflags=flags)


def open_dmg(path):
    try:
        subprocess.run(["/usr/bin/open", str(path)], check=True, timeout=60, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise UpdateError("Nie udało się otworzyć pobranego obrazu DMG – spróbuj ponownie.") from e
