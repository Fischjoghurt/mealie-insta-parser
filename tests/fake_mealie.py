"""In-process fake of the Mealie REST API for tests.

Serves recipes (list + single), units and foods, accepts unit/food creation and
applies PATCHes to its stored recipes. Every write is recorded. Runs a
ThreadingHTTPServer on port 0 in a daemon thread; all state is guarded by a lock,
so tests may inspect it while another thread (e.g. a serve worker) talks to it.

    mealie = FakeMealie(recipes=[instagram_recipe("reel", SAMPLE_CAPTION)])
    mealie.start(); self.addCleanup(mealie.stop)
    ... MealieClient(mealie.url, "token") ...
    mealie.wait_for_patches(1)
"""

from __future__ import annotations

import copy
import json
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SAMPLE_CAPTION = """Die cremigste One-Pot-Pasta 🍝 in nur 15 Minuten!

🛒 Zutaten (für 2 Personen):
• 250 g Spaghetti
• 1 Zwiebel
• 2 Knoblauchzehen
• 200 ml Sahne
• 1 Prise Salz
• Parmesan

👩‍🍳 Zubereitung:
1️⃣ Zwiebel und Knoblauch fein hacken.
2️⃣ Alles mit 500 ml Wasser in einen Topf geben und aufkochen.
3️⃣ 10 Min. köcheln lassen, dabei regelmäßig rühren.

Folgt mir für mehr Rezepte! 💛
#pasta #onepot #rezept"""

# Fields the list endpoint returns; like real Mealie, no ingredients/instructions.
_SUMMARY_KEYS = ("id", "slug", "name", "description", "orgURL")


def instagram_recipe(slug: str, caption: str, **overrides) -> dict:
    """An Instagram recipe as Mealie's OpenGraph fallback stores it (placeholders only)."""
    recipe = {
        "id": str(uuid.uuid4()),
        "slug": slug,
        "name": slug,
        "description": caption,
        "orgURL": f"https://www.instagram.com/reel/{slug}/",
        "recipeIngredient": [{"note": "Could not detect ingredients", "display": "Could not detect ingredients"}],
        "recipeInstructions": [{"text": "Could not detect instructions"}],
        "notes": [],
    }
    recipe.update(overrides)
    return recipe


def parsed_recipe(slug: str, caption: str = SAMPLE_CAPTION, **overrides) -> dict:
    """An Instagram recipe that already has real ingredients/steps and an Original-Caption note."""
    recipe = instagram_recipe(
        slug, "Schon geparst",
        recipeIngredient=[{"note": "250 g Spaghetti", "display": "250 g Spaghetti"}],
        recipeInstructions=[{"text": "Kochen."}],
        notes=[{"title": "Original-Caption", "text": caption}],
    )
    recipe.update(overrides)
    return recipe


