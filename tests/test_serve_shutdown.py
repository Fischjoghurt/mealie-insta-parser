"""Shutdown of `serve` (docker stop: SIGTERM, then 10 s grace): finish only the current job."""

import argparse
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import RecipeProcessor
from mealie_insta_parser.server import Job, JobKind, ParserServer
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe
from tests.test_serve import RUN_FLAGS, webhook_body


class TestShutdown(unittest.TestCase):
    def setUp(self):
        self.mealie = FakeMealie(recipes=[instagram_recipe("reel-pasta", SAMPLE_CAPTION),
                                          instagram_recipe("reel-two", SAMPLE_CAPTION)])
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.log = io.StringIO()
        patcher = mock.patch("sys.stdout", self.log)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start_server(self, bulk_delay=0):
        processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), argparse.Namespace(**RUN_FLAGS))
        server = ParserServer(processor, host="127.0.0.1", port=0, bulk_delay=bulk_delay)
        server.start()
        self.addCleanup(server.stop)
        return server

    def post_event(self, server, **document):
        req = urllib.request.Request(server.url + "/webhook", method="POST",
                                     data=json.dumps(webhook_body("recipe_created", **document)).encode())
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status

    def wait_for_request(self, method, path, timeout=5.0):
        deadline = time.monotonic() + timeout
        while (method, path) not in self.mealie.requests:
            if time.monotonic() > deadline:
                self.fail(f"{method} {path} not requested: {self.mealie.requests}")
            time.sleep(0.01)

    def test_stop_interrupts_bulk_delay_and_drops_queued_jobs(self):
        server = self.start_server(bulk_delay=30)
        self.assertEqual(self.post_event(server, report_id="r-1"), 202)
        self.assertEqual(self.post_event(server, recipe_slug="reel-pasta"), 202)
        start = time.monotonic()
        server.stop()
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.mealie.patches, [])
        self.assertIn("reel-pasta", self.log.getvalue())
        self.assertIn("verworfen", self.log.getvalue())

    def test_stop_finishes_the_current_job_only(self):
        self.mealie.slow("reel-pasta", 0.5)
        server = self.start_server()
        self.assertEqual(self.post_event(server, recipe_slug="reel-pasta"), 202)
        self.assertEqual(self.post_event(server, recipe_slug="reel-two"), 202)
        self.wait_for_request("GET", "/api/recipes/reel-pasta")
        server.stop()
        self.assertEqual([slug for slug, _ in self.mealie.patches], ["reel-pasta"])
        self.assertNotIn(("GET", "/api/recipes/reel-two"), self.mealie.requests)

    def test_job_enqueued_after_stop_began_is_dropped_with_a_log_line(self):
        self.mealie.slow("reel-pasta", 0.5)
        server = self.start_server()
        self.assertEqual(self.post_event(server, recipe_slug="reel-pasta"), 202)
        self.wait_for_request("GET", "/api/recipes/reel-pasta")
        stopper = threading.Thread(target=server.stop)
        stopper.start()
        time.sleep(0.1)  # stop has begun, the current job is still running
        self.assertFalse(server.enqueue(Job(JobKind.RECIPE, slug="reel-two", source="test")))
        stopper.join()
        self.assertEqual([slug for slug, _ in self.mealie.patches], ["reel-pasta"])
        self.assertIn("reel-two", self.log.getvalue())


class TestServeCommandShutdown(unittest.TestCase):
    def test_double_sigterm_finishes_current_job_without_traceback_and_port_comes_from_env(self):
        mealie = FakeMealie(recipes=[instagram_recipe("reel-pasta", SAMPLE_CAPTION)])
        mealie.start()
        self.addCleanup(mealie.stop)
        mealie.slow("reel-pasta", 1.0)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TRANSLATE_", "MEALIE_"))}
        env.update(MEALIE_URL=mealie.url, MEALIE_TOKEN="t", PYTHONUNBUFFERED="1", PORT=str(port))
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.Popen([sys.executable, "-m", "mealie_insta_parser", "serve", "--host", "127.0.0.1"],
                                cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urllib.request.urlopen(url + "/status", timeout=1) as resp:
                        break
                except OSError:
                    if time.monotonic() > deadline or proc.poll() is not None:
                        raise
                    time.sleep(0.05)
            req = urllib.request.Request(url + "/webhook", method="POST",
                                         data=json.dumps(webhook_body("recipe_created", recipe_slug="reel-pasta")).encode())
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 202)
            deadline = time.monotonic() + 5
            while ("GET", "/api/recipes/reel-pasta") not in mealie.requests:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.2)
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.assertEqual(proc.returncode, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual([slug for slug, _ in mealie.patches], ["reel-pasta"])


if __name__ == "__main__":
    unittest.main()
