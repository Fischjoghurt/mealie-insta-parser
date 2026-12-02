"""HTTP-level tests for `serve`: HTTP in, requests to a fake Mealie out."""

import argparse
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import RecipeProcessor
from mealie_insta_parser.server import ParserServer
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe

RUN_FLAGS = dict(dry_run=False, force=False, keep_name=False, no_caption_note=False, no_create=False,
                 no_translate=True, no_structure=False, verbose=False)


def apprise_extra(value: str) -> str:
    """A payload extra as it arrives from Mealie v3.31.0 via Apprise json://.

    Mealie puts the extras into the notifier URL as `:key=value` query params using `urlencode`
    (spaces become `+`). Apprise reads them back with `parse_qsd(plus_to_space=False)` and then
    unquotes once more in `NotifyJSON.parse_url`, so the `+` survives where spaces were."""
    return urllib.parse.unquote(urllib.parse.unquote(urllib.parse.urlencode({"v": value})[2:]))


def webhook_body(event_type, **document):
    """Mealie's Apprise json:// payload: document_data is a JSON string, transported like the real thing."""
    return {
        "version": "1.0", "title": "Recipe Created", "message": "…", "attachments": [], "type": "info",
        "event_type": event_type, "integration_id": "default", "event_id": "e1",
        "timestamp": "2026-12-02T10:00:00", "document_data": apprise_extra(json.dumps(document)),
    }


