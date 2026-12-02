"""`Translation` and its per-recipe view `RecipeTranslation`, tested with fake adapters."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mealie_insta_parser.caption import parse_caption
from mealie_insta_parser.translate import MyMemoryTranslator, Translation, TranslationUnavailable, Translator

ENGLISH = "Add the oil to the pan and stir it for 5 minutes."
GERMAN = "Die Zwiebeln in einer Pfanne mit etwas Öl anbraten und dann alles mischen."


class FakeMyMemory:
    """Adapter fake: `down` raises like the real one (quota/network), else wraps the text."""

    def __init__(self, down=False, email=None):
        self.down = down
        self.email = email
        self.chars_sent = 0
        self.daily_limit = 50_000 if email else 5_000
        self.calls = []
        self.resets = 0
        self.saved = 0

    def __call__(self, text):
        self.calls.append(text)
        if self.down:
            raise TranslationUnavailable("Tageslimit erreicht")
        self.chars_sent += len(text)
        return f"MM[{text}]"

    def reset_failure(self):
        self.resets += 1

    def save(self):
        self.saved += 1


class FakeLibre:
    """Adapter fake: `answers` maps text -> translation (None = already German); `down` raises."""

    url = "http://libre.invalid"

    def __init__(self, answers=None, down=False):
        self.answers = answers
        self.down = down
        self.calls = []
        self.resets = 0
        self.saved = 0

    def __call__(self, text):
        self.calls.append(text)
        if self.down:
            raise TranslationUnavailable("Connection refused")
        if self.answers is None:
            return f"LT[{text}]"
        return self.answers.get(text)

    def reset_failure(self):
        self.resets += 1

    def save(self):
        self.saved += 1


def quiet(fn, *a, **kw):
    """Run fn, return (result, stderr)."""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        return fn(*a, **kw), err.getvalue()


class TestLanguageDecision(unittest.TestCase):
    def test_language_of_the_caption(self):
        t = Translation()
        self.assertEqual(t.for_recipe(ENGLISH).language, "en")
        self.assertEqual(t.for_recipe(GERMAN).language, "de")
        self.assertIsNone(t.for_recipe("Pasta 🍝").language)

    def test_german_and_unclear_recipes_translate_nothing(self):
        mm, libre = FakeMyMemory(), FakeLibre()
        t = Translation(mymemory=mm, libre=libre)
        for caption in (GERMAN, "Pasta 🍝"):
            view = t.for_recipe(caption)
            with self.subTest(caption=caption):
                self.assertEqual(view.text("Stir."), "Stir.")
                self.assertEqual(view.note("finely chopped"), "finely chopped")
                self.assertIsNone(view.food("1 can chickpeas"))
        self.assertEqual((mm.calls, libre.calls), ([], []))

    def test_english_recipe_uses_both_services(self):
        mm, libre = FakeMyMemory(), FakeLibre()
        view = Translation(mymemory=mm, libre=libre).for_recipe(ENGLISH)
        self.assertEqual(view.text("Stir."), "MM[Stir.]")
        self.assertEqual(view.food("1 can chickpeas"), "LT[1 can chickpeas]")
        self.assertEqual(view.note("finely chopped, cut into rings"), "fein gehackt, LT[cut into rings]")

    def test_text_needs_mymemory(self):
        # without TRANSLATE_STEPS (no MyMemory) steps stay as they are; LibreTranslate is for foods/notes only
        libre = FakeLibre()
        view = Translation(libre=libre).for_recipe(ENGLISH)
        self.assertEqual(view.text("Stir."), "Stir.")
        self.assertEqual(libre.calls, [])
        self.assertFalse(view.translates_text)

    def test_note_glossary_works_without_any_service(self):
        view = Translation().for_recipe(ENGLISH)
        self.assertEqual(view.note("to taste"), "nach Geschmack")
        self.assertIsNone(view.food("1 can chickpeas"))

    def test_disabled_translation_does_nothing(self):
        mm, libre = FakeMyMemory(), FakeLibre()
        view = Translation(mymemory=mm, libre=libre, enabled=False).for_recipe(ENGLISH)
        self.assertEqual(view.note("to taste"), "to taste")
        self.assertEqual(view.text("Stir."), "Stir.")
        self.assertIsNone(view.food("1 can chickpeas"))


class TestTextFallbackChain(unittest.TestCase):
    def test_mymemory_down_falls_back_to_libretranslate_and_warns_once(self):
        view = Translation(mymemory=FakeMyMemory(down=True), libre=FakeLibre()).for_recipe(ENGLISH)
        (a, b), err = quiet(lambda: (view.text("Stir."), view.text("Bake.")))
        self.assertEqual((a, b), ("LT[Stir.]", "LT[Bake.]"))
        self.assertEqual(err.count("MyMemory nicht verfügbar"), 1)
        self.assertIn("weiter mit LibreTranslate", err)

    def test_libretranslate_none_keeps_original(self):
        view = Translation(mymemory=FakeMyMemory(down=True), libre=FakeLibre(answers={})).for_recipe(ENGLISH)
        result, _ = quiet(view.text, "Stir.")
        self.assertEqual(result, "Stir.")

    def test_both_down_keeps_original_and_warns_once_each(self):
        view = Translation(mymemory=FakeMyMemory(down=True), libre=FakeLibre(down=True)).for_recipe(ENGLISH)
        (a, b), err = quiet(lambda: (view.text("Stir."), view.text("Bake.")))
        self.assertEqual((a, b), ("Stir.", "Bake."))
        self.assertEqual(err.count("MyMemory nicht verfügbar"), 1)
        self.assertEqual(err.count("LibreTranslate nicht erreichbar"), 1)

    def test_mymemory_down_without_libretranslate(self):
        view = Translation(mymemory=FakeMyMemory(down=True)).for_recipe(ENGLISH)
        result, err = quiet(view.text, "Stir.")
        self.assertEqual(result, "Stir.")
        self.assertIn("weiter mit Originaltext", err)

    def test_warning_once_per_outage_across_recipes_until_new_job(self):
        t = Translation(mymemory=FakeMyMemory(down=True), libre=FakeLibre())
        _, err = quiet(lambda: (t.for_recipe(ENGLISH).text("A."), t.for_recipe(ENGLISH).text("B.")))
        self.assertEqual(err.count("MyMemory nicht verfügbar"), 1)
        t.new_job()
        _, err = quiet(t.for_recipe(ENGLISH).text, "C.")
        self.assertEqual(err.count("MyMemory nicht verfügbar"), 1)

    def test_food_and_note_never_raise(self):
        view = Translation(libre=FakeLibre(down=True)).for_recipe(ENGLISH)
        (food, note), err = quiet(lambda: (view.food("1 can chickpeas"), view.note("cut into rings")))
        self.assertIsNone(food)
        self.assertEqual(note, "cut into rings")
        self.assertEqual(err.count("LibreTranslate nicht erreichbar"), 1)


class TestPerRecipeView(unittest.TestCase):
    def test_chars_sent_counts_only_this_recipe(self):
        t = Translation(mymemory=FakeMyMemory())
        first = t.for_recipe(ENGLISH)
        first.text("Stir.")
        second = t.for_recipe(ENGLISH)
        second.text("Bake it.")
        self.assertEqual((first.chars_sent, second.chars_sent), (5, 8))

    def test_matches_belong_to_the_view(self):
        t = Translation(libre=FakeLibre())
        first = t.for_recipe(ENGLISH)
        first.record_match("chickpeas", "Kichererbse")
        self.assertEqual(first.matches, [("chickpeas", "Kichererbse")])
        self.assertEqual(t.for_recipe(ENGLISH).matches, [])

    def test_apply_translates_text_parts_not_ingredients(self):
        parsed = parse_caption("""Creamy pasta

