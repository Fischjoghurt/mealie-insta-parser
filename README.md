# mealie-insta-parser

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

Die Original-Caption wird als Notiz „Original-Caption“ im Rezept behalten. Ein Titel wie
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
- Englische Einheiten (tbsp, cup, can …) und gängige englische Lebensmittel werden auf deutsche abgebildet.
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
```

Verarbeitet werden nur Rezepte, deren Original-URL `instagram.com` enthält und die noch keine
echten Zutaten/Schritte haben. Findet der Parser keine Zutaten, bleibt das Rezept unverändert.

## Tests

```bash
python3 -m unittest discover -s tests
```
