"""HTTP service for event-driven parsing (`serve`).

Mealie triggers it; request handlers only validate the payload, turn it into `Job`s
and answer 202. A single worker thread runs the jobs one after another through the
shared `RecipeProcessor`, so there are never parallel PATCHes or duplicate unit/food
creation. Any exception inside a job is logged and the worker keeps going.

Extending: add a job kind (`JobKind` member + `Worker` handler in `_handlers`) and/or a POST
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
import traceback
from dataclasses import dataclass
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .mealie import MealieError
from .pipeline import RecipeProcessor, Status
from .rebuild import SkipReason, is_instagram

class JobKind(StrEnum):
    RECIPE = "recipe"  # one recipe by slug; force=False only parses placeholder recipes
    ALL = "all"  # every unparsed Instagram recipe (like `run`), after the bulk delay

MAX_BODY = 1024 * 1024  # bytes; Mealie payloads are a few KiB
DEFAULT_BULK_DELAY = 10.0  # seconds; gives Mealie time to import a bulk batch in the background


def log(message: str) -> None:
    print(message, flush=True)


def log_error(message: str) -> None:
    """Failures go to stderr, like the "✗" lines RecipeProcessor prints in `run`."""
    print(message, file=sys.stderr, flush=True)


class BadRequest(ValueError):
    """Raised by a route when the payload is unusable; answered with 400."""


@dataclass(frozen=True)
class Job:
    kind: JobKind
    slug: str | None = None
    force: bool = False
    source: str = ""  # where the job came from, for log lines (e.g. "webhook")


class Worker:
    """Single consumer of the job queue. Runs in its own thread."""

    def __init__(self, processor: RecipeProcessor, bulk_delay: float = DEFAULT_BULK_DELAY) -> None:
        self.processor = processor
        self.client = processor.client
        self.bulk_delay = bulk_delay
        self.jobs: queue.Queue[Job | None] = queue.Queue()
        self._handlers: dict[JobKind, Callable[[Job], None]] = {
            JobKind.RECIPE: self._run_recipe, JobKind.ALL: self._run_all}
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._lock = threading.Lock()  # makes "check _stopping, then put" atomic against stop()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="insta-parser-worker", daemon=True)
        self._thread.start()

    def begin_stop(self) -> None:
        """Refuse new jobs and cut short the bulk delay / bulk pass; returns immediately."""
        with self._lock:
            if not self._stopping.is_set():
                self._stopping.set()
                self.jobs.put(None)  # wakes an idle worker

    def stop(self) -> None:
        """Finish the current job only, drop (and log) the queued ones, save caches, end the thread.
        Fits docker stop's grace period: nothing waits for the queue or the bulk delay."""
        self.begin_stop()
        if self._thread:
            self._thread.join()
            self._thread = None

    def enqueue(self, job: Job) -> bool:
        """Queue a job; False (and a log line) if the worker is shutting down."""
        with self._lock:
            if not self._stopping.is_set():
                self.jobs.put(job)
                return True
        _log_dropped(job)
        return False

    def _loop(self) -> None:
        while not self._stopping.is_set():
            job = self.jobs.get()
            if job is None or self._stopping.is_set():
                if job is not None:
                    _log_dropped(job)
                break
            try:
                self.processor.new_job()  # fresh units/foods from Mealie; translators retry after an outage
                self._handlers[job.kind](job)
            except Exception as e:  # one broken job must not stop the service
                log_error(f"✗ {job.slug or 'Durchlauf'}: Auftrag fehlgeschlagen: {e!r}")
                traceback.print_exc(file=sys.stderr)
            finally:
                self._save_caches()
        while True:  # shutting down: whatever is still queued is not run
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                break
            if job is not None:
                _log_dropped(job)
        self._save_caches()

    def _save_caches(self) -> None:
        try:
            self.processor.save_caches()
        except Exception as e:
            log_error(f"! Übersetzungs-Cache konnte nicht gespeichert werden: {e!r}")
        sys.stdout.flush()  # RecipeProcessor prints without flushing

    def _run_recipe(self, job: Job) -> None:
        slug = job.slug
        try:
            recipe = self.client.get_recipe(slug)
        except MealieError as e:
            log_error(f"✗ {slug}: Rezept konnte nicht geladen werden: {e}")
            return
        if not is_instagram(recipe):
            log(f"= {slug}: kein Instagram-Rezept, übersprungen")
            return
        result = self.processor.process(recipe, force=job.force)
        # The processor already printed the outcome line, except for this silent skip
        if result.reason is SkipReason.ALREADY_PARSED and not self.processor.options.verbose:
            log(f"= {slug}: hat bereits Zutaten/Schritte, übersprungen")

    def _run_all(self, job: Job) -> None:
        # Waiting here (not in the HTTP handler) keeps the response fast and the pass serialized
        if self.bulk_delay > 0:
            log(f"Durchlauf in {self.bulk_delay:g}s …")
            if self._stopping.wait(self.bulk_delay):
                _log_dropped(job)
                return
        # Like `run` without --force, whatever flags `serve` was started with
        recipes = (r for r in self.client.iter_recipes() if is_instagram(r))
        counts = self.processor.process_many(recipes, force=False, stop=self._stopping.is_set)
        stopped = " (abgebrochen: Dienst wird beendet)" if self._stopping.is_set() else ""
        log(f"Durchlauf ({job.source or 'alle'}): {counts[Status.UPDATED]} aktualisiert, "
            f"{counts[Status.SKIPPED]} übersprungen, {counts[Status.FAILED]} fehlgeschlagen{stopped}")