Ingredients:
For the sauce:
- 200 ml cream

Instructions:
Heat the cream.
Add the pasta.

Tip: Use fresh pasta.""")
        view = Translation(mymemory=FakeMyMemory()).for_recipe(ENGLISH)
        self.assertEqual(view.apply(parsed, "Creamy pasta"), "MM[Creamy pasta]")
        self.assertEqual([s.text for s in parsed.steps], ["MM[Heat the cream.]", "MM[Add the pasta.]"])
        self.assertEqual(parsed.description, "MM[Creamy pasta]")
        self.assertEqual(parsed.ingredients[0].title, "MM[For the sauce]")
        self.assertEqual(parsed.ingredients[0].text, "200 ml cream")  # ingredients go through the resolver
        self.assertEqual(parsed.notes, [("MM[Tip]", "MM[Use fresh pasta.]")])

    def test_apply_on_german_recipe_changes_nothing(self):
        parsed = parse_caption("Nudeln\n\nZutaten:\n- 200 g Nudeln\n\nZubereitung:\nNudeln kochen.")
        view = Translation(mymemory=FakeMyMemory()).for_recipe(GERMAN)
        self.assertEqual(view.apply(parsed, "Nudeln"), "Nudeln")
        self.assertEqual(parsed.steps[0].text, "Nudeln kochen.")


class TestLifecycle(unittest.TestCase):
    def test_new_job_resets_both_adapters(self):
        mm, libre = FakeMyMemory(), FakeLibre()
        Translation(mymemory=mm, libre=libre).new_job()
        self.assertEqual((mm.resets, libre.resets), (1, 1))

    def test_usage(self):
        self.assertIsNone(Translation(libre=FakeLibre()).usage())
        mm = FakeMyMemory()
        t = Translation(mymemory=mm)
        self.assertIsNone(t.usage())  # nothing sent yet
        t.for_recipe(ENGLISH).text("Stir.")
        self.assertEqual(t.usage(), (5, 5_000))
        mm.daily_limit = 50_000
        self.assertEqual(t.usage(), (5, 50_000))


class TestCachesSavedInEveryWiring(unittest.TestCase):
    """Real adapters with cache files: every configured adapter's cache is written by save()."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def libre(self):
        t = Translator("http://127.0.0.1:1", cache_path=self.dir / "translations.json")
        t.cache.set("de:chickpeas", "Kichererbsen")  # as if answered by the server
        return t

    def mymemory(self):
        t = MyMemoryTranslator(base_url="http://127.0.0.1:1", cache_path=self.dir / "mymemory.json")
        t.cache.set("en|de:Stir.", "Rühren.")
        return t

    def saved(self, name):
        path = self.dir / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def test_only_libretranslate(self):
        Translation(libre=self.libre()).save()
        self.assertEqual(self.saved("translations.json"), {"de:chickpeas": "Kichererbsen"})

    def test_only_mymemory(self):
        Translation(mymemory=self.mymemory()).save()
        self.assertEqual(self.saved("mymemory.json"), {"en|de:Stir.": "Rühren."})

    def test_both(self):
        Translation(mymemory=self.mymemory(), libre=self.libre()).save()
        self.assertEqual(self.saved("translations.json"), {"de:chickpeas": "Kichererbsen"})
        self.assertEqual(self.saved("mymemory.json"), {"en|de:Stir.": "Rühren."})


