# mealie-insta-parser

> **English summary**
>
> Mealie imports Instagram reels only through its OpenGraph fallback: the whole caption ends up in
> the recipe **description**, and ingredients and instructions are just placeholders ("Could not
> detect ingredients / instructions"). mealie-insta-parser reads those recipes through the Mealie
> API, parses the caption heuristically and writes structured ingredients (quantity, unit, food,
> note, sections), steps, servings, times and tips back into the recipe. The original caption is
> kept as a note.
>
> - **No AI, no dependencies:** plain Python 3.11+ standard library, rule-based parsing.
> - **Matches your Mealie data:** ingredients are matched against your existing units and foods
>   (names, plurals, aliases); missing ones are created, or left in the note with `--no-create`.
> - **Runs as a CLI or as a service:** one-off runs with `--dry-run`, a polling `watch` mode, or a
>   Docker service that Mealie triggers through its notifier, a recipe action or an import hook
>   (the hook needs the [Mealie fork](https://github.com/Fischjoghurt/mealie/tree/personal-import-hook)).
> - **Optional translation** of English recipes to German via self-hosted LibreTranslate and
>   MyMemory.
>
> **Made for a German Mealie instance:** captions in German and English are both parsed, but unit
> and food names, translations, CLI output and this documentation are German. Using it with
> another language would need changes to the built-in vocabulary.
>
> Licensed under the [MIT License](LICENSE).

Mealie importiert Instagram-Reels nur per OpenGraph-Fallback: Der Caption-Text landet in der
**Beschreibung**, Zutaten und Schritte sind nur Platzhalter („Could not detect ingredients /
instructions“). Dieses Tool liest solche Rezepte über die Mealie-API, zerlegt die Caption
heuristisch (ohne KI, ohne Abhängigkeiten) und schreibt Zutaten, Schritte, Portionen, Zeiten und
Tipps zurück ins Rezept.

## Was erkannt wird

- Überschriften wie `Zutaten:`, `Du brauchst:`, `Ingredients:`, `Zubereitung:`, `So geht's:`,
  `Instructions:`, `Tipp:` usw., auch mit Emojis davor oder inline (`Zutaten: 200 g Mehl, 2 Eier`)
- Zutaten ohne Überschrift (Zeilen mit Mengen/Einheiten), Komma-Listen, `•`-getrennte Listen
- Zwischenüberschriften (`Für den Teig:`, `For the dressing:`) → Abschnitte in Mealie
- Schritte mit `1.`, `1)`, `1️⃣`, `Schritt 1:` oder als Fließtext (wird in Sätze geteilt)
- Portionen (`für 4 Personen`, `serves 2`) und Zeiten (`Backzeit: 25 Min`)
- Entfernt Hashtags, Emojis, Platzhalter-Zeilen (`.`, `⠀`) und Werbe-Zeilen („Folgt mir…“, „Link in Bio“)

Die Original-Caption wird als Notiz „Original-Caption“ im Rezept behalten. Tipps und andere
Notizen aus der Caption bekommen den Titelzusatz „(aus Caption)“, z. B. „Tipp (aus Caption)“.
Beim Neu-Parsen (`--force`, Rezeptaktion) werden diese Notizen ersetzt, Änderungen daran gehen also
verloren. Eigene Notizen ohne den Zusatz bleiben erhalten; wer eine Caption-Notiz bearbeiten und
behalten will, entfernt den Zusatz aus dem Titel. Ein Titel wie
`Chef Max on Instagram: "…"` wird durch die erste sinnvolle Caption-Zeile ersetzt (`--keep-name`
verhindert das).

## Zutaten: Menge, Einheit, Lebensmittel

Jede Zutatenzeile wird in Menge, Einheit, Lebensmittel und Notiz zerlegt und gegen die Einheiten und
Lebensmittel deiner Mealie-Instanz abgeglichen:

| Caption | Menge | Einheit | Lebensmittel | Notiz |
|---|---|---|---|---|
| `2 Dosen Kichererbsen (insg. 480 g Abtropfgewicht)` | 2 | Dose | Kichererbse | insg. 480 g Abtropfgewicht |
| `1 kleine rote Zwiebel, fein gewürfelt` | 1 | | Rote Zwiebel | kleine, fein gewürfelt |
| `4 tbsp fresh parsley` | 4 | Esslöffel | Petersilie | fresh |
| `Salz und Pfeffer` | | | Salz / Pfeffer (zwei Zutaten) | |

- Lebensmittel werden über Name, Plural und Aliase gefunden, auch im Singular und ohne Adjektive davor.
- Englische Einheiten (tbsp, cup, can …) werden auf deutsche abgebildet, bei englischen Rezepten auch
  gängige englische Lebensmittel (eingebautes Wörterbuch, z. B. „olive oil“ → „Olivenöl“). Bei deutschen
  Rezepten, bei unklarer Sprache und mit `--no-translate` wird das Wörterbuch nicht benutzt: „2 Paprika“
  bleibt dann Paprika und wird nicht zu Paprikapulver. Soll z. B. „Pasta“ auf „Nudeln“ zeigen, in Mealie
  einen Alias anlegen.
- Fehlende Lebensmittel/Einheiten werden in Mealie **angelegt**. Mit `--no-create` passiert das nicht,
  unbekannte Lebensmittel bleiben dann als Notiz stehen. `--no-structure` speichert nur Freitext.

## Optional: Übersetzung mit LibreTranslate

Englische Lebensmittel, die weder in Mealie noch im eingebauten Wörterbuch stehen, können über ein
selbst gehostetes [LibreTranslate](https://github.com/LibreTranslate/LibreTranslate) übersetzt werden.
Übersetzt wird die ganze Zutatenzeile (mehr Kontext als ein einzelnes Wort). Die Übersetzung wird
**nur übernommen, wenn sie ein vorhandenes Lebensmittel trifft**, sonst wird das Lebensmittel unter
dem Originalnamen angelegt. Ergebnisse werden in `~/.cache/mealie-insta-parser/translations.json`
gespeichert. Ist der Server nicht erreichbar, läuft alles ohne Übersetzung weiter.

Container neben Mealie, z. B. in derselben `docker-compose.yml`:

```yaml
  libretranslate:
    image: libretranslate/libretranslate:latest
    restart: unless-stopped
    environment:
      - LT_LOAD_ONLY=en,de   # nur Englisch/Deutsch laden, spart Speicher und Startzeit
    ports:
      - "5000:5000"
    volumes:
      - libretranslate_models:/home/libretranslate/.local

volumes:
  libretranslate_models:
```

Dann in der `.env`:

```bash
TRANSLATE_URL=http://<host>:5000
# TRANSLATE_API_KEY=...   # nur falls die Instanz API-Keys verlangt
# TRANSLATE_TARGET=de     # Zielsprache, Standard: de
```

`--no-translate` schaltet beide Übersetzungen (LibreTranslate und MyMemory) für einen Lauf ab.

## Optional: Schritte übersetzen mit MyMemory

Englische Rezepte (lokal erkannt an typischen Füllwörtern, kostet kein Kontingent) werden auf
Deutsch übersetzt: **Schritte, Name, Beschreibung, Abschnittstitel und Tipps**. Dafür wird
[MyMemory](https://mymemory.translated.net/doc/usagelimits.php) genutzt, das deutlich natürlichere
Sätze liefert als LibreTranslate. Zutaten laufen weiter über den Lebensmittel-Abgleich oben.

```bash
TRANSLATE_STEPS=1
# MYMEMORY_EMAIL=du@example.org   # optional: Tageslimit 50.000 statt 5.000 Zeichen
```

- Ohne E-Mail: ca. 5.000 Zeichen/Tag, das sind etwa 5 englische Rezepte. Mit E-Mail ca. 50.000.
  Ein Konto/API-Key erhöht das Limit laut Doku nicht.
- Lange Texte werden an Satzgrenzen in Stücke unter 500 Byte geteilt (API-Limit).
- Übersetzungen werden in `~/.cache/mealie-insta-parser/mymemory.json` gespeichert, ein erneuter
  Lauf (`--force`) kostet also kein Kontingent.
- Ist das Tageslimit erreicht oder MyMemory nicht erreichbar, übersetzt LibreTranslate (falls
  `TRANSLATE_URL` gesetzt ist), sonst bleibt der englische Text stehen.
- Der Originaltext bleibt in der Notiz „Original-Caption“ erhalten.
- Die Texte gehen an einen externen Dienst (MyMemory/Translated).

## Einrichtung

API-Token in Mealie erzeugen: *Profil → API-Tokens*.

```bash
export MEALIE_URL=http://mealie.local:9000
export MEALIE_TOKEN=eyJ...
```

Optional installieren (sonst `python3 -m mealie_insta_parser` statt `mealie-insta-parser`):

```bash
pip install --user .
```

## Benutzung

```bash
# Vorschau: was würde mit allen unverarbeiteten Instagram-Rezepten passieren?
python3 -m mealie_insta_parser run --dry-run

# Wirklich schreiben
python3 -m mealie_insta_parser run

# Ein bestimmtes Rezept (auch erneut) parsen
python3 -m mealie_insta_parser run --slug ofengemuse-mit-feta --force

# Dauerhaft laufen lassen, prüft alle 5 Minuten auf neue Imports
python3 -m mealie_insta_parser watch --interval 300

# Parser offline mit einer Caption testen
python3 -m mealie_insta_parser parse-text caption.txt

# HTTP-Dienst für Mealie-Benachrichtiger und Rezeptaktion (siehe „Docker“)
python3 -m mealie_insta_parser serve --port 8080
```

Verarbeitet werden nur Rezepte, deren Original-URL `instagram.com` enthält und die noch keine
echten Zutaten/Schritte haben. Findet der Parser keine Zutaten, bleibt das Rezept unverändert.

## Docker

Im Betrieb läuft der Parser als Dienst `serve` neben Mealie im selben Compose. Statt regelmäßig
abzufragen, wird er von Mealie angestoßen:

- `POST /import`: Import-Hook einer Mealie-Version mit `RECIPE_IMPORT_HOOK_URL`. Den Hook gibt es
  nur im Fork [`Fischjoghurt/mealie`, Branch `personal-import-hook`](https://github.com/Fischjoghurt/mealie/tree/personal-import-hook),
  nicht im offiziellen Mealie; dort `/webhook` verwenden (siehe Einrichtung, Schritt 7). Mealie ruft ihn nach jedem URL-/HTML-Import auf, auch beim
  Massenimport, und **wartet**, bis das Rezept geparst ist. Erst dann landet man im Rezept. Klappt
  es nicht (keine Zutaten erkannt, Mealie-API-Fehler, Dienst nicht erreichbar), zeigt Mealie die
  Meldung als Warnung an (beim Massenimport im Bericht); das Rezept bleibt erhalten.
- `POST /webhook`: Mealie-Benachrichtiger, Event „Rezept erstellt“. Ein Einzelimport parst genau
  dieses Rezept; ein Massenimport (Event ohne Rezept-Slug) startet nach `--bulk-delay` Sekunden
  (Standard: 10) einen Durchlauf über alle unverarbeiteten Instagram-Rezepte.
- `POST /reparse`: Mealie-Rezeptaktion, parst das Rezept immer neu (wie `--force`), ausgehend von
  der gespeicherten Notiz „Original-Caption“.
- `GET /status`: Healthcheck des Containers.

Aufträge laufen nacheinander in einer Warteschlange. Bei `/webhook` und `/reparse` bekommt Mealie
sofort `202` zurück, das Ergebnis steht nur im Log. `/import` antwortet erst mit dem Ergebnis
(höchstens `--import-timeout` Sekunden, Standard 110; danach wird im Hintergrund weiter geparst und
Mealie bekommt eine Warnung). Der Port ist `--port`, sonst die Umgebungsvariable `PORT`, sonst 8080.
Beim Stoppen (`docker stop`) wird nur der laufende Auftrag zu Ende gebracht; noch wartende Aufträge
werden mit einer Log-Zeile verworfen.

### Einrichtung

1. Repo im Compose-Ordner (neben der `docker-compose.yml` von Mealie) klonen:

   ```bash
   git clone https://github.com/Fischjoghurt/mealie-insta-parser.git mealie-insta-parser
   ```

2. In Mealie einen eigenen API-Token für den Parser anlegen (*Profil → API-Tokens*) und in die
   `.env` des Compose-Ordners eintragen:

   ```bash
   INSTA_PARSER_MEALIE_TOKEN=eyJ...
   ```

3. Den Service `insta-parser` aus
   [`docker-compose.example.yml`](docker-compose.example.yml) in die eigene `docker-compose.yml`
   übernehmen (inkl. Volume `insta-parser-cache`). Er erwartet die Services `mealie` und
   `libretranslate` im selben Netz; ohne LibreTranslate `depends_on: libretranslate` und
   `TRANSLATE_URL` entfernen. Ein `ports:` ist nicht nötig, Mealie erreicht den Dienst intern unter
   `http://insta-parser:8080`.

4. Probelauf ohne Schreiben:

   ```bash
   docker compose run --rm insta-parser run --dry-run
   ```

5. Dienst bauen und starten:

   ```bash
   docker compose up -d --build
   ```

6. **Mit Import-Hook** (nur mit Mealie aus dem
   [Fork, Branch `personal-import-hook`](https://github.com/Fischjoghurt/mealie/tree/personal-import-hook)):
   `RECIPE_IMPORT_HOOK_URL` im Mealie-Service setzen und Schritt 7 weglassen:

   ```yaml
   environment:
     RECIPE_IMPORT_HOOK_URL: http://insta-parser:8080/import
     # RECIPE_IMPORT_HOOK_TIMEOUT: 120   # größer als --import-timeout des Parsers halten
   ```

   Andere Rezepte (kein `instagram.com` in der URL) beantwortet der Parser sofort mit „skipped“,
   ohne Mealie abzufragen. Ein noch eingerichteter Benachrichtiger schadet nicht: Sein Event kommt
   erst nach dem Parsen an und wird als „bereits geparst“ übersprungen.

7. **Ohne Import-Hook** (Mealie von upstream): **Benachrichtiger** in Mealie anlegen: *Haushalt → Benachrichtiger → Erstellen*
   - Name: z. B. „Insta-Parser“
   - Apprise-URL: `json://insta-parser:8080/webhook`
   - Events: **nur** „Rezept erstellt“ anhaken.

   Warum nur dieses Event: Der Parser schreibt das Rezept per PATCH zurück, das löst in Mealie
   „Rezept aktualisiert“ aus. Wäre dieses Event abonniert, würde sich der Parser selbst wieder
   anstoßen (Schleife). Der Dienst ignoriert zwar alle anderen Events, sie erzeugen aber unnötige
   Anfragen und Log-Zeilen.

8. **Rezeptaktion** anlegen: *Daten → Rezeptaktionen → Erstellen*
   - Name: „Instagram neu parsen“
   - Typ: POST
   - URL: `http://insta-parser:8080/reparse`

   Die Aktion erscheint dann im Menü jedes Rezepts und parst es neu.

9. **`HTTP_ALLOW_LIST`**: Mealie ruft Benachrichtiger und Rezeptaktionen nur für Adressen auf, die
   in `HTTP_ALLOW_LIST` erlaubt sind (der Import-Hook braucht das nicht). Die Liste muss das
   Docker-Netz enthalten, im Mealie-Service z. B.:

   ```yaml
   environment:
     HTTP_ALLOW_LIST: 172.16.0.0/12
   ```

### Hinweise

- **Verpasste Events:** Beim Start wird nichts nachgeholt. War der Dienst beim Import nicht
  erreichbar, das Rezept über die Rezeptaktion „Instagram neu parsen“ nachträglich parsen (oder
  einmalig `docker compose run --rm insta-parser run`).
- **Keine Authentifizierung:** Die Endpunkte sind ungeschützt und nur für das interne Compose-Netz
  gedacht. Den Port nicht nach außen freigeben.
- **Logs:** Jeder Auftrag und sein Ergebnis (aktualisiert, übersprungen, fehlgeschlagen) stehen im
  Log:

  ```bash
  docker compose logs -f insta-parser
  ```

- **Update:**

  ```bash
  (cd mealie-insta-parser && git pull) && docker compose up -d --build
  ```

- Der Übersetzungs-Cache liegt im Volume `insta-parser-cache` (`/cache` im Container) und bleibt
  bei Updates erhalten.

## Tests

```bash
python3 -m unittest discover -s tests
```
