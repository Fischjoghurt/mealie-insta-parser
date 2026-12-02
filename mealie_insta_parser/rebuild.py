"""Recipe rebuild: what becomes of one Mealie recipe (no HTTP, no output).

`rebuild_recipe()` decides whether a recipe is processed and builds the PATCH payload. All rules
about the Original-Caption note live here: the note wins over the description (the description was
already replaced on the first run). With `caption_note`, all old Original-Caption notes are dropped
and exactly one new one is appended; without it, no new note is created: the note the caption came
from (the last non-empty one) stays at its position and all other Original-Caption notes are dropped.
Servings, yield and times are only filled when the recipe has none. The only side effect is the
creation of units/foods through the Resolver the caller passes in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Callable

from .caption import ParsedRecipe, better_name, extract_caption, parse_caption
from .ingredients import Resolver, parse_ingredient, split_combined

if TYPE_CHECKING:
    from .translate import RecipeTranslation, Translation

CAPTION_NOTE_TITLE = "Original-Caption"
PLACEHOLDER_INGREDIENTS = {"could not detect ingredients", ""}
PLACEHOLDER_STEPS = {"could not detect instructions", ""}


class SkipReason(StrEnum):
    ALREADY_PARSED = "already_parsed"
    NO_CAPTION = "no_caption"
    NO_INGREDIENTS = "no_ingredients"


@dataclass
class Rebuild:
    """A recipe ready to patch: the payload plus what the caller needs for its output."""
    payload: dict
    parsed: ParsedRecipe
    name: str | None  # new name, None if unchanged
    view: RecipeTranslation


def is_instagram(recipe: dict) -> bool:
    url = (recipe.get("orgURL") or recipe.get("org_url") or "").lower()
    return "instagram.com" in url


def _ingredient_text(ing: dict) -> str:
    return (ing.get("note") or ing.get("display") or ing.get("originalText") or "").strip().lower()


def needs_parsing(recipe: dict) -> bool:
    """True if Mealie only stored placeholders (or nothing) for ingredients and steps."""
    ings = recipe.get("recipeIngredient") or []
    steps = recipe.get("recipeInstructions") or []
    ing_empty = all(_ingredient_text(i) in PLACEHOLDER_INGREDIENTS for i in ings)
    steps_empty = all((s.get("text") or "").strip().lower() in PLACEHOLDER_STEPS for s in steps)
    return ing_empty and steps_empty


def _source_note_index(notes: list[dict]) -> int | None:
    """Index of the Original-Caption note the caption comes from: the last non-empty one."""
    found = None
    for i, note in enumerate(notes):
        if note.get("title") == CAPTION_NOTE_TITLE and note.get("text"):
            found = i
    return found


def _caption(recipe: dict) -> str:
    """The caption to parse: the last non-empty Original-Caption note, else the description."""
    notes = recipe.get("notes") or []
    i = _source_note_index(notes)
    if i is not None:
        return notes[i]["text"]
    return extract_caption(recipe.get("description"), recipe.get("name"))


def rebuild_recipe(recipe: dict, *, translation: Translation,
                   resolver: Callable[[], Resolver | None],
                   force: bool = False, keep_name: bool = False,
                   caption_note: bool = True) -> Rebuild | SkipReason:
    """Rebuild a full Mealie recipe from its caption. `resolver` is called only once the recipe
    is not skipped (it may load units/foods); returning None leaves ingredients unstructured.
    `recipe` is not modified."""
    if not force and not needs_parsing(recipe):
        return SkipReason.ALREADY_PARSED
    caption = _caption(recipe)
    if not caption:
        return SkipReason.NO_CAPTION
    parsed = parse_caption(caption)
    if not parsed.ok:
        return SkipReason.NO_INGREDIENTS

    name = None if keep_name else better_name(recipe.get("name"), caption)
    view = translation.for_recipe(caption)
    name = view.apply(parsed, name)
    payload = build_patch(recipe, parsed, caption, name, caption_note=caption_note,
                          resolver=resolver(), view=view)
    return Rebuild(payload, parsed, name, view)


def _ref(obj: dict | None) -> dict | None:
    """Only send what Mealie needs to link an existing unit/food."""
    if not obj:
        return None
    return {k: obj[k] for k in ("id", "name", "pluralName", "abbreviation") if k in obj}


def build_ingredients(parsed: ParsedRecipe, resolver: Resolver | None,
                      view: RecipeTranslation | None = None) -> list[dict]:
    """Mealie ingredients for `parsed`; `view` is the recipe's translation view, passed on to the Resolver."""
    out = []
    for ing in parsed.ingredients:
        title = ing.title
        for line in split_combined(ing.text) if resolver else [ing.text]:
            item = {"referenceId": str(uuid.uuid4()), "title": title, "originalText": ing.text}
            title = None
            if resolver:
                resolved = resolver.resolve(parse_ingredient(line), view)
                item.update(resolved, unit=_ref(resolved["unit"]), food=_ref(resolved["food"]), originalText=ing.text)
            else:
                item.update(note=line, quantity=0, unit=None, food=None)
            out.append(item)
    return out


def build_patch(recipe: dict, parsed: ParsedRecipe, original_caption: str,
                new_name: str | None = None, caption_note: bool = True,
                resolver: Resolver | None = None, view: RecipeTranslation | None = None) -> dict:
    """Build the PATCH payload for Mealie from a parsed caption. With `caption_note`, existing
    Original-Caption notes are dropped (so re-parsing doesn't duplicate them) and one new one is
    appended. Without it, the note the caption came from (the last non-empty one) stays in place,
    so the caption is never lost; all other Original-Caption notes are dropped."""
    ingredients = build_ingredients(parsed, resolver, view)

    steps = [
        {"id": str(uuid.uuid4()), "title": st.title or "", "summary": "", "text": st.text, "ingredientReferences": []}
        for st in parsed.steps
    ]

    old_notes = recipe.get("notes") or []
    source = None if caption_note else _source_note_index(old_notes)
    notes = [n for i, n in enumerate(old_notes) if n.get("title") != CAPTION_NOTE_TITLE or i == source]
    for title, text in parsed.notes:
        notes.append({"title": title, "text": text})
    if caption_note and original_caption:
        notes.append({"title": CAPTION_NOTE_TITLE, "text": original_caption})

    payload: dict[str, Any] = {
        "recipeIngredient": ingredients,
        "recipeInstructions": steps,
        "notes": notes,
        "description": parsed.description,
    }
    if new_name:
        payload["name"] = new_name
    if parsed.servings and not recipe.get("recipeServings"):
        payload["recipeServings"] = parsed.servings
    if parsed.yield_text and not recipe.get("recipeYield"):
        payload["recipeYield"] = parsed.yield_text
    for key, val in (("prepTime", parsed.prep_time), ("performTime", parsed.perform_time), ("totalTime", parsed.total_time)):
        if val and not recipe.get(key):
            payload[key] = val
    return payload
