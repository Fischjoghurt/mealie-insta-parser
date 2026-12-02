"""HTTP-level tests for bulk imports: recipe_created without recipe_slug triggers a pass over all recipes."""

import argparse
import io
import time
import unittest
import urllib.request
import json
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import RecipeProcessor
from mealie_insta_parser.server import ParserServer
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe
from tests.test_serve import RUN_FLAGS, webhook_body


class TestBulkImport(unittest.TestCase):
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
        patcher = mock.patch("sys.stdout", self.log)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start_server(self, bulk_delay, **flags):
        processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), argparse.Namespace(**{**RUN_FLAGS, **flags}))
        server = ParserServer(processor, host="127.0.0.1", port=0, bulk_delay=bulk_delay)
        server.start()
        self.addCleanup(server.stop)
        return server

    def post_event(self, server, event_type, **document):
        req = urllib.request.Request(server.url + "/webhook", method="POST",
                                     data=json.dumps(webhook_body(event_type, **document)).encode())
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status

    def test_bulk_recipe_created_patches_all_unparsed_instagram_recipes_only(self):
        server = self.start_server(bulk_delay=0)
        self.assertEqual(self.post_event(server, "recipe_created", report_id="r-1"), 202)
        patches = self.mealie.wait_for_patches(2)
        self.assertEqual(sorted(slug for slug, _ in patches), ["reel-pasta", "reel-two"])
        # A marker job queued after the pass proves the pass is finished: no further patches
        self.assertEqual(self.post_event(server, "recipe_created", recipe_slug="reel-done"), 202)
        server.stop()
        self.assertEqual(sorted(slug for slug, _ in self.mealie.patches), ["reel-pasta", "reel-two"])

    def test_bulk_pass_ignores_serve_force_flag(self):
        # Like `run` without --force: already parsed recipes stay untouched even under `serve --force`
        server = self.start_server(bulk_delay=0, force=True)
        self.assertEqual(self.post_event(server, "recipe_created", report_id="r-1"), 202)
        self.mealie.wait_for_patches(2)
        server.stop()
        self.assertEqual(sorted(slug for slug, _ in self.mealie.patches), ["reel-pasta", "reel-two"])

    def test_bulk_delay_does_not_block_the_response_and_runs_in_the_worker(self):
        server = self.start_server(bulk_delay=0.3)
        start = time.monotonic()
        self.assertEqual(self.post_event(server, "recipe_created", report_id="r-1"), 202)
        # A single-recipe job queued behind the pass must wait for it (one worker, in order)
        self.assertEqual(self.post_event(server, "recipe_created", recipe_slug="reel-pasta"), 202)
        self.assertLess(time.monotonic() - start, 0.2)
        self.assertEqual(self.mealie.patches, [])
        patches = self.mealie.wait_for_patches(2)
        self.assertGreaterEqual(time.monotonic() - start, 0.3)
        server.stop()
        # reel-pasta was parsed by the pass; the queued single job then skips it
        self.assertEqual(sorted(slug for slug, _ in self.mealie.patches), ["reel-pasta", "reel-two"])


if __name__ == "__main__":
    unittest.main()
