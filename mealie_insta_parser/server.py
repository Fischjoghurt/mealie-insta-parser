"""HTTP service for event-driven parsing (`serve`).

Mealie triggers it; request handlers only validate the payload, turn it into `Job`s
and answer 202. A single worker thread runs the jobs one after another through the
shared `RecipeProcessor`, so there are never parallel PATCHes or duplicate unit/food
creation. Any exception inside a job is logged and the worker keeps going.

Extending: add a job kind (constant + `Worker` handler in `_handlers`) and/or a POST
route (`ParserServer.routes`: path -> function(body) -> list[Job], raising `BadRequest`
for a 400).

    server = ParserServer(processor, host="127.0.0.1", port=0).start()
    ... server.url ...
    server.stop()
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .mealie import MealieError, is_instagram
from .pipeline import FAILED, SKIPPED, UPDATED, RecipeProcessor

# Job kinds
RECIPE = "recipe"  # one recipe by slug; force=False only parses placeholder recipes
ALL = "all"  # every unparsed Instagram recipe (like `run`), after the bulk delay

DEFAULT_BULK_DELAY = 10.0  # seconds; gives Mealie time to import a bulk batch in the background


def log(message: str) -> None:
    print(message, flush=True)


class BadRequest(ValueError):
    """Raised by a route when the payload is unusable; answered with 400."""


@dataclass(frozen=True)
class Job:
    kind: str
    slug: str | None = None
    force: bool = False
    source: str = ""  # where the job came from, for log lines (e.g. "webhook")


class Worker:
    """Single consumer of the job queue. Runs in its own thread."""

    def __init__(self, processor: RecipeProcessor, bulk_delay: float = DEFAULT_BULK_DELAY) -> None:
        self.processor = processor
        self.bulk_delay = bulk_delay
        self.jobs: queue.Queue[Job | None] = queue.Queue()
        self._handlers: dict[str, Callable[[Job], None]] = {RECIPE: self._run_recipe, ALL: self._run_all}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="insta-parser-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Let the queued jobs finish, then end the thread."""
        if self._thread:
            self.jobs.put(None)
            self._thread.join()
            self._thread = None

    def enqueue(self, job: Job) -> None:
        self.jobs.put(job)

    def _loop(self) -> None:
        while True:
            job = self.jobs.get()
            if job is None:
                return
            try:
                self._handlers[job.kind](job)
            except Exception as e:  # one broken job must not stop the service
                log(f"✗ Auftrag {job.kind} {job.slug or ''} fehlgeschlagen: {e!r}")
                traceback.print_exc(file=sys.stdout)
            finally:
                try:
                    self.processor.save_caches()
                except Exception as e:
                    log(f"! Übersetzungs-Cache konnte nicht gespeichert werden: {e!r}")
                sys.stdout.flush()

    def _run_recipe(self, job: Job) -> None:
        slug = job.slug
        try:
            recipe = self.processor.client.get_recipe(slug)
        except MealieError as e:
            log(f"✗ {slug}: Rezept konnte nicht geladen werden: {e}")
            return
        if not is_instagram(recipe):
            log(f"= {slug}: kein Instagram-Rezept, übersprungen")
            return
        result = self.processor.process(recipe, force=job.force)
        if result.status == UPDATED:
            log(f"Auftrag {slug}: aktualisiert ({result.ingredients} Zutaten, {result.steps} Schritte"
                f"{', übersetzt' if result.translated else ''})")
        elif result.status == SKIPPED:
            reasons = {"already_parsed": "hat bereits Zutaten/Schritte", "no_caption": "keine Beschreibung",
                       "no_ingredients": "keine Zutaten erkannt"}
            log(f"= {slug}: übersprungen ({reasons.get(result.reason, result.reason)})")
        elif result.status == FAILED:
            log(f"✗ {slug}: fehlgeschlagen: {result.reason}")


    def _run_all(self, job: Job) -> None:
        # Sleeping here (not in the HTTP handler) keeps the response fast and the pass serialized
        if self.bulk_delay > 0:
            log(f"Durchlauf in {self.bulk_delay:g}s …")
            time.sleep(self.bulk_delay)
        counts = {UPDATED: 0, SKIPPED: 0, FAILED: 0}
        for summary in self.processor.client.iter_recipes():
            if is_instagram(summary):
                counts[self.processor.process(summary).status] += 1
        log(f"Durchlauf ({job.source or 'alle'}): {counts[UPDATED]} aktualisiert, "
            f"{counts[SKIPPED]} übersprungen, {counts[FAILED]} fehlgeschlagen")


