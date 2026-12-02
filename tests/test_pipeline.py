import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import ProcessOptions, RecipeProcessor, SkipReason, Status
from mealie_insta_parser.translate import Translation
from tests.fake_mealie import SAMPLE_CAPTION, FakeMealie, instagram_recipe, parsed_recipe
from tests.test_translation import FakeLibre, FakeMyMemory

ENGLISH_CAPTION = """Crispy chickpea bowl

Ingredients:
- 1 can chickpeas
- 1 tbsp olive oil
- 1 cup rice
- 2 tbsp frobnicated zorblax

Instructions:
Preheat the oven to 200C.
Toss chickpeas with oil and roast for 25 minutes.
Serve over rice."""


class FakeLibreTranslate(BaseHTTPRequestHandler):
    queries: list[str] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLibreTranslate.queries.append(body["q"])
        out = json.dumps({"translatedText": f"de {body['q']}", "detectedLanguage": {"language": "en"}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class TestRecipeProcessor(unittest.TestCase):
    def setUp(self):
        self.mealie = FakeMealie(recipes=[
            instagram_recipe("reel-a", SAMPLE_CAPTION),
            instagram_recipe("reel-b", SAMPLE_CAPTION),
            parsed_recipe("reel-done"),
        ])
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.client = MealieClient(self.mealie.url, "t")
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in ("TRANSLATE_URL", "TRANSLATE_STEPS"):
            os.environ.pop(key, None)

    def process(self, processor, *a, **kw):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return processor.process(*a, **kw)

    def test_updated_result(self):
        result = self.process(RecipeProcessor(self.client, ProcessOptions()), "reel-a")
        self.assertEqual((result.slug, result.status), ("reel-a", Status.UPDATED))
        self.assertEqual(result.ingredients, 6)
        self.assertEqual(result.steps, 3)
        self.assertEqual([s for s, _ in self.mealie.patches], ["reel-a"])

    def test_already_parsed_is_skipped_with_reason(self):
        result = self.process(RecipeProcessor(self.client, ProcessOptions()), "reel-done")
        self.assertEqual((result.status, result.reason), (Status.SKIPPED, SkipReason.ALREADY_PARSED))
        self.assertEqual(self.mealie.patches, [])

    def test_force_reparses_already_parsed_recipe(self):
        result = self.process(RecipeProcessor(self.client, ProcessOptions()), "reel-done", force=True)
        self.assertEqual(result.status, Status.UPDATED)

    def test_mealie_error_is_a_failed_result(self):
        self.mealie.fail("reel-a")
        result = self.process(RecipeProcessor(self.client, ProcessOptions()), "reel-a")
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn("500", result.error)
        self.assertIsNone(result.reason)

    def test_unparseable_caption_is_skipped(self):
        self.mealie.add_recipe(instagram_recipe("reel-x", "Nur ein Video ohne Rezept 🎥"))
        result = self.process(RecipeProcessor(self.client, ProcessOptions()), "reel-x")
        self.assertEqual((result.status, result.reason), (Status.SKIPPED, SkipReason.NO_INGREDIENTS))

    def test_processor_is_reusable_and_creates_foods_only_once(self):
        processor = RecipeProcessor(self.client, ProcessOptions())
        self.process(processor, "reel-a")
        self.process(processor, "reel-b")
        self.assertEqual(len(self.mealie.patches), 2)
        created = [b["name"] for p, b in self.mealie.posts if p == "/api/foods"]
        self.assertEqual(created.count("Spaghetti"), 1)
        food_ids = [{(i.get("food") or {}).get("name"): (i.get("food") or {}).get("id")
                     for i in payload["recipeIngredient"]}["Spaghetti"] for _, payload in self.mealie.patches]
        self.assertEqual(food_ids[0], food_ids[1])
        self.assertIsNotNone(food_ids[0])

    def start_libretranslate(self) -> str:
        """Fake LibreTranslate as TRANSLATE_URL, with an empty cache dir; returns that dir."""
        FakeLibreTranslate.queries = []
        server = HTTPServer(("127.0.0.1", 0), FakeLibreTranslate)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["XDG_CACHE_HOME"] = tmp.name
        os.environ["TRANSLATE_URL"] = f"http://127.0.0.1:{server.server_port}"
        return tmp.name

    def test_german_recipe_is_not_sent_to_libretranslate(self):
        self.start_libretranslate()
        self.mealie.add_recipe(instagram_recipe("reel-en", ENGLISH_CAPTION))
        processor = RecipeProcessor(self.client, ProcessOptions())

        # SAMPLE_CAPTION is German and has foods unknown to Mealie (would be matched via translation)
        self.assertEqual(self.process(processor, "reel-a").status, Status.UPDATED)
        self.assertEqual(FakeLibreTranslate.queries, [])

        # the same processor still translates English recipes
        self.assertEqual(self.process(processor, "reel-en").status, Status.UPDATED)
        self.assertTrue(FakeLibreTranslate.queries)

    def test_caches_can_be_saved_after_a_single_recipe(self):
        tmp = self.start_libretranslate()
        self.mealie.add_recipe(instagram_recipe("reel-en", ENGLISH_CAPTION))

        processor = RecipeProcessor(self.client, ProcessOptions())
        self.process(processor, "reel-en")
        processor.save_caches()

        cache = Path(tmp) / "mealie-insta-parser" / "translations.json"
        self.assertTrue(cache.exists())
        self.assertTrue(json.loads(cache.read_text(encoding="utf-8")))


OTHER_ENGLISH_CAPTION = """Simple rice bowl

Ingredients:
- 1 cup rice
- 1 tbsp olive oil

Instructions:
Cook the rice for 15 minutes.
Add the oil and serve."""


# the zorblax line matches "Zauberpulver" via translation; "rice" is unknown and must be created
MATCH_THEN_CREATE_CAPTION = """Zorblax rice

Ingredients:
- 2 tbsp frobnicated zorblax
- 1 cup rice

Instructions:
Cook the rice for 15 minutes.
Stir in the zorblax and serve."""

# only foods Mealie already knows: nothing is created
KNOWN_FOODS_CAPTION = """Magic powder shot

Ingredients:
- 1 tbsp Zauberpulver
- 2 tbsp Zauberpulver

Instructions:
Mix the powder with the water.
Drink it all at once."""


class TestProcessorWithInjectedTranslation(unittest.TestCase):
    """A `Translation` with fake adapters is passed in; no environment variables are involved."""

    def setUp(self):
        self.mealie = FakeMealie(
            recipes=[instagram_recipe("reel-en", ENGLISH_CAPTION), instagram_recipe("reel-en-2", OTHER_ENGLISH_CAPTION),
                     instagram_recipe("reel-de", SAMPLE_CAPTION)],
            foods=[{"id": "f-zauber", "name": "Zauberpulver"}],
        )
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        self.client = MealieClient(self.mealie.url, "t")
        self.mymemory = FakeMyMemory()
        self.libre = FakeLibre(answers={"2 tbsp frobnicated zorblax": "2 EL Zauberpulver"})
        self.processor = RecipeProcessor(self.client, ProcessOptions(),
                                         translation=Translation(mymemory=self.mymemory, libre=self.libre))

    def process(self, recipe, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            result = self.processor.process(recipe, **kw)
        return result, out.getvalue()

    def test_english_recipe_is_translated(self):
        result, out = self.process("reel-en")
        self.assertEqual(result.status, Status.UPDATED)
        self.assertTrue(result.translated)
        self.assertIn("übersetzt (en→de, ", out)
        self.assertIn("  übersetzt: frobnicated zorblax → Zauberpulver", out)
        payload = self.mealie.patches[-1][1]
        self.assertEqual(payload["recipeInstructions"][0]["text"], "MM[Preheat the oven to 200C.]")

    def test_german_recipe_after_english_one_uses_no_translation(self):
        self.process("reel-en")
        mm_calls, libre_calls = len(self.mymemory.calls), len(self.libre.calls)
        self.assertTrue(mm_calls and libre_calls)

        result, out = self.process("reel-de")
        self.assertEqual(result.status, Status.UPDATED)
        self.assertFalse(result.translated)
        self.assertNotIn("übersetzt", out)
        self.assertEqual((len(self.mymemory.calls), len(self.libre.calls)), (mm_calls, libre_calls))

    def test_failed_recipe_leaves_no_stale_translation_lines(self):
        # The translated food matches first, then creating the next (unknown) food fails, i.e. the
        # recipe fails between recording the match and printing it.
        self.mealie.fail_creation("/api/foods")
        failed, _ = self.process(instagram_recipe("reel-en", MATCH_THEN_CREATE_CAPTION))
        self.assertEqual(failed.status, Status.FAILED)
        self.assertIn("2 tbsp frobnicated zorblax", self.libre.calls)
        self.assertEqual(self.mealie.patches, [])

        self.mealie.add_recipe(instagram_recipe("reel-known", KNOWN_FOODS_CAPTION))
        result, out = self.process("reel-known")
        self.assertEqual(result.status, Status.UPDATED)
        self.assertNotIn("zorblax", out)

    def test_save_caches_and_usage(self):
        self.process("reel-en")
        self.processor.save_caches()
        self.assertEqual((self.mymemory.saved, self.libre.saved), (1, 1))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.processor.report_usage()
        self.assertRegex(out.getvalue(), r"^MyMemory: \d+ Zeichen in diesem Lauf \(Tageslimit ca\. 5\.000\)\n$")

    def test_new_job_resets_translation(self):
        self.processor.new_job()
        self.assertEqual((self.mymemory.resets, self.libre.resets), (1, 1))

