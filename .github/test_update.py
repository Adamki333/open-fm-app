"""
Test aktualizacji w Windows (GitHub Actions, zadanie test-aktualizacji): instaluje aplikację, uruchamia ją
i aktualizuje tym samym instalatorem, z takimi samymi argumentami jak updater.run_installer.

Użycie: python .github/test_update.py <instalator.exe>
Tylko na maszynie testowej: instaluje i odinstalowuje Open FM App bieżącego użytkownika i zamyka OpenFM.exe.
"""
import csv
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import updater

APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "OpenFM"
EXE = APP / "OpenFM.exe"


def check(ok, text):
    print("OK  " if ok else "BŁĄD", text, flush=True)
    if not ok:
        sys.exit(1)


def running():
    """Numery działających procesów OpenFM.exe."""
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq OpenFM.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, errors="replace", timeout=30, check=True).stdout
    return [int(row[1]) for row in csv.reader(out.splitlines()) if len(row) > 1 and row[0].lower() == "openfm.exe"]


def wait_for(cond, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.5)
    return cond()


def close(proc):
    """Zamyka okno jak sama aplikacja (WM_CLOSE); gdyby na maszynie bez pulpitu to nie zadziałało – kończy proces."""
    subprocess.run(["taskkill", "/PID", str(proc.pid)], timeout=30)
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        print("     okno nie zareagowało na zamknięcie – kończę proces", flush=True)
        proc.terminate()
        proc.wait(10)


def test(setup):
    check(not APP.exists() and not running(), "czysta maszyna, bez Open FM App")
    subprocess.run([str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/SP-", "/NORESTART"], check=True, timeout=180)
    check(EXE.exists(), f"zainstalowano {EXE}")
    check(not running(), "zwykła cicha instalacja nie uruchamia aplikacji")

    ini, icon = APP / "openfm.ini", APP / "_internal" / "openfm.ico"
    ini.write_text("[openfm]\nstacja = test\n", encoding="utf-8")  # aktualizacja nie może tego ruszyć
    original = icon.read_bytes()
    old = subprocess.Popen([str(EXE)], cwd=str(APP))
    time.sleep(8)
    check(old.poll() is None and running() == [old.pid], f"stara aplikacja działa (PID {old.pid})")
    icon.write_bytes(b"stary plik")  # po aktualizacji ma wrócić właściwa zawartość

    installer = subprocess.Popen(updater.installer_command(setup, old.pid, EXE), cwd=str(setup.parent),
                                 env=updater._clean_env())
    time.sleep(5)
    check(installer.poll() is None and old.poll() is None and icon.read_bytes() == b"stary plik",
          "instalator czeka na zamknięcie aplikacji")
    close(old)
    check(installer.wait(180) == 0, "instalator skończył bez błędu")

    # „old” trzyma uchwyt starego procesu, więc system nie mógł przydzielić jego numeru ponownie
    wait_for(running, 30)
    time.sleep(8)  # nowa wersja ma działać dalej, a nie tylko mignąć
    pids = running()
    check(len(pids) == 1 and pids[0] != old.pid, f"działa dokładnie jeden nowy proces: {pids}")
    check(icon.read_bytes() == original, "pliki aplikacji zostały podmienione")
    check("stacja = test" in ini.read_text(encoding="utf-8"), "openfm.ini bez zmian")


def cleanup():
    subprocess.run(["taskkill", "/F", "/T", "/IM", "OpenFM.exe"], capture_output=True, timeout=30)
    uninstaller = APP / "unins000.exe"
    if uninstaller.exists():
        subprocess.run([str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=120)


if __name__ == "__main__":
    if not os.environ.get("GITHUB_ACTIONS"):
        sys.exit("Ten test instaluje i usuwa Open FM App – uruchamiaj go tylko w GitHub Actions.")
    try:
        test(Path(sys.argv[1]).resolve())
    finally:
        try:
            cleanup()
        except (OSError, subprocess.SubprocessError) as e:
            print("Sprzątanie się nie udało:", e, flush=True)
