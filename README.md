# openfm-python

Odtwarzacz internetowego radia [Open FM](https://open.fm) w terminalu: bez przeglądarki i bez reklam.
Pokazuje listę stacji razem z tym, co aktualnie na nich leci, i odtwarza wybraną stację przez
zewnętrzny odtwarzacz.

## Wymagania

- Python 3.8+ (tylko biblioteka standardowa, brak zależności do instalacji)
- jeden z odtwarzaczy dostępny w `PATH`: **mpv** (zalecany), `ffplay` (z FFmpeg) lub VLC

```bash
winget install mpv      # Windows
brew install mpv        # macOS
```

## Użycie

```bash
python openfm.py            # menu wyboru stacji (z aktualnie granym utworem)
python openfm.py praca      # od razu konkretna stacja (slug z adresu open.fm)
python openfm.py --list     # lista wszystkich stacji ze slugami
```

W menu: numer = odtwarzanie, tekst = filtrowanie listy (działa bez polskich znaków, np. `zlote`),
Enter = pełna lista, `q` = wyjście. Podczas grania `q` (w mpv) lub `Ctrl+C` wraca do menu.

## Jak to działa

- Lista stacji i bieżące utwory pochodzą z API `open.fm/api` (`/radio/stations`, `/radio/playlist`).
- Adres streamu jest podpisywany tokenem z `/user/token`, a potem przekazywany odtwarzaczowi.
- W tle co 10 s sprawdzany jest aktualny utwór, a zmiany są wypisywane w konsoli.
- Przy zerwaniu połączenia skrypt łączy się ponownie automatycznie.

## Uwagi

To nieoficjalny klient oparty na nieudokumentowanym API serwisu, więc może przestać działać,
jeśli Open FM zmieni swoje API. Stacje oznaczone `[premium]` mogą wymagać konta w serwisie.
