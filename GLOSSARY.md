# Glossar

Begriffe dieses Projekts, wie sie in Code, Issues und Tests verwendet werden.

## Übersetzung

**Übersetzung** (`Translation`, `translate.py`): die Übersetzungsdienste MyMemory und LibreTranslate mit ihren Caches und Ausfällen, einmal pro Prozessor (`RecipeProcessor`). Ein Ausfall gilt bis zum nächsten Auftrag (`new_job()`); die Übersetzung wirft nie.

**Übersetzungs-Sicht** (`RecipeTranslation`): was für ein einzelnes Rezept übersetzt wird. Hängt von der erkannten Sprache der Caption ab; bei deutschen Rezepten (und bei unklarer Sprache) tut sie nichts. Entsteht über `Translation.for_recipe(caption)`.
