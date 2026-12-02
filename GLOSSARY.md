# Glossar

Begriffe dieses Projekts, wie sie in Code, Issues und Tests verwendet werden.

## Rezept-Umbau

**Rezept-Umbau** (`rebuild_recipe`, `rebuild.py`): was aus einem einzelnen Mealie-Rezept wird. Entscheidet, ob es übersprungen wird (`SkipReason`), welche Caption gilt (die `Original-Caption`-Notiz vor der Beschreibung), und baut den PATCH-Payload. Ohne HTTP und ohne Ausgabe; Einheiten und Lebensmittel legt nur der übergebene Resolver an.

**Original-Caption-Notiz**: die Notiz mit dem Titel `Original-Caption`, in der die ungekürzte Caption gespeichert wird. Beim Neu-Parsen ist sie die Quelle, weil die Beschreibung schon überschrieben ist. Nach jedem Umbau gibt es höchstens eine.

**Caption-Notiz**: eine Notiz, die der Parser aus der Caption gewonnen hat (Tipps, Nährwerte usw.). Ihr Titel trägt die Markierung ` (aus Caption)`, z. B. `Tipp (aus Caption)`; ohne Titel heißt sie nur `aus Caption`. Beim Neu-Parsen werden alle Caption-Notizen ersetzt; Notizen ohne Markierung gehören dem Nutzer (Ausnahme: exakte Duplikate aus Läufen vor der Markierung). Nicht zu verwechseln mit der Original-Caption-Notiz.

## Übersetzung

**Übersetzung** (`Translation`, `translate.py`): die Übersetzungsdienste MyMemory und LibreTranslate mit ihren Caches und Ausfällen, einmal pro Prozessor (`RecipeProcessor`). Ein Ausfall gilt bis zum nächsten Auftrag (`new_job()`); die Übersetzung wirft nie.

**Übersetzungs-Sicht** (`RecipeTranslation`): was für ein einzelnes Rezept übersetzt wird. Hängt von der erkannten Sprache der Caption ab; bei deutschen Rezepten (und bei unklarer Sprache) tut sie nichts. Entsteht über `Translation.for_recipe(caption)`.
