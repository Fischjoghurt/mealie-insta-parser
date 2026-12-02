# Aus der Caption geparste Notizen tragen eine sichtbare Markierung im Titel

## Kontext

Der Rezept-Umbau hängt die aus der Caption gewonnenen Notizen (Tipps, Nährwerte usw.) an die
vorhandenen Notizen an. Beim Neu-Parsen (`--force`, Rezeptaktion `/reparse`) wurden sie deshalb bei
jedem Lauf erneut angehängt (#21). Eine Mealie-Notiz hat nur `title` und `text`, es gibt kein Feld
für unsichtbare Metadaten. Ein Vergleich mit den neu geparsten Notizen allein reicht nicht: Neu
geparst wird meist, weil sich Parser oder Übersetzung geändert haben, und dann weichen die neuen
Notizen von den alten ab.

## Entscheidung

- Jede geparste Notiz bekommt den Titelzusatz ` (aus Caption)` (`Tipp (aus Caption)`); eine Notiz
  ohne Titel heißt `aus Caption`.
- Beim Neu-Parsen werden alle markierten Notizen entfernt und die neuen am Ende vor der
  `Original-Caption`-Notiz angehängt. Änderungen des Nutzers an markierten Notizen gehen dabei
  verloren, wie bei Zutaten und Schritten.
- Notizen ohne Markierung gehören dem Nutzer. Einzige Ausnahme für Rezepte aus der Zeit vor der
  Markierung: Stimmen Titel und Text (an den Enden getrimmt) exakt mit einer neu geparsten Notiz
  überein, wird die alte entfernt.
- Die Regeln der `Original-Caption`-Notiz (#19) bleiben unverändert.

## Konsequenzen

- Der Zusatz ist im Rezept sichtbar.
- Das Format steht als Daten in den Rezepten der Nutzer; eine Änderung des Zusatzes bräuchte eine
  Übergangsregel für den alten.
- Wer eine Caption-Notiz bearbeiten und behalten will, entfernt den Zusatz aus dem Titel. Bleibt
  dabei der Text unverändert, greift die Altbestand-Regel: Die Notiz wird durch die neu markierte
  ersetzt, der Inhalt bleibt also erhalten.
- Ältere Duplikate, die nicht exakt übereinstimmen, müssen von Hand entfernt werden.