def _log_dropped(job: Job) -> None:
    what = f"Rezept {job.slug}" if job.kind is JobKind.RECIPE else "Durchlauf"
    log(f"Auftrag verworfen ({what}, {job.source or job.kind}): Dienst wird beendet")


# --------------------------------------------------------------------------
# Routes: payload -> jobs
# --------------------------------------------------------------------------


def _decode_document_data(raw: str):
    """Mealie passes document_data to Apprise as a urlencoded `:document_data=` URL param, and
    Apprise decodes it without turning `+` back into spaces, so `{"a": "b"}` arrives as
    `{"a":+"b"}`. Fall back to restoring the spaces; the fields we read (slugs) never contain `+`."""
    for candidate in (raw, raw.replace("+", " ")):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    raise BadRequest(f"document_data ist kein gültiges JSON: {raw[:200]!r}")


def webhook_jobs(body: dict) -> list[Job]:
    """Mealie notifier (Apprise json://): only recipe_created is acted on (loop guard against
    the recipe_updated our own PATCH triggers)."""
    event_type = body.get("event_type")
    if event_type != "recipe_created":
        log(f"Webhook: Event '{event_type}' ignoriert")
        return []
    document = body.get("document_data") or {}
    if isinstance(document, str):
        document = _decode_document_data(document)
    if not isinstance(document, dict):
        raise BadRequest("document_data ist kein JSON-Objekt")
    slug = document.get("recipe_slug")
    if not slug:
        # Bulk import: only a report_id; Mealie imports the recipes in the background
        log("Webhook: recipe_created ohne recipe_slug (Massenimport), Durchlauf eingereiht")
        return [Job(JobKind.ALL, force=False, source="massenimport")]
    log(f"Webhook: recipe_created für {slug}, Auftrag eingereiht")
    return [Job(JobKind.RECIPE, slug=slug, force=False, source="webhook")]


def reparse_jobs(body: dict) -> list[Job]:
    """Mealie recipe action ("Instagram neu parsen", POST): the whole recipe arrives as `content`.
    Always forced, so an already parsed recipe is re-parsed from its stored Original-Caption."""
    content = body.get("content")
    slug = content.get("slug") if isinstance(content, dict) else None
    if not slug or not isinstance(slug, str):
        raise BadRequest("content.slug fehlt")
    log(f"Rezeptaktion: Neu-Parsen für {slug}, Auftrag eingereiht")
    return [Job(JobKind.RECIPE, slug=slug, force=True, source="reparse")]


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
        """Stop accepting requests, finish the current job (queued ones are dropped), release the socket."""
        self.worker.begin_stop()  # requests still in flight get a 503 instead of a lost 202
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

    def enqueue(self, job: Job) -> bool:
        return self.worker.enqueue(job)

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

        def _reject(self, status: int, detail: str) -> None:
            log(f"{self.command} {self.path.split('?')[0]}: {detail} ({status})")
            self.close_connection = True  # the body may be unread
            self._reply(status, {"detail": detail})

        def do_GET(self) -> None:
            if self.path.split("?")[0] == "/status":
                self._reply(200, {"status": "ok"})
            else:
                self._reject(404, "Nicht gefunden")

        def do_POST(self) -> None:
            route = server.routes.get(self.path.split("?")[0])
            if route is None:
                return self._reject(404, "Nicht gefunden")
            header = self.headers.get("Content-Length")
            if header is None:
                return self._reject(411, "Content-Length fehlt")
            try:
                length = int(header)
                if length < 0:
                    raise ValueError
            except ValueError:
                return self._reject(400, "Content-Length ist ungültig")
            if length > MAX_BODY:
                return self._reject(413, "Anfrage zu groß")
            try:
                try:
                    body = json.loads(self.rfile.read(length))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    raise BadRequest("Body ist kein gültiges JSON") from e
                if not isinstance(body, dict):
                    raise BadRequest("Body ist kein JSON-Objekt")
                jobs = route(body)
            except BadRequest as e:
                return self._reject(400, str(e))
            if not all([server.enqueue(job) for job in jobs]):  # each refused job is logged
                return self._reject(503, "Dienst wird beendet")
            self._reply(202, {"queued": len(jobs)})

        def log_message(self, *args) -> None:
            pass  # own German log lines instead of the access log

    return Handler
