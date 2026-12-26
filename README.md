# Open FM App

**[Pobierz najnowszą wersję](https://github.com/Adamki333/open-fm-app/releases/latest)** – instalator Windows
oraz DMG dla macOS (Apple Silicon i Intel). Potrzebny jest odtwarzacz [mpv](https://mpv.io).

> Nieoficjalny klient, niezwiązany z serwisem Open FM ani jego właścicielem.

Odtwarzacz internetowego radia [Open FM](https://open.fm) w okienku albo w terminalu: bez przeglądarki i bez reklam.
Pokazuje listę stacji razem z tym, co aktualnie na nich leci, i odtwarza wybraną stację przez
zewnętrzny odtwarzacz.

## Wymagania

- Python 3.8+ dla wersji konsolowej `openfm.py` (tylko biblioteka standardowa); okienko wymaga Pythona 3.10+
  i pakietów z `requirements.txt`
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
Kliknięcie albo Enter na stacji = odtwarzanie, Esc czyści wyszukiwarkę. Ma własną ikonę na pasku zadań (`openfm.ico`), więc nie miesza się z innymi programami Pythona.
Stacje premium (wymagają konta w Open FM) są w okienku ukryte.

**Ustawienia** – przycisk „Ustawienia” (Ctrl+,) otwiera osobne okno, w którym zmiany działają od razu:

- **domyślna stacja** – konkretna albo „Ostatnio grana stacja”; bez wyboru okienko bierze stację z `openfm.ini`,
- **włączaj radio od razu po uruchomieniu** – wyłączone: domyślna stacja czeka w nagłówku na przycisk play,
- **Spotify** – połączenie (logowanie w przeglądarce), zmiana Client ID i wylogowanie,
- **wyjście dźwięku** i **equalizer** (niżej),
- **aktualizacje** – numer zainstalowanej wersji i przycisk „Sprawdź aktualizacje”.

**Aktualizacje** – kilka sekund po starcie, a potem co 6 h okienko sprawdza w tle, czy na GitHubie jest nowsze wydanie.
Jeśli jest, obok „Ustawienia” pojawia się przycisk „Aktualizuj”. Nic nie instaluje się bez kliknięcia:

- **Windows** (wersja z instalatora) – pobiera instalator, zamyka aplikację, instaluje i uruchamia nową wersję,
- **macOS** – pobiera i otwiera właściwy obraz DMG; aplikację trzeba samemu przeciągnąć do Applications,
- **ze źródeł** albo z samodzielnie zbudowanego exe – otwiera stronę wydania.

Pobrany plik jest używany tylko wtedy, gdy zgadza się jego rozmiar i suma SHA-256 podane przez GitHuba.
Gdy coś się nie uda, okienko podaje link do strony wydania. Ustawienia, ulubione i `openfm.ini` zostają. Wersja 1.7.0 i starsze nie mają aktualizacji – tam nową wersję trzeba
raz zainstalować ręcznie.

**Ulubione stacje** – zakładka po prawej stronie wiersza (kontur pojawia się po najechaniu) albo Ctrl+D
na zaznaczonej stacji. Zapisana stacja ma wypełnioną, czerwoną zakładkę. Ulubione są zawsze
na górze listy, a przycisk „Ulubione” pokazuje tylko je. Zapisują się w `%APPDATA%\OpenFM\OpenFM.ini`
(macOS: `~/.config/OpenFM/` – tam też historia i Polubione).

**Dla Ciebie (Polubione na Spotify)** – po połączeniu ze Spotify (Ustawienia) okienko porównuje to, co grają
wszystkie stacje, z Twoimi Polubionymi:

- zielona plakietka **♥ TERAZ** – stacja gra właśnie utwór z Twoich Polubionych (tytuł też jest zielony),
- **♥ ZA CHWILĘ** – polubiony utwór jest w kolejce najbliższych 3 utworów,
- **CZĘSTO TWOJE** – na co dzień stacja często gra Twoje Polubione albo Twoich wykonawców
  (razem co najmniej 25% utworów z historii).

Najechanie na stację pokazuje, co dokładnie pasuje. Przycisk „Dla Ciebie” zostawia stacje, które na co dzień
grają Twoją muzykę, oraz te, które właśnie grają (albo zaraz zagrają) Twój polubiony utwór. O kolejności decyduje
to, co stacja gra generalnie: 3 × udział Polubionych + 2 × udział Twoich wykonawców w jej historii. To, co leci
akurat teraz, tylko rozstrzyga między stacjami o podobnej historii (5% punktów: polubiony utwór teraz 3, każdy
w kolejce 1, Twój wykonawca teraz 1,5, w kolejce 0,4). Dopóki nie ma jeszcze historii, lista opiera się na tym,
co leci teraz. Historię okienko zapisuje samo, póki jest otwarte (`%APPDATA%\OpenFM\historia.sqlite`, ta sama baza
co `collector.py`); stacja wchodzi do niej po 30 zapisanych utworach, czyli po ok. 2 h działania.
Historia obejmuje ostatnie 30 dni – starsze wpisy usuwają się same, więc baza nie rośnie bez końca
(ok. 180 MB), a ranking pokazuje, co stacje grają teraz. Gdy jakaś stacja zaczyna grać Twój polubiony utwór, nagłówek na chwilę o tym
informuje. Lista Polubionych jest zapamiętywana w `%APPDATA%\OpenFM\liked.json` i odświeżana co 12 h;
polubienie albo usunięcie utworu sercem działa od razu. Serce jest pełne także wtedy, gdy w Polubionych
masz inną wersję utworu (np. albumową zamiast singla) – kliknięcie usuwa właśnie tę wersję.

Animacje: podczas grania od logo rozchodzą się fale, kropka „oddycha”, za logo świeci poświata, a pod tytułem
tańczy dekoracyjne widmo (kształtowane przez equalizer; to nie jest prawdziwa analiza dźwięku). Przy łączeniu
wokół logo krąży łuk. Przycisk play płynnie zmienia się w stop, zmiany tytułu utworu przesuwają się w pionie,
a za długie tytuły powoli się przewijają. Przy granej stacji na liście podskakują trzy słupki, lista wjeżdża
kaskadą po wczytaniu, suwaki equalizera dojeżdżają do wybranego presetu, a przełączniki w ustawieniach przesuwają się płynnie.
Wiersze listy płynnie się podświetlają i lekko wciskają, kliknięcie puszcza od kursora czerwoną falę,
przy zapisaniu zakładka wypełnia się od dołu i podskakuje z rozchodzącym się pierścieniem, a wiersz przeniesiony na górę krótko rozbłyska. Każda zmiana listy jest animowana: przy sortowaniu, filtrach i wyszukiwaniu wiersze przejeżdżają na nowe miejsca, nowe wjeżdżają, znikające odpływają w lewo i gasną, nowy utwór na stacji wsuwa się od dołu, a plakietki „♥ TERAZ” wskakują.
W tle górnego panelu stale pada delikatny śnieg, także gdy radio nie gra, i przez kilka minut zbiera się w niewysoką zaspę
przy dolnej krawędzi; zatrzymuje się, gdy okna nie widać. Płatki odsuwają się od kursora, a przejechanie nim po
zaspie rozgarnia śnieg i wzbija kilka płatków; dołek z czasem się wyrównuje i zasypuje.
Można też ulepić śnieżkę: przeciągnij z wciśniętym przyciskiem myszy po zaspie, a kulka będzie rosła. Potem
chwyć ją i rzuć – o ścianę, logo albo przycisk się rozbije, a delikatnie odłożona zostanie cała (do 3 naraz).
Pozostałe animacje ciągłe chodzą tylko podczas grania, więc zatrzymane radio prawie nie obciąża procesora.

#### Equalizer i wyjście dźwięku (wymaga mpv)

- **Wyjście dźwięku** – lista rozwijana w Ustawieniach (np. głośnik Bluetooth). Odświeża się przy każdym
  rozwinięciu; wybór jest zapamiętany. Jeśli zapisane urządzenie jest akurat niedostępne (np. głośnik wyłączony),
  radio gra na domyślnym urządzeniu systemu, żeby nie milczało.
- **Equalizer** – w Ustawieniach: 10 pasm (32 Hz – 16 kHz, ±12 dB) i presety, w tym trzy pod **JBL Charge 5**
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
3. W Open FM otwórz Ustawienia → „Połącz ze Spotify” (albo kliknij serce) i wklej *Client ID* aplikacji – potem
   otworzy się przeglądarka z logowaniem do Spotify.

Aplikacje Spotify w trybie deweloperskim działają tylko dla kont dopisanych w *User Management* aplikacji
(Twoje konto właściciela jest tam od razu), a od lutego 2026 Spotify wymaga, żeby właściciel takiej aplikacji
miał Premium. Zmiana Client ID i wylogowanie są w Ustawieniach (prawy przycisk na sercu też je otwiera). Client ID i token logowania
(bez hasła) są w `%APPDATA%\OpenFM\OpenFM.ini`. Logowanie potrzebuje wolnego portu 8888.

### Historia stacji i polecanie pod Twoje Polubione (`collector.py`)

Open FM nie publikuje listy utworów stacji – API podaje tylko bieżący utwór i **3 następne w kolejce**
(dla wszystkich stacji jednym zapytaniem). `collector.py` zapisuje je do bazy SQLite i porównuje
z Polubionymi na Spotify (to samo logowanie co serce w okienku – najpierw zaloguj się tam).

```bash
python collector.py --now          # stacje, które grają teraz Twój polubiony utwór + 5 polecanych stacji
python collector.py --live         # to samo, odświeżane co 15 s (Ctrl+C kończy)
python collector.py                # zbiera historię wszystkich stacji co 60 s (Ctrl+C kończy)
python collector.py --once         # jeden odczyt – do Harmonogramu zadań
python collector.py --status       # ile już zebrano
python collector.py --ranking      # ranking stacji wg % utworów z Polubionych i od Twoich wykonawców
python collector.py --songs trap-pl   # najczęściej grane utwory stacji
```

Polecane stacje dostają punkty przede wszystkim za historię (co grają na co dzień), a polubiony utwór
albo wykonawca grany teraz i w kolejce tylko rozstrzyga remisy. Ranking z historii jest wiarygodny po kilku dniach zbierania
(stacje z mniej niż 30 utworami są pomijane, `--min` to zmienia). Baza: `%APPDATA%\OpenFM\historia.sqlite`,
Polubione są zapamiętywane w `liked.json` obok i pobierane od nowa co 12 h (albo z `--refresh`).

Zbieranie w tle bez okna konsoli – zadanie w Harmonogramie co minutę:

```bash
schtasks /Create /TN "OpenFM historia" /SC MINUTE /MO 1 /TR "pythonw C:\ścieżka\do\collector.py --once"
```

#### macOS

Z gotowego DMG: przeciągnij **Open FM App** do Applications i zainstaluj odtwarzacz (`brew install mpv`).
Aplikacja nie jest podpisana certyfikatem Apple, więc przy pierwszym uruchomieniu system ją zablokuje:
Ustawienia systemowe → Prywatność i ochrona → „Otwórz mimo to”. Skróty z `Ctrl` to na macOS `⌘`.

Budowanie ze źródeł:

```bash
pip install -r requirements.txt
./build_mac.sh            # -> dist/Open FM App.app i dist/Open-FM-App-macOS-<procesor>.dmg
```

#### Wydanie nowej wersji

Zmień `APP_VERSION` w `openfm.py`, `AppVersion` w `installer.iss` (ta sama wersja) i treść `RELEASE_NOTES.md`,
potem wypchnij tag `vX.Y.Z` – GitHub Actions sprawdzi zgodność wersji, zbuduje Windows i macOS, przećwiczy
aktualizację w Windows (`.github/test_update.py`) i opublikuje pliki w Releases. Zainstalowane aplikacje same zauważą nowe wydanie, więc nie zmieniaj nazw plików.

#### Wersja skompilowana (exe)

```bash
build.bat                 # PyInstaller -> dist\OpenFM\OpenFM.exe (folder dist\ nie jest w repozytorium)
```

Exe szuka `openfm.ini` obok siebie albo w folderze projektu (kilka poziomów wyżej), więc ustawienia
przeżywają przebudowę. Odtwarzacz (mpv/ffplay/VLC) nadal musi być w `PATH`.

Instalator bez uprawnień administratora (instaluje do `%LOCALAPPDATA%\Programs\OpenFM`, opcjonalny skrót
na pulpicie, `openfm.ini` nie jest nadpisywany przy aktualizacji) – gotowy plik jest w zakładce Releases:

```bash
build_installer.bat       # Inno Setup 6 (winget install JRSoftware.InnoSetup) -> dist\Open-FM-App-Windows-setup.exe
```

### Autostart (Windows)

Skrót w folderze `shell:startup` (Win+R → `shell:startup`) uruchamia radio po zalogowaniu:
do `dist\OpenFM\OpenFM.exe` (okienko), albo do `python openfm.py` (konsola – czeka do ok. 2 minut na sieć).

W menu: numer = odtwarzanie, tekst = filtrowanie listy (działa bez polskich znaków, np. `zlote`),
Enter = pełna lista, `q` = wyjście. Podczas grania `q` (w mpv) lub `Ctrl+C` wraca do menu.

## Jak to działa

- Lista stacji i bieżące utwory pochodzą z API `open.fm/api` (`/radio/stations`, `/radio/playlist`).
  Pole `playlist` to kolejka 3 następnych utworów (nie historia) – stąd „Za chwilę:” pod tytułem.
- Stacje partnerskie (VOX FM, Radio ESKA) podają w API wykonawcę z nazwą nadawcy („ESKA Warszawa: Ava Max”),
  znaki jako tekst `&` i własne dżingle w miejscu utworu. Program usuwa przedrostek, poprawia znaki,
  a dżingli nie zapisuje do historii – dzięki temu działają tam serce, „♥ TERAZ” i punkty z historii.
- Do historii nie trafiają też dżingle, zapowiedzi i reklamy innych stacji: wpisy bez wykonawcy lub tytułu
  oraz takie, w których wykonawcą jest sama stacja („Radio 357 – Najlepszy radiowy adres…”, „Radio RMF24 – …”),
  żeby nie zaniżały udziału Twoich utworów.
- Adres streamu jest podpisywany tokenem z `/user/token`, a potem przekazywany odtwarzaczowi.
- W tle co 3 s sprawdzany jest aktualny utwór (odpowiedź API jest kompresowana, więc to ok. 6 KB/s),
  a zmiany są wypisywane w konsoli. Chwilowe „powroty” poprzedniego utworu w odpowiedziach API są pomijane.
- Przy zerwaniu połączenia skrypt łączy się ponownie automatycznie.

## Uwagi

To nieoficjalny klient oparty na nieudokumentowanym API serwisu, więc może przestać działać,
jeśli Open FM zmieni swoje API. Stacje oznaczone `[premium]` mogą wymagać konta w serwisie.
