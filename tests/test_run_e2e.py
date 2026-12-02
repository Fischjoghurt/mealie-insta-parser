import contextlib
import io
import os
import unittest
from unittest import mock

from mealie_insta_parser.cli import main
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe


def run_cli(*argv):
    """Run the CLI, capturing output; env changes from .env loading are rolled back."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TestRunAgainstFakeMealie(unittest.TestCase):
    def setUp(self):
        self.mealie = FakeMealie(
            recipes=[
                instagram_recipe("reel-pasta", SAMPLE_CAPTION),
                parsed_recipe("reel-done"),
                instagram_recipe("chefkoch", SAMPLE_CAPTION, orgURL="https://www.chefkoch.de/rezepte/1"),
            ],
            foods=[{"id": "f-zwiebel", "name": "Zwiebel"}],
            units=[{"id": "u-g", "name": "g", "pluralName": "g", "abbreviation": "g"}],
        )
        self.mealie.start()
        self.addCleanup(self.mealie.stop)

    def run_cli(self, *extra):
        return run_cli("run", "--url", self.mealie.url, "--token", "t", "--no-translate", *extra)

    def test_patches_only_the_unparsed_instagram_recipe(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual([slug for slug, _ in self.mealie.patches], ["reel-pasta"])
        payload = self.mealie.patches[0][1]
        foods = [(i.get("food") or {}).get("name") for i in payload["recipeIngredient"]]
        self.assertIn("Zwiebel", foods)
        self.assertEqual(len(payload["recipeInstructions"]), 3)
        self.assertIn("Original-Caption", [n["title"] for n in payload["notes"]])
        self.assertIn("✓ reel-pasta: 6 Zutaten, 3 Schritte", out)
        self.assertIn("1 aktualisiert, 1 übersprungen, 0 fehlgeschlagen", out)

    def test_patch_is_applied_to_the_fake_recipe(self):
        self.run_cli()
        notes = [n["title"] for n in self.mealie.recipe("reel-pasta")["notes"]]
        self.assertEqual(notes.count("Original-Caption"), 1)

    def test_unknown_foods_are_created(self):
        self.run_cli()
        created = [body["name"] for path, body in self.mealie.posts if path == "/api/foods"]
        self.assertIn("Spaghetti", created)
        self.assertNotIn("Zwiebel", created)

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_cli("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.mealie.patches, [])
        self.assertEqual(self.mealie.posts, [])
        self.assertIn("~ reel-pasta", out)
        self.assertIn("1 würden aktualisiert", out)

    def test_server_error_on_one_recipe_counts_as_failed(self):
        self.mealie.fail("reel-pasta", status=500)
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("✗ reel-pasta", err)
        self.assertIn("0 aktualisiert, 1 übersprungen, 1 fehlgeschlagen", out)

    def test_force_reparse_uses_stored_caption_without_duplicating_it(self):
        self.run_cli()
        code, out, _ = self.run_cli("--slug", "reel-pasta", "--force")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.mealie.patches), 2)
        notes = [n["title"] for n in self.mealie.patches[1][1]["notes"]]
        self.assertEqual(notes.count("Original-Caption"), 1)
