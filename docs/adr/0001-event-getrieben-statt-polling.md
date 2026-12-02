# Event-getrieben über Mealie-Benachrichtiger und Rezeptaktion statt Polling

## Kontext

Neu importierte Instagram-Reels sollen ohne manuellen Aufruf geparst werden, der Parser läuft dafür
als Container neben Mealie. `watch` fragt die komplette Rezeptliste in festen Abständen ab: Das
kostet bei jedem Durchlauf API-Anfragen, verzögert das Ergebnis um bis zu ein Intervall und bietet
keinen Weg, ein einzelnes Rezept aus Mealie heraus neu zu parsen.

## Entscheidung

Der Dienst `serve` wird von Mealie angestoßen:

- Ein Mealie-Benachrichtiger (Apprise `json://…/webhook`) meldet **nur** `recipe_created`. Ein
  Event ohne Rezept-Slug (Massenimport) startet nach einer kurzen Wartezeit (`--bulk-delay`) einen
  Durchlauf über alle unverarbeiteten Instagram-Rezepte.
- Eine Mealie-Rezeptaktion (POST `/reparse`) parst ein einzelnes Rezept erzwungen neu.
- **Kein Nachholen beim Start:** Was bei gestopptem Dienst importiert wurde, wird über die
  Rezeptaktion oder einen einmaligen `run` nachgeholt.
- **Nur `recipe_created` abonniert (Schleifenschutz):** Unser eigener PATCH löst
  `recipe_updated` aus; würde das verarbeitet, stieße der Parser sich selbst wieder an. Der Dienst
  ignoriert andere Events zusätzlich auch selbst.
- **Keine Authentifizierung:** Der Dienst ist nur im internen Compose-Netz erreichbar, der Port
  wird nicht veröffentlicht.
- **Rückmeldung nur über Logs:** Anfragen werden sofort mit `202` beantwortet und in einer
  Warteschlange nacheinander abgearbeitet. Ergebnis und Fehler stehen nur in
  `docker compose logs insta-parser`; Mealie zeigt davon nichts an.

## Konsequenzen

- Ein Event, das ankommt, während der Dienst nicht läuft, geht verloren; der Betreiber muss das
  bemerken und von Hand nachholen.
- Mealie muss den Dienst aufrufen dürfen: `HTTP_ALLOW_LIST` muss das Docker-Netz enthalten.
- Wer Zugriff auf das Compose-Netz hat, kann beliebige Rezepte neu parsen lassen.
- `watch` bleibt für Installationen ohne Benachrichtiger erhalten.
