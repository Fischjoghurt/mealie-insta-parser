# Synchroner Import-Hook statt nur Benachrichtiger

## Kontext

Über den Benachrichtiger (ADR 0001) läuft der Parser erst, nachdem Mealie das Rezept angelegt und
den Nutzer schon hineinnavigiert hat. Der Nutzer sieht zunächst die Platzhalter, und ob das Parsen
geklappt hat, steht nur im Log. Mealie selbst soll möglichst wenig geändert werden, damit der eigene
Fork leicht mit upstream aktuell bleibt.

## Entscheidung

- Der Mealie-Fork ([`Fischjoghurt/mealie`, Branch `personal-import-hook`](https://github.com/Fischjoghurt/mealie/tree/personal-import-hook))
  bekommt einen generischen **Import-Hook** (`RECIPE_IMPORT_HOOK_URL`): Nach dem
  Speichern eines URL-/HTML-Imports (auch Massenimport) schickt Mealie Slug und `orgURL` per POST
  und wartet auf `{"status", "message"}`. Mealie kennt Instagram nicht; der Dienst entscheidet selbst.
- Der Parser bietet dafür `POST /import` an. Der Auftrag läuft durch dieselbe Warteschlange wie alle
  anderen (keine parallelen PATCHes), der Handler wartet auf das Ergebnis.
- **Fehler werden gemeldet, das Rezept bleibt:** `failed` zeigt Mealie als Warnung (Massenimport:
  Eintrag im Bericht). „Keine Caption“ und „keine Zutaten erkannt“ gelten dabei als `failed`, weil
  das Rezept dann mit Platzhaltern stehen bleibt.
- **Zeitlimit:** `/import` wartet höchstens `--import-timeout` (110 s), weniger als Mealies 120 s,
  damit Mealie eine verständliche Meldung bekommt. Der Auftrag läuft danach weiter.
- Der Benachrichtiger-Weg (`/webhook`) bleibt für Mealie ohne Hook erhalten.

## Konsequenzen

- Der Import in Mealie dauert so lange wie das Parsen (inkl. Übersetzung).
- Den Hook gibt es nur im Fork; mit Mealie von upstream gilt weiter ADR 0001.
- Fehlermeldungen kommen auf Deutsch vom Parser und werden von Mealie in einen englischen
  (übersetzbaren) Rahmen gesetzt.