# --------------------------------------------------------------------------
# Routes: payload -> jobs
# --------------------------------------------------------------------------


def webhook_jobs(body: dict) -> list[Job]:
    """Mealie notifier (Apprise json://): only recipe_created is acted on (loop guard against
    the recipe_updated our own PATCH triggers)."""
    event_type = body.get("event_type")
    if event_type != "recipe_created":
        log(f"Webhook: Event '{event_type}' ignoriert")
        return []
    document = body.get("document_data") or {}
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except json.JSONDecodeError as e:
            raise BadRequest(f"document_data ist kein gültiges JSON: {e}") from e
    if not isinstance(document, dict):
        raise BadRequest("document_data ist kein JSON-Objekt")
    slug = document.get("recipe_slug")
    if not slug:
        # Bulk import: only a report_id; Mealie imports the recipes in the background
        log("Webhook: recipe_created ohne recipe_slug (Massenimport), Durchlauf eingereiht")
        return [Job(ALL, force=False, source="massenimport")]
    log(f"Webhook: recipe_created für {slug}, Auftrag eingereiht")
    return [Job(RECIPE, slug=slug, force=False, source="webhook")]


def reparse_jobs(body: dict) -> list[Job]:
    """Mealie recipe action ("Instagram neu parsen", POST): the whole recipe arrives as `content`.
    Always forced, so an already parsed recipe is re-parsed from its stored Original-Caption."""
    content = body.get("content")
    slug = content.get("slug") if isinstance(content, dict) else None
    if not slug or not isinstance(slug, str):
        raise BadRequest("content.slug fehlt")
    log(f"Rezeptaktion: Neu-Parsen für {slug}, Auftrag eingereiht")
    return [Job(RECIPE, slug=slug, force=True, source="reparse")]


class ParserServer:
    def __init__(self, processor: RecipeProcessor, host: str = "0.0.0.0", port: int = 8080,
                 bulk_delay: float = DEFAULT_BULK_DELAY) -> None:
        self.worker = Worker(processor, bulk_delay=bulk_delay)
        self.routes: dict[str, Callable[[dict], list[Job]]] = {"/webhook": webhook_jobs, "/reparse": reparse_jobs}
        self._httpd = ThreadingHTTPServer((host, port), _handler_for(self))
        self._httpd.daemon_threads = True
        self._thread: threading.Thread | None = None
        host_shown = "127.0.0.1" if host in ("", "0.0.0.0") else host
        self.url = f"http://{host_shown}:{self._httpd.server_port}"

    def start(self) -> "ParserServer":
        self.worker.start()
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.1},
                                        name="insta-parser-http", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop accepting requests, finish queued jobs, release the socket."""
        if self._thread:
            self._httpd.shutdown()
            self._thread.join()
            self._thread = None
        self._httpd.server_close()
        self.worker.stop()

    def serve_forever(self) -> None:
        """Blocking variant for the CLI; returns on KeyboardInterrupt/SystemExit."""
        self.start()
        log(f"insta-parser lauscht auf {self._httpd.server_address[0]}:{self._httpd.server_port}")
        try:
            while self._thread and self._thread.is_alive():
                self._thread.join(0.5)
        except (KeyboardInterrupt, SystemExit):
            log("Beende …")
        finally:
            self.stop()

    def enqueue(self, job: Job) -> None:
        self.worker.enqueue(job)

    def __enter__(self) -> "ParserServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def _handler_for(server: ParserServer):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, payload: dict) -> None:
            out = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            if self.path.split("?")[0] == "/status":
                self._reply(200, {"status": "ok"})
            else:
                log(f"GET {self.path}: unbekannter Pfad")
                self._reply(404, {"detail": "Not Found"})

        def do_POST(self) -> None:
            path = self.path.split("?")[0]
            route = server.routes.get(path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if route is None:
                log(f"POST {path}: unbekannter Pfad")
                self._reply(404, {"detail": "Not Found"})
                return
            try:
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise BadRequest("Body ist kein JSON-Objekt")
                jobs = route(body)
            except (json.JSONDecodeError, UnicodeDecodeError, BadRequest) as e:
                log(f"POST {path}: ungültige Anfrage: {e}")
                self._reply(400, {"detail": str(e)})
                return
            for job in jobs:
                server.enqueue(job)
            self._reply(202, {"queued": len(jobs)})

        def log_message(self, *args) -> None:
            pass  # own German log lines instead of the access log

    return Handler