class TestExistingCacheFilesStayReadable(unittest.TestCase):
    """Cache files written by earlier versions (same names, same keys) answer without a request."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_libretranslate_cache(self):
        (self.dir / "translations.json").write_text(
            json.dumps({"de:1 can chickpeas": "1 Dose Kichererbsen", "de:400 g sojaskyr": None}), encoding="utf-8")
        t = Translator("http://127.0.0.1:1", cache_path=self.dir / "translations.json", timeout=1)
        self.assertEqual(t("1 can Chickpeas "), "1 Dose Kichererbsen")  # key: stripped, lowercased
        self.assertIsNone(t("400 g Sojaskyr"))  # cached "already German"

    def test_mymemory_cache(self):
        (self.dir / "mymemory.json").write_text(json.dumps({"en|de:Stir well.": "Gut rühren."}), encoding="utf-8")
        t = MyMemoryTranslator(base_url="http://127.0.0.1:1", cache_path=self.dir / "mymemory.json", timeout=1)
        self.assertEqual(t(" Stir well. "), "Gut rühren.")
        self.assertEqual(t.chars_sent, 0)

    def test_default_file_names(self):
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.dir)}):  # never the user's ~/.cache
            libre = Translator("http://x", cache_path=None)
            mymemory = MyMemoryTranslator()
        self.assertEqual(libre.cache.path, self.dir / "mealie-insta-parser" / "translations.json")
        self.assertEqual(mymemory.cache.path, self.dir / "mealie-insta-parser" / "mymemory.json")


if __name__ == "__main__":
    unittest.main()
