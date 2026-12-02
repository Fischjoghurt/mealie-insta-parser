"""Minimal Mealie REST client (stdlib only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import TYPE_CHECKING, Any, Iterator

from .caption import ParsedRecipe
from .ingredients import Resolver, parse_ingredient, split_combined

if TYPE_CHECKING:
    from .translate import RecipeTranslation

PLACEHOLDER_INGREDIENTS = {"could not detect ingredients", ""}
PLACEHOLDER_STEPS = {"could not detect instructions", ""}


class MealieError(RuntimeError):
    pass


class MealieClient:
    def __init__(self, base_url: str, token: str, timeout: float = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/json")
        # Cloudflare's browser integrity check blocks the default "Python-urllib" agent (error 1010)
        req.add_header("User-Agent", "mealie-insta-parser/0.1")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            with e:  # closes the response; avoids a ResourceWarning
                detail = e.read().decode(errors="replace")[:500]
            raise MealieError(f"{method} {path} -> HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise MealieError(f"{method} {path} -> {e.reason}") from e
        return json.loads(raw) if raw else None

    def iter_recipes(self, per_page: int = 100) -> Iterator[dict]:
        page = 1
        while True:
            data = self._request(
                "GET", "/api/recipes",
                params={"page": page, "perPage": per_page, "orderBy": "created_at", "orderDirection": "desc"},
            )
            yield from data.get("items", [])
            if page >= (data.get("total_pages") or data.get("totalPages") or 1):
                break
            page += 1

    def get_recipe(self, slug: str) -> dict:
        return self._request("GET", f"/api/recipes/{urllib.parse.quote(slug)}")

    def patch_recipe(self, slug: str, payload: dict) -> dict:
        return self._request("PATCH", f"/api/recipes/{urllib.parse.quote(slug)}", body=payload)

    def list_units(self) -> list[dict]:
        return self._request("GET", "/api/units", params={"perPage": -1})["items"]

    def list_foods(self) -> list[dict]:
        return self._request("GET", "/api/foods", params={"perPage": -1})["items"]

    def create_unit(self, name: str, plural: str | None, abbr: str | None) -> dict:
        body = {"name": name, "pluralName": plural, "abbreviation": abbr or "", "useAbbreviation": bool(abbr)}
        return self._request("POST", "/api/units", body=body)

    def create_food(self, name: str) -> dict:
        return self._request("POST", "/api/foods", body={"name": name})

    def resolver(self, dry_run: bool = False, create: bool = True) -> Resolver:
        """Resolver bound to this Mealie instance. In dry-run, missing units/foods are only simulated."""
        if not create:
            return Resolver(self.list_units(), self.list_foods())
        if dry_run:
            return Resolver(
                self.list_units(), self.list_foods(),
                create_unit=lambda n, pl, ab: {"id": None, "name": n, "pluralName": pl, "abbreviation": ab or ""},
                create_food=lambda n: {"id": None, "name": n},
            )
        return Resolver(self.list_units(), self.list_foods(), self.create_unit, self.create_food)


# --------------------------------------------------------------------------
# Recipe helpers
# --------------------------------------------------------------------------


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


def _ref(obj: dict | None) -> dict | None:
    """Only send what Mealie needs to link an existing unit/food."""
    if not obj:
        return None
    return {k: obj[k] for k in ("id", "name", "pluralName", "abbreviation") if k in obj}


def build_ingredients(parsed: ParsedRecipe, resolver: Resolver | None,
                      translation: RecipeTranslation | None = None) -> list[dict]:
    """Mealie ingredients for `parsed`; `translation` is the recipe's view, passed on to the Resolver."""
    out = []
    for ing in parsed.ingredients:
        title = ing.title
        for line in split_combined(ing.text) if resolver else [ing.text]:
            item = {"referenceId": str(uuid.uuid4()), "title": title, "originalText": ing.text}
            title = None
            if resolver:
                resolved = resolver.resolve(parse_ingredient(line), translation)
                item.update(resolved, unit=_ref(resolved["unit"]), food=_ref(resolved["food"]), originalText=ing.text)
            else:
                item.update(note=line, quantity=0, unit=None, food=None)
            out.append(item)
    return out


def build_patch(recipe: dict, parsed: ParsedRecipe, original_caption: str,
                new_name: str | None = None, keep_caption: bool = True,
                resolver: Resolver | None = None, translation: RecipeTranslation | None = None) -> dict:
    """Build the PATCH payload for Mealie from a parsed caption."""
    ingredients = build_ingredients(parsed, resolver, translation)

    steps = [
        {"id": str(uuid.uuid4()), "title": st.title or "", "summary": "", "text": st.text, "ingredientReferences": []}
        for st in parsed.steps
    ]

    notes = list(recipe.get("notes") or [])
    for title, text in parsed.notes:
        notes.append({"title": title, "text": text})
    if keep_caption and original_caption:
        notes.append({"title": "Original-Caption", "text": original_caption})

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
