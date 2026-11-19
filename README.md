# openfm-python

Odtwarzacz internetowego radia [Open FM](https://open.fm) w terminalu: bez przeglądarki i bez reklam.
Pokazuje listę stacji razem z tym, co aktualnie na nich leci, i odtwarza wybraną stację przez
zewnętrzny odtwarzacz.

## Wymagania

- Python 3.8+ (wersja konsolowa `openfm.py` – tylko biblioteka standardowa; okienko wymaga `PySide6`)
- jeden z odtwarzaczy dostępny w `PATH`: **mpv** (zalecany), `ffplay` (z FFmpeg) lub VLC

```bash
winget install mpv      # Windows
brew install mpv        # macOS
```

## Użycie

```bash
python openfm.py            # domyślna stacja z openfm.ini (jeśli ustawiona), potem menu
python openfm.py --menu     # samo menu wyboru stacji (z aktualnie granym utworem)
python openfm.py praca      # od razu konkretna stacja (slug z adresu open.fm albo numer z menu)
python openfm.py --list     # lista wszystkich stacji ze slugami
```

### Domyślna stacja

Plik `openfm.ini` obok skryptu (nie jest w repozytorium – utwórz go sam):

```ini
[openfm]
stacja = 129    # numer z menu albo slug, np. pop-na-caly-dzien; puste = od razu menu
```

Numery z menu mogą się przesunąć, gdy Open FM doda lub usunie stację, więc slug jest pewniejszy.

### Okienko (GUI)

```bash
pip install -r requirements.txt
pythonw openfm_gui.py     # bez okna konsoli; python openfm_gui.py też działa
```

Ciemne okno (PySide6) z listą stacji, wyszukiwarką (Ctrl+F), aktualnym utworem, przyciskiem play/stop
i sercem „dodaj do Polubionych na Spotify”.
Dwuklik albo Enter na stacji = odtwarzanie, Esc czyści wyszukiwarkę. Domyślna stacja z `openfm.ini`
startuje od razu. Ma własną ikonę na pasku zadań (`openfm.ico`), więc nie miesza się z innymi programami Pythona.

Animacje: podczas grania od logo rozchodzą się fale, kropka „oddycha”, za logo świeci poświata, a pod tytułem
tańczy dekoracyjne widmo (kształtowane przez equalizer; to nie jest prawdziwa analiza dźwięku). Przy łączeniu
wokół logo krąży łuk. Przycisk play płynnie zmienia się w stop, zmiany tytułu utworu przesuwają się w pionie,
a za długie tytuły powoli się przewijają. Przy granej stacji na liście podskakują trzy słupki, lista wjeżdża
kaskadą po wczytaniu, equalizer wysuwa się płynnie, a suwaki dojeżdżają do wybranego presetu. Animacje ciągłe
chodzą tylko podczas grania, więc zatrzymane radio nie obciąża procesora.

#### Equalizer i wyjście dźwięku (wymaga mpv)

- **Wyjście dźwięku** – lista rozwijana obok wyszukiwarki (np. głośnik Bluetooth). Odświeża się przy każdym
  rozwinięciu; wybór jest zapamiętany. Jeśli zapisane urządzenie jest akurat niedostępne (np. głośnik wyłączony),
  radio gra na domyślnym urządzeniu systemu, żeby nie milczało.
- **Equalizer** – przycisk „Equalizer”: 10 pasm (32 Hz – 16 kHz, ±12 dB) i presety, w tym trzy pod **JBL Charge 5**
  (zbalansowany, wokal, wieczór), „Bas” i „Jasny”. Dwuklik na suwaku = 0 dB. Presety to punkty wyjścia dobrane
  „na papierze”, nie na słuch – dostrój suwakami. Przy dodatnich wzmocnieniach program sam obniża głośność,
  żeby uniknąć przesterowania.
- Zmiany idą do działającego mpv przez IPC, więc dźwięk się nie przerywa. Ustawienia są w
  `%APPDATA%\OpenFM\OpenFM.ini`. Z `ffplay`/VLC te funkcje są wyłączone.

```bash
winget install mpv        # albo: winget install mpv-player.mpv-CI.MSVC (wersja przenośna, bez admina)
```

#### Polubione na Spotify

Serce obok przycisku play dodaje aktualnie grany utwór do **Polubionych** na Spotify (ponowne kliknięcie
pełnego serca go usuwa). Program szuka utworu po wykonawcy i tytule z Open FM; jeśli nie znajdzie pewnego
dopasowania, nic nie zapisuje i mówi o tym na pasku statusu. Po zalogowaniu serce samo się wypełnia,
gdy grany utwór już jest w Polubionych.

Jednorazowa konfiguracja (Spotify nie pozwala na to bez własnej aplikacji):

1. Na [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) utwórz aplikację (*Create app*).
2. *Redirect URI*: `http://127.0.0.1:8888/callback`, zaznacz *Web API*.
3. Kliknij serce w Open FM i wklej *Client ID* aplikacji – potem otworzy się przeglądarka z logowaniem do Spotify.

Aplikacje Spotify w trybie deweloperskim działają tylko dla kont dopisanych w *User Management* aplikacji
(Twoje konto właściciela jest tam od razu), a od lutego 2026 Spotify wymaga, żeby właściciel takiej aplikacji
miał Premium. Prawy przycisk na sercu: zmiana Client ID albo wylogowanie. Client ID i token logowania
(bez hasła) są w `%APPDATA%\OpenFM\OpenFM.ini`. Logowanie potrzebuje wolnego portu 8888.

#### Wersja skompilowana (exe)

```bash
build.bat                 # PyInstaller -> dist\OpenFM\OpenFM.exe (folder dist\ nie jest w repozytorium)
```

Exe szuka `openfm.ini` obok siebie albo w folderze projektu (kilka poziomów wyżej), więc ustawienia
przeżywają przebudowę. Odtwarzacz (mpv/ffplay/VLC) nadal musi być w `PATH`.

Instalator bez uprawnień administratora (instaluje do `%LOCALAPPDATA%\Programs\OpenFM`, opcjonalny skrót
na pulpicie, `openfm.ini` nie jest nadpisywany przy aktualizacji) – gotowy plik jest w zakładce Releases:

```bash
build_installer.bat       # Inno Setup 6 (winget install JRSoftware.InnoSetup) -> dist\OpenFM-setup.exe
```

### Autostart (Windows)

Skrót w folderze `shell:startup` (Win+R → `shell:startup`) uruchamia radio po zalogowaniu:
do `dist\OpenFM\OpenFM.exe` (okienko), albo do `python openfm.py` (konsola – czeka do ok. 2 minut na sieć).

W menu: numer = odtwarzanie, tekst = filtrowanie listy (działa bez polskich znaków, np. `zlote`),
Enter = pełna lista, `q` = wyjście. Podczas grania `q` (w mpv) lub `Ctrl+C` wraca do menu.

## Jak to działa

- Lista stacji i bieżące utwory pochodzą z API `open.fm/api` (`/radio/stations`, `/radio/playlist`).
- Adres streamu jest podpisywany tokenem z `/user/token`, a potem przekazywany odtwarzaczowi.
- W tle co 3 s sprawdzany jest aktualny utwór (odpowiedź API jest kompresowana, więc to ok. 6 KB/s),
  a zmiany są wypisywane w konsoli. Chwilowe „powroty” poprzedniego utworu w odpowiedziach API są pomijane.
- Przy zerwaniu połączenia skrypt łączy się ponownie automatycznie.

## Uwagi

To nieoficjalny klient oparty na nieudokumentowanym API serwisu, więc może przestać działać,
jeśli Open FM zmieni swoje API. Stacje oznaczone `[premium]` mogą wymagać konta w serwisie.
