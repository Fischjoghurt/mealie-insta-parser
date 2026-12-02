"""Minimal Mealie REST client (stdlib only). HTTP only; recipe rules live in `rebuild.py`."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator

from .ingredients import Resolver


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
