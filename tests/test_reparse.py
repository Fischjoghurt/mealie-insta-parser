"""HTTP-level tests for the Mealie recipe action `POST /reparse` ("Instagram neu parsen")."""

import argparse
import io
import json
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import RecipeProcessor
from mealie_insta_parser.server import ParserServer
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe
from tests.test_serve import RUN_FLAGS


def action_body(recipe):
    """Mealie's GroupRecipeActionPayload (v3.31.0): the whole recipe under `content`."""
    return {"action": {"id": "a1", "title": "Instagram neu parsen", "url": "http://insta-parser:8080/reparse",
                       "actionType": "post"},
            "content": recipe, "recipe_scale": 1.0}


class TestReparse(unittest.TestCase):
    def setUp(self):
        self.recipes = {
            "reel-pasta": instagram_recipe("reel-pasta", SAMPLE_CAPTION),
            "reel-done": parsed_recipe("reel-done"),
            "chefkoch": instagram_recipe("chefkoch", SAMPLE_CAPTION, orgURL="https://www.chefkoch.de/rezepte/1"),
        }
        self.mealie = FakeMealie(recipes=self.recipes.values(),
                                 units=[{"id": "u-g", "name": "g", "pluralName": "g", "abbreviation": "g"}])
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.log = io.StringIO()
        patcher = mock.patch("sys.stdout", self.log)
        patcher.start()
        self.addCleanup(patcher.stop)
        processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), argparse.Namespace(**RUN_FLAGS))
        self.server = ParserServer(processor, host="127.0.0.1", port=0)
        self.server.start()
        self.addCleanup(self.server.stop)

    def post(self, body=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode()
        req = urllib.request.Request(self.server.url + "/reparse", data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
                return resp.status
        except urllib.error.HTTPError as e:
            e.read()
            e.close()
            return e.code

    def reparse(self, slug):
        return self.post(action_body(self.recipes[slug]))

    def assert_no_patch_after_marker(self):
        """Reparse a recipe that does patch; jobs run in order, so everything before it is done."""
        self.assertEqual(self.reparse("reel-pasta"), 202)
        patches = self.mealie.wait_for_patches(1)
        self.assertEqual([slug for slug, _ in patches], ["reel-pasta"])

    def test_already_parsed_recipe_is_reparsed_from_original_caption(self):
        self.assertEqual(self.reparse("reel-done"), 202)
        patches = self.mealie.wait_for_patches(1)
        self.assertEqual([slug for slug, _ in patches], ["reel-done"])
        payload = patches[0][1]
        # SAMPLE_CAPTION has 6 ingredients and 3 steps; the description ("Schon geparst") has none
        self.assertEqual(len(payload["recipeIngredient"]), 6)
        self.assertEqual(len(payload["recipeInstructions"]), 3)
        captions = [n for n in payload["notes"] if n["title"] == "Original-Caption"]
        self.assertEqual(len(captions), 1)
        self.assertEqual(captions[0]["text"], SAMPLE_CAPTION)

    def test_unparsed_instagram_recipe_is_patched(self):
        self.assertEqual(self.reparse("reel-pasta"), 202)
        patches = self.mealie.wait_for_patches(1)
        self.assertEqual([slug for slug, _ in patches], ["reel-pasta"])
        self.assertEqual(len(patches[0][1]["recipeIngredient"]), 6)

    def test_non_instagram_recipe_is_not_patched(self):
        self.assertEqual(self.reparse("chefkoch"), 202)
        self.assert_no_patch_after_marker()
        self.assertIn("chefkoch", self.log.getvalue())

    def test_missing_slug_or_broken_json_is_400(self):
        recipe = dict(self.recipes["reel-pasta"])
        del recipe["slug"]
        self.assertEqual(self.post(action_body(recipe)), 400)
        self.assertEqual(self.post({"action": {}, "recipe_scale": 1}), 400)
        self.assertEqual(self.post(raw=b"{kaputt"), 400)
        time.sleep(0.1)
        self.assertEqual(self.mealie.requests, [])


if __name__ == "__main__":
    unittest.main()
