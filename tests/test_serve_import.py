"""`POST /import`: Mealie's import hook (RECIPE_IMPORT_HOOK_URL) waits for the outcome."""

import io
import json
import unittest
import urllib.error
import urllib.request
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import ProcessOptions, RecipeProcessor
from mealie_insta_parser.server import ParserServer
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe

OPTIONS = ProcessOptions(translate=False)
REEL = "https://www.instagram.com/reel/abc/"


class ImportServerCase(unittest.TestCase):
    """Fake Mealie + running server; holds no tests itself."""
    import_timeout = 5.0

    def setUp(self):
        self.mealie = FakeMealie(
            recipes=[
                instagram_recipe("reel-pasta", SAMPLE_CAPTION),
                instagram_recipe("reel-empty", "Lecker! #food #reels"),
                parsed_recipe("reel-done"),
                instagram_recipe("chefkoch", SAMPLE_CAPTION, orgURL="https://www.chefkoch.de/rezepte/1"),
            ],
            foods=[{"id": "f-zwiebel", "name": "Zwiebel"}],
            units=[{"id": "u-g", "name": "g", "pluralName": "g", "abbreviation": "g"}],
        )
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.log = io.StringIO()
        for name in ("sys.stdout", "sys.stderr"):
            patcher = mock.patch(name, self.log)
            patcher.start()
            self.addCleanup(patcher.stop)
        processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), OPTIONS)
        self.server = ParserServer(processor, host="127.0.0.1", port=0, import_timeout=self.import_timeout)
        self.server.start()
        self.addCleanup(self.server.stop)

    def post_import(self, body) -> tuple[int, dict]:
        req = urllib.request.Request(self.server.url + "/import", data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())


class TestImport(ImportServerCase):
    def test_instagram_recipe_is_patched_before_the_answer(self):
        status, body = self.post_import({"slug": "reel-pasta", "orgURL": REEL})
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "updated", "message": "6 Zutaten, 3 Schritte"})
        self.assertEqual([slug for slug, _ in self.mealie.patches], ["reel-pasta"])

    def test_other_sites_are_skipped_without_asking_mealie(self):
        status, body = self.post_import({"slug": "chefkoch", "orgURL": "https://www.chefkoch.de/rezepte/1"})
        self.assertEqual((status, body["status"]), (200, "skipped"))
        self.assertEqual(self.mealie.requests, [])

    def test_without_org_url_the_recipe_decides(self):
        status, body = self.post_import({"slug": "chefkoch"})
        self.assertEqual((status, body["status"]), (200, "skipped"))
        self.assertEqual(self.mealie.patches, [])

    def test_already_parsed_recipe_is_skipped(self):
        status, body = self.post_import({"slug": "reel-done", "orgURL": REEL})
        self.assertEqual((status, body["status"]), (200, "skipped"))
        self.assertEqual(self.mealie.patches, [])

    def test_caption_without_ingredients_is_reported_as_failed(self):
        status, body = self.post_import({"slug": "reel-empty", "orgURL": REEL})
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "failed", "message": "keine Zutaten erkannt, nicht verändert"})
        self.assertEqual(self.mealie.patches, [])

    def test_mealie_error_is_reported_as_failed(self):
        self.mealie.fail("reel-pasta", status=500)
        status, body = self.post_import({"slug": "reel-pasta", "orgURL": REEL})
        self.assertEqual((status, body["status"]), (200, "failed"))
        self.assertIn("500", body["message"])

    def test_missing_slug_is_a_bad_request(self):
        status, body = self.post_import({"orgURL": REEL})
        self.assertEqual(status, 400)
        self.assertEqual(body, {"detail": "slug fehlt"})

    def test_shutting_down_answers_503_failed(self):
        self.server.worker.begin_stop()
        status, body = self.post_import({"slug": "reel-pasta", "orgURL": REEL})
        self.assertEqual((status, body["status"]), (503, "failed"))


class TestImportTimeout(ImportServerCase):
    import_timeout = 0.2

    def test_slow_job_answers_failed_and_keeps_running(self):
        self.mealie.slow("reel-pasta", 0.5)
        status, body = self.post_import({"slug": "reel-pasta", "orgURL": REEL})
        self.assertEqual((status, body["status"]), (200, "failed"))
        self.assertIn("nicht fertig", body["message"])
        self.assertEqual([slug for slug, _ in self.mealie.wait_for_patches(1)], ["reel-pasta"])


if __name__ == "__main__":
    unittest.main()