class TestServe(unittest.TestCase):
    def setUp(self):
        self.mealie = FakeMealie(
            recipes=[
                instagram_recipe("reel-pasta", SAMPLE_CAPTION),
                instagram_recipe("reel-two", SAMPLE_CAPTION),
                parsed_recipe("reel-done"),
                instagram_recipe("chefkoch", SAMPLE_CAPTION, orgURL="https://www.chefkoch.de/rezepte/1"),
            ],
            foods=[{"id": "f-zwiebel", "name": "Zwiebel"}],
            units=[{"id": "u-g", "name": "g", "pluralName": "g", "abbreviation": "g"}],
        )
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.log = io.StringIO()
        self.errors = io.StringIO()
        for name, stream in (("sys.stdout", self.log), ("sys.stderr", self.errors)):
            patcher = mock.patch(name, stream)
            patcher.start()
            self.addCleanup(patcher.stop)
        processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), argparse.Namespace(**RUN_FLAGS))
        self.server = ParserServer(processor, host="127.0.0.1", port=0)
        self.server.start()
        self.addCleanup(self.server.stop)

    # -- helpers --------------------------------------------------------------
    def request(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.server.url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
                return resp.status
        except urllib.error.HTTPError as e:
            e.read()
            e.close()
            return e.code

    def raw_post(self, path, headers, body=b""):
        """POST with hand-made headers (urllib always sets a correct Content-Length)."""
        conn = http.client.HTTPConnection("127.0.0.1", int(self.server.url.rsplit(":", 1)[1]), timeout=5)
        try:
            conn.putrequest("POST", path, skip_accept_encoding=True)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders(body)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def post_event(self, event_type, **document):
        return self.request("POST", "/webhook", webhook_body(event_type, **document))

    def wait_for_requests(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(predicate(m, p) for m, p in self.mealie.requests):
                return
            time.sleep(0.01)
        self.fail(f"no matching request to Fake-Mealie within {timeout}s: {self.mealie.requests}")

    def assert_no_patch_after_marker(self):
        """Send a marker event that does patch; since jobs run in order, everything before it is done."""
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-two"), 202)
        patches = self.mealie.wait_for_patches(1)
        self.assertEqual([slug for slug, _ in patches], ["reel-two"])

    # -- tests ----------------------------------------------------------------
    def test_recipe_created_for_unparsed_instagram_recipe_patches_it_once(self):
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-pasta"), 202)
        patches = self.mealie.wait_for_patches(1)
        self.assertEqual([slug for slug, _ in patches], ["reel-pasta"])
        payload = patches[0][1]
        self.assertEqual(len(payload["recipeIngredient"]), 6)
        self.assertEqual(len(payload["recipeInstructions"]), 3)
        time.sleep(0.1)
        self.assertEqual(len(self.mealie.patches), 1)

    def test_recipe_created_for_non_instagram_recipe_does_not_patch(self):
        self.assertEqual(self.post_event("recipe_created", recipe_slug="chefkoch"), 202)
        self.assert_no_patch_after_marker()
        self.assertIn("chefkoch", self.log.getvalue())

    def test_recipe_created_for_already_parsed_instagram_recipe_does_not_patch(self):
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-done"), 202)
        self.wait_for_requests(lambda m, p: m == "GET" and p == "/api/recipes/reel-done")
        self.assert_no_patch_after_marker()

    def test_other_event_types_are_ignored(self):
        for event in ("recipe_updated", "recipe_deleted", "shopping_list_updated"):
            self.assertEqual(self.post_event(event, recipe_slug="reel-pasta"), 202)
        self.assert_no_patch_after_marker()
        self.assertNotIn(("GET", "/api/recipes/reel-pasta"), self.mealie.requests)

    def test_mealie_error_on_one_recipe_does_not_stop_the_worker(self):
        self.mealie.fail("reel-pasta", 500)
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-pasta"), 202)
        self.wait_for_requests(lambda m, p: p == "/api/recipes/reel-pasta")
        self.assert_no_patch_after_marker()

    def test_unexpected_exception_in_a_job_does_not_stop_the_worker(self):
        # A recipe whose ingredients are not a list makes the pipeline raise a non-Mealie error
        self.mealie.add_recipe(instagram_recipe("reel-broken", SAMPLE_CAPTION, recipeIngredient=42))
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-broken"), 202)
        self.assert_no_patch_after_marker()

    def test_foods_changed_in_mealie_between_jobs_are_picked_up(self):
        def zwiebel_id(payload):
            return next(i["food"]["id"] for i in payload["recipeIngredient"] if (i.get("food") or {}).get("name") == "Zwiebel")

        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-pasta"), 202)
        self.assertEqual(zwiebel_id(self.mealie.wait_for_patches(1)[0][1]), "f-zwiebel")
        # Food deleted and re-created in Mealie while the service keeps running
        self.mealie.replace_foods([{"id": "f-zwiebel-neu", "name": "Zwiebel"}])
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-two"), 202)
        self.assertEqual(zwiebel_id(self.mealie.wait_for_patches(2)[1][1]), "f-zwiebel-neu")

    def outcome_lines(self, stream, slug):
        """Lines about `slug` other than the 'Auftrag eingereiht' acknowledgement."""
        return [l for l in stream.getvalue().splitlines() if slug in l and "eingereiht" not in l]

    def test_each_job_outcome_is_logged_once(self):
        self.mealie.add_recipe(instagram_recipe("reel-video", "Schaut euch das Video an! #reel"))
        for slug in ("reel-video", "reel-done", "reel-pasta"):
            self.assertEqual(self.post_event("recipe_created", recipe_slug=slug), 202)
        self.mealie.wait_for_patches(1)
        self.server.stop()
        for slug in ("reel-video", "reel-done", "reel-pasta"):
            self.assertEqual(len(self.outcome_lines(self.log, slug)), 1, self.log.getvalue())

    def test_failures_are_logged_once_to_stderr(self):
        self.mealie.add_recipe(instagram_recipe("reel-broken", SAMPLE_CAPTION, recipeIngredient=42))
        self.mealie.fail("reel-pasta", 500)
        for slug in ("reel-pasta", "reel-broken"):
            self.assertEqual(self.post_event("recipe_created", recipe_slug=slug), 202)
        self.assert_no_patch_after_marker()
        self.server.stop()
        for slug in ("reel-pasta", "reel-broken"):
            self.assertEqual(self.outcome_lines(self.log, slug), [])
            self.assertEqual(len([l for l in self.outcome_lines(self.errors, slug) if l.startswith("✗")]), 1,
                             self.errors.getvalue())

    def test_webhook_answers_202_before_processing(self):
        self.mealie.fail("reel-pasta", 500)  # processing outcome must not leak into the response
        self.assertEqual(self.post_event("recipe_created", recipe_slug="reel-pasta"), 202)

    def test_status_is_200(self):
        self.assertEqual(self.request("GET", "/status"), 200)

    def test_unknown_path_is_404(self):
        self.assertEqual(self.request("GET", "/nope"), 404)
        self.assertEqual(self.request("POST", "/nope", {"event_type": "recipe_created"}), 404)

    def test_unknown_path_is_404_without_reading_the_body(self):
        # Huge announced body, nothing sent: answered at once, not after a read timeout
        status, payload = self.raw_post("/nope", {"Content-Length": str(10 * 1024 * 1024)})
        self.assertEqual((status, payload), (404, {"detail": "Nicht gefunden"}))

    def test_missing_or_invalid_content_length_is_rejected(self):
        self.assertEqual(self.raw_post("/webhook", {})[0], 411)
        for value in ("abc", "-5"):
            status, payload = self.raw_post("/webhook", {"Content-Length": value})
            self.assertEqual(status, 400, value)
            self.assertIn("Content-Length", payload["detail"])
        self.assertEqual(self.mealie.requests, [])

    def test_too_large_body_is_413(self):
        status, payload = self.raw_post("/webhook", {"Content-Length": str(1024 * 1024 + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(payload, {"detail": "Anfrage zu groß"})

    def test_error_details_are_german(self):
        self.assertEqual(self.raw_post("/webhook", {"Content-Length": "7"}, b"{kaputt"),
                         (400, {"detail": "Body ist kein gültiges JSON"}))

    def test_broken_json_is_400(self):
        self.assertEqual(self.request("POST", "/webhook", raw=b"{kaputt"), 400)
        self.assertEqual(self.request("POST", "/webhook", raw=b"[1, 2]"), 400)
        self.assertEqual(self.mealie.requests, [])

    def test_broken_document_data_is_400(self):
        body = dict(webhook_body("recipe_created"), document_data="{kaputt")
        self.assertEqual(self.request("POST", "/webhook", raw=json.dumps(body).encode()), 400)
        self.assertEqual(self.mealie.requests, [])



class TestServeCommand(unittest.TestCase):
    """`python3 -m mealie_insta_parser serve` as a real process."""

    def test_serve_command_handles_a_webhook_and_stops_on_sigterm(self):
        mealie = FakeMealie(recipes=[instagram_recipe("reel-pasta", SAMPLE_CAPTION)])
        mealie.start()
        self.addCleanup(mealie.stop)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TRANSLATE_", "MEALIE_"))}
        env.update(MEALIE_URL=mealie.url, MEALIE_TOKEN="t", PYTHONUNBUFFERED="1")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.Popen(
            [sys.executable, "-m", "mealie_insta_parser", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urllib.request.urlopen(url + "/status", timeout=1) as resp:
                        self.assertEqual(resp.status, 200)
                        break
                except OSError:
                    if time.monotonic() > deadline or proc.poll() is not None:
                        raise
                    time.sleep(0.05)
            req = urllib.request.Request(url + "/webhook", method="POST",
                                         data=json.dumps(webhook_body("recipe_created", recipe_slug="reel-pasta")).encode())
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 202)
            mealie.wait_for_patches(1, timeout=10)
        finally:
            proc.terminate()
            out, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("reel-pasta", out)


if __name__ == "__main__":
    unittest.main()
