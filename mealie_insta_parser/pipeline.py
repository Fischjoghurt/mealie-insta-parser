"""Single-recipe processing, reusable by one-shot runs and long-lived callers.

`RecipeProcessor` owns the translators and the (lazily built) Resolver, so they are
shared across recipes. The Resolver indexes units/foods it creates itself, so it stays
current within a run; `serve` calls `new_job()` per job to see changes made in Mealie and to retry translators after an outage. Console output is identical to what `run` always printed.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from enum import StrEnum

from .caption import ParsedRecipe, better_name, extract_caption, parse_caption
from .ingredients import translate_note
from .mealie import MealieClient, MealieError, build_patch, needs_parsing
from .translate import detect_language, translate_recipe

@dataclass(frozen=True)
class ProcessOptions:
    """How recipes are processed; the CLI builds this from its flags. `force` is not here:
    it is decided per call (`process(..., force=...)`)."""
    dry_run: bool = False  # don't write; simulate unit/food creation
    verbose: bool = False
    keep_name: bool = False  # don't replace the recipe name
    caption_note: bool = True  # store the caption as an Original-Caption note
    create: bool = True  # create missing units/foods in Mealie
    translate: bool = True  # use LibreTranslate/MyMemory when configured in the env
    structure: bool = True  # split ingredients into quantity/unit/food


class Status(StrEnum):
    UPDATED = "updated"
    SKIPPED = "skipped"
    FAILED = "failed"


class SkipReason(StrEnum):
    ALREADY_PARSED = "already_parsed"
    NO_CAPTION = "no_caption"
    NO_INGREDIENTS = "no_ingredients"


@dataclass
class RecipeResult:
    slug: str
    status: Status
    reason: SkipReason | None = None  # only when SKIPPED
    error: str | None = None  # only when FAILED: the error message
    ingredients: int = 0
    steps: int = 0
    translated: bool = False


def _format_ingredient(item: dict) -> str:
    q = item.get("quantity") or 0
    qty = (f"{q:g}" if q else "").rjust(5)
    unit = (item.get("unit") or {}).get("name") or ""
    food = item.get("food") or {}
    food_s = (food.get("name") or "") + (" (neu)" if food and not food.get("id") else "")
    note = f"  [{item['note']}]" if item.get("note") else ""
    return f"{qty} {unit:<12} {food_s}{note}"


def format_parsed(parsed: ParsedRecipe, name: str | None = None, ingredients: list[dict] | None = None) -> str:
    out = []
    if name:
        out.append(f"Name:        {name}")
    if parsed.yield_text:
        out.append(f"Portionen:   {parsed.yield_text}")
    for label, v in (("Vorbereitung", parsed.prep_time), ("Kochzeit", parsed.perform_time), ("Gesamtzeit", parsed.total_time)):
        if v:
            out.append(f"{label + ':':<13}{v}")
    if parsed.description:
        out.append("Beschreibung:\n  " + parsed.description.replace("\n", "\n  "))
    if ingredients is not None and any(i.get("food") or i.get("unit") for i in ingredients):
        out.append(f"Zutaten ({len(ingredients)}):  Menge | Einheit | Lebensmittel  [Notiz]")
        for item in ingredients:
            if item.get("title"):
                out.append(f"  [{item['title']}]")
            out.append(f"  {_format_ingredient(item)}")
    else:
        out.append(f"Zutaten ({len(parsed.ingredients)}):")
        for ing in parsed.ingredients:
            if ing.title:
                out.append(f"  [{ing.title}]")
            out.append(f"  - {ing.text}")
    out.append(f"Schritte ({len(parsed.steps)}):")
    for i, st in enumerate(parsed.steps, 1):
        if st.title:
            out.append(f"  [{st.title}]")
        out.append(f"  {i}. {st.text}")
    if parsed.notes:
        out.append("Notizen:")
        for title, text in parsed.notes:
            out.append(f"  * {title}: " + text.replace("\n", "\n    "))
    return "\n".join(out)


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "ja", "on")


def make_libre_translator(options: ProcessOptions):
    """LibreTranslate client if TRANSLATE_URL is configured, else None."""
    url = os.environ.get("TRANSLATE_URL")
    if not url or not options.translate:
        return None
    from .translate import Translator
    return Translator(url, target=os.environ.get("TRANSLATE_TARGET", "de"),
                      api_key=os.environ.get("TRANSLATE_API_KEY") or None)


def make_text_translator(options: ProcessOptions, libre=None):
    """MyMemory for steps/name/description if TRANSLATE_STEPS is on; LibreTranslate as fallback."""
    if not options.translate or not _env_flag("TRANSLATE_STEPS"):
        return None
    from .translate import MyMemoryTranslator, TextTranslator
    target = os.environ.get("TRANSLATE_TARGET", "de")
    primary = MyMemoryTranslator(email=os.environ.get("MYMEMORY_EMAIL") or None, target=target)
    return TextTranslator(primary, fallback=libre)


class RecipeProcessor:
    """Parses and patches single recipes according to `options`; translators come from the env."""

    def __init__(self, client: MealieClient, options: ProcessOptions | None = None) -> None:
        self.client = client
        self.options = options or ProcessOptions()
        self.libre = make_libre_translator(self.options)  # one instance: shares its cache between food matching and fallback
        self.text_translator = make_text_translator(self.options, self.libre)
        self._resolver = None

    def new_job(self) -> None:
        """Start of a job for long-lived callers (`serve`): forget the unit/food index so units/foods
        renamed or deleted in Mealie are picked up, and let the translators retry after an outage
        (an outage counts per job; caches are kept)."""
        self._resolver = None
        if self.libre:
            self.libre.reset_failure()
        if self.text_translator:
            self.text_translator.reset_failure()  # may reset the shared LibreTranslate again; harmless

    def _get_resolver(self):
        if self._resolver is None and self.options.structure:
            self._resolver = self.client.resolver(dry_run=self.options.dry_run, create=self.options.create)
        return self._resolver

    def process(self, recipe: dict | str, force: bool = False) -> RecipeResult:
        """Process one recipe (slug, list summary or full recipe). `force` also re-parses recipes
        that already have ingredients/steps.
        Mealie errors become a FAILED result; other exceptions propagate."""
        slug = recipe if isinstance(recipe, str) else recipe["slug"]
        try:
            return self._process(slug, recipe, force)
        except MealieError as e:
            print(f"✗ {slug}: {e}", file=sys.stderr)
            return RecipeResult(slug, Status.FAILED, error=str(e))

    def process_many(self, recipes, force: bool = False, stop=None) -> dict[Status, int]:
        """Process recipes one after another; returns counts per status. `stop()` returning true
        ends the loop early (between recipes)."""
        counts = {status: 0 for status in Status}
        for recipe in recipes:
            if stop and stop():
                break
            counts[self.process(recipe, force=force).status] += 1
        return counts

    def _process(self, slug: str, recipe: dict | str, force: bool) -> RecipeResult:
        opts = self.options
        if isinstance(recipe, str) or "recipeIngredient" not in recipe:
            recipe = self.client.get_recipe(slug)
        if not force and not needs_parsing(recipe):
            if opts.verbose:
                print(f"= {slug}: hat bereits Zutaten/Schritte, übersprungen")
            return RecipeResult(slug, Status.SKIPPED, SkipReason.ALREADY_PARSED)

        caption = extract_caption(recipe.get("description"), recipe.get("name"))
        # When re-parsing (--force) the description was already replaced; use the stored original
        for note in recipe.get("notes") or []:
            if note.get("title") == "Original-Caption" and note.get("text"):
                caption = note["text"]
        if not caption:
            print(f"! {slug}: keine Beschreibung vorhanden")
            return RecipeResult(slug, Status.SKIPPED, SkipReason.NO_CAPTION)

        parsed = parse_caption(caption)
        if not parsed.ok:
            print(f"! {slug}: keine Zutaten erkannt, nicht verändert")
            return RecipeResult(slug, Status.SKIPPED, SkipReason.NO_INGREDIENTS)

        new_name = None if opts.keep_name else better_name(recipe.get("name"), caption)
        lang = detect_language(caption)
        text_translator = self.text_translator
        translated_info = ""
        if text_translator and lang == "en":
            before = text_translator.primary.chars_sent if text_translator.primary else 0
            new_name = translate_recipe(parsed, new_name, text_translator)
            sent = (text_translator.primary.chars_sent if text_translator.primary else 0) - before
            translated_info = f", übersetzt (en→de, {sent} Zeichen an MyMemory)"
        # don't duplicate the Original-Caption note on --force
        recipe_for_patch = dict(recipe)
        recipe_for_patch["notes"] = [n for n in recipe.get("notes") or [] if n.get("title") != "Original-Caption"]
        resolver = self._get_resolver()
        if resolver:
            # LibreTranslate only for English recipes: food matching ("chickpeas" -> "Kichererbse") and
            # notes ("to taste" -> "nach Geschmack"). A German line must not come back as "Fakultatives".
            english = lang == "en" and opts.translate
            libre = self.libre if english else None
            resolver.translate = libre
            resolver.note_translate = (lambda note: translate_note(note, libre)) if english else None
        payload = build_patch(recipe_for_patch, parsed, caption, new_name,
                              keep_caption=opts.caption_note, resolver=resolver)

        print(f"{'~' if opts.dry_run else '✓'} {slug}: {len(payload['recipeIngredient'])} Zutaten, "
              f"{len(parsed.steps)} Schritte{translated_info}")
        for orig, german in resolver.translated if resolver else []:
            print(f"  übersetzt: {orig} → {german}")
        if resolver:
            resolver.translated.clear()
        if opts.dry_run or opts.verbose:
            print("  " + format_parsed(parsed, new_name, payload["recipeIngredient"]).replace("\n", "\n  "))
        if not opts.dry_run:
            self.client.patch_recipe(slug, payload)
        return RecipeResult(slug, Status.UPDATED, ingredients=len(payload["recipeIngredient"]),
                            steps=len(parsed.steps), translated=bool(translated_info))

    def save_caches(self) -> None:
        """Persist translation caches (MyMemory and LibreTranslate); cheap if nothing changed."""
        if self.text_translator:
            self.text_translator.save()
        elif self.libre:
            self.libre.save()

    def report_usage(self) -> None:
        """Print the MyMemory character count for this processor's lifetime, if any."""
        tt = self.text_translator
        if tt and tt.primary and tt.primary.chars_sent:
            limit = "50.000" if tt.primary.email else "5.000"
            print(f"MyMemory: {tt.primary.chars_sent} Zeichen in diesem Lauf (Tageslimit ca. {limit})")