class FakeMealie:
    def __init__(self, recipes=(), units=(), foods=()) -> None:
        self._lock = threading.Lock()
        self._recipes: dict[str, dict] = {r["slug"]: copy.deepcopy(r) for r in recipes}
        self._units: list[dict] = [copy.deepcopy(u) for u in units]
        self._foods: list[dict] = [copy.deepcopy(f) for f in foods]
        self._failing: dict[str, int] = {}
        self._failing_creation: dict[str, int] = {}  # "/api/units" or "/api/foods" -> status
        self._slow: dict[str, float] = {}
        self._patches: list[tuple[str, dict]] = []
        self._posts: list[tuple[str, dict]] = []
        self._requests: list[tuple[str, str]] = []
        self._server: ThreadingHTTPServer | None = None
        self.url = ""

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> "FakeMealie":
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(self))
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> "FakeMealie":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- configuration -------------------------------------------------------
    def add_recipe(self, recipe: dict) -> None:
        with self._lock:
            self._recipes[recipe["slug"]] = copy.deepcopy(recipe)

    def fail(self, slug: str, status: int = 500) -> None:
        """Every request on /api/recipes/<slug> answers with this status."""
        with self._lock:
            self._failing[slug] = status

    def fail_creation(self, path: str = "/api/foods", status: int = 500) -> None:
        """Every POST on `path` ("/api/units" or "/api/foods") answers with this status."""
        with self._lock:
            self._failing_creation[path] = status

    def slow(self, slug: str, seconds: float) -> None:
        """Every request on /api/recipes/<slug> is answered only after `seconds`."""
        with self._lock:
            self._slow[slug] = seconds

    def replace_foods(self, foods) -> None:
        """Swap the whole food list, e.g. to simulate foods renamed/deleted in Mealie."""
        with self._lock:
            self._foods[:] = [copy.deepcopy(f) for f in foods]

    def heal(self, slug: str) -> None:
        with self._lock:
            self._failing.pop(slug, None)

    # -- inspection (copies, safe to read from any thread) -------------------
    @property
    def patches(self) -> list[tuple[str, dict]]:
        """(slug, payload) for every successful PATCH, in order."""
        with self._lock:
            return copy.deepcopy(self._patches)

    @property
    def posts(self) -> list[tuple[str, dict]]:
        """(path, body) for every POST (unit/food creation), in order."""
        with self._lock:
            return copy.deepcopy(self._posts)

    @property
    def requests(self) -> list[tuple[str, str]]:
        """(method, path) for every request received, including failed ones."""
        with self._lock:
            return list(self._requests)

    def recipe(self, slug: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._recipes[slug])

    def wait_for_patches(self, count: int, timeout: float = 5.0) -> list[tuple[str, dict]]:
        """Poll until at least `count` PATCHes arrived; raises AssertionError on timeout."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            patches = self.patches
            if len(patches) >= count:
                return patches
            time.sleep(0.01)
        raise AssertionError(f"expected {count} PATCH(es) within {timeout}s, got {len(self.patches)}")

    # -- request handling (called from server threads) -----------------------
    def _handle(self, method: str, path: str, query: dict, body) -> tuple[int, object]:
        parts = path.strip("/").split("/")
        with self._lock:
            self._requests.append((method, path))
            delay = self._slow.get(urllib.parse.unquote(parts[-1]), 0) if parts[:2] == ["api", "recipes"] else 0
        time.sleep(delay)  # outside the lock, so other requests are not blocked
        with self._lock:
            parts = path.strip("/").split("/")
            if parts[:2] == ["api", "recipes"] and len(parts) == 3:
                return self._recipe_endpoint(method, urllib.parse.unquote(parts[2]), body)
            if method == "GET" and path == "/api/recipes":
                return 200, self._recipe_page(query)
            if path in ("/api/units", "/api/foods"):
                items = self._units if path == "/api/units" else self._foods
                if method == "GET":
                    return 200, {"items": copy.deepcopy(items)}
                if method == "POST" and path in self._failing_creation:
                    return self._failing_creation[path], {"detail": "Internal Server Error"}
                if method == "POST":
                    self._posts.append((path, copy.deepcopy(body)))
                    created = {"id": str(uuid.uuid4()), **body}
                    items.append(created)
                    return 201, created
            return 404, {"detail": "Not Found"}

    def _recipe_endpoint(self, method: str, slug: str, body) -> tuple[int, object]:
        if slug in self._failing:
            return self._failing[slug], {"detail": "Internal Server Error"}
        recipe = self._recipes.get(slug)
        if recipe is None:
            return 404, {"detail": "Not Found"}
        if method == "GET":
            return 200, copy.deepcopy(recipe)
        if method == "PATCH":
            self._patches.append((slug, copy.deepcopy(body)))
            recipe.update(copy.deepcopy(body))
            return 200, copy.deepcopy(recipe)
        return 405, {"detail": "Method Not Allowed"}

    def _recipe_page(self, query: dict) -> dict:
        page = int(query.get("page", 1))
        per_page = int(query.get("perPage", 50))
        summaries = [{k: r[k] for k in _SUMMARY_KEYS if k in r} for r in self._recipes.values()]
        total_pages = max(1, -(-len(summaries) // per_page))
        start = (page - 1) * per_page
        return {"items": summaries[start:start + per_page], "page": page, "per_page": per_page,
                "total": len(summaries), "total_pages": total_pages}


def _handler_for(fake: FakeMealie):
    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self):
            parsed = urllib.parse.urlparse(self.path)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, payload = fake._handle(self.command, parsed.path, query, body)
            out = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _dispatch

        def log_message(self, *args):
            pass

    return Handler
