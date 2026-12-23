"""Tests for the recipe rebuild (`rebuild.py`) with plain dicts, no FakeMealie."""

import copy
import unittest

from mealie_insta_parser.caption import parse_caption
from mealie_insta_parser.ingredients import Resolver
from mealie_insta_parser.rebuild import (
    CAPTION_NOTE_TITLE, PARSED_NOTE_MARKER, Rebuild, SkipReason, build_patch, is_instagram, needs_parsing, rebuild_recipe,
)
from mealie_insta_parser.translate import Translation

CAPTION = "Cremige Pasta\nZutaten:\n200 g Nudeln\n1 Ei\nZubereitung:\nAlles kochen.\nfür 2 Personen"
TIP_CAPTION = "Cremige Pasta\nZutaten:\n200 g Nudeln\n1 Ei\nZubereitung:\nAlles kochen.\nTipp: Mit Salz abschmecken."
OTHER_CAPTION = "Suppe\nZutaten:\n1 Kürbis\n500 ml Brühe\nZubereitung:\nPürieren."

PLACEHOLDERS = {
    "recipeIngredient": [{"note": "Could not detect ingredients"}],
    "recipeInstructions": [{"text": "Could not detect instructions"}],
}


def recipe(description=CAPTION, notes=None, **overrides):
    r = {"slug": "reel", "name": "reel", "description": description, "notes": notes or [], **PLACEHOLDERS}
    r.update(overrides)
    return r


def parsed(notes):
    """A recipe that already has real ingredients/steps."""
    return recipe(description="Schon geparst", notes=notes,
                  recipeIngredient=[{"note": "200 g Nudeln"}], recipeInstructions=[{"text": "Kochen."}])


def caption_notes(payload):
    return [n for n in payload["notes"] if n["title"] == CAPTION_NOTE_TITLE]


class RebuildCase(unittest.TestCase):
    def setUp(self):
        self.resolver_calls = 0

    def resolver(self):
        self.resolver_calls += 1
        return None

    def rebuild(self, r, **kwargs):
        return rebuild_recipe(r, translation=Translation(), resolver=self.resolver, **kwargs)


class TestSkip(RebuildCase):
    def test_already_parsed(self):
        result = self.rebuild(parsed([{"title": CAPTION_NOTE_TITLE, "text": CAPTION}]))
        self.assertIs(result, SkipReason.ALREADY_PARSED)

    def test_no_caption(self):
        self.assertIs(self.rebuild(recipe(description="", name="")), SkipReason.NO_CAPTION)

    def test_no_ingredients(self):
        self.assertIs(self.rebuild(recipe(description="Einfach lecker")), SkipReason.NO_INGREDIENTS)

    def test_resolver_not_built_on_skip(self):
        for r in (parsed([]), recipe(description="", name=""), recipe(description="Einfach lecker")):
            self.assertIsInstance(self.rebuild(r), SkipReason)
        self.assertEqual(self.resolver_calls, 0)

    def test_force_ignores_already_parsed(self):
        result = self.rebuild(parsed([{"title": CAPTION_NOTE_TITLE, "text": CAPTION}]), force=True)
        self.assertIsInstance(result, Rebuild)
        self.assertEqual(self.resolver_calls, 1)


TIP = {"title": "Tipp (aus Caption)", "text": "Mit Salz abschmecken."}


class TestParsedNotes(RebuildCase):
    def test_parsed_notes_are_marked(self):
        result = self.rebuild(recipe(description=TIP_CAPTION))
        self.assertEqual(result.payload["notes"][0], TIP)

    def test_repeated_force_does_not_duplicate(self):
        notes = self.rebuild(recipe(description=TIP_CAPTION)).payload["notes"]
        for _ in range(3):
            notes = self.rebuild(parsed(notes), force=True).payload["notes"]
        self.assertEqual(notes, [TIP, {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION}])

    def test_marked_notes_replaced_user_notes_kept(self):
        notes = [{"title": "Eigene", "text": "Mit Parmesan"},
                 {"title": "Tipp (aus Caption)", "text": "Veralteter Tipp"},
                 {"title": PARSED_NOTE_MARKER, "text": "Alter Text ohne Titel"},
                 {"title": "Später", "text": "Nach dem Parsen ergänzt"},
                 {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION}]
        result = self.rebuild(parsed(notes), force=True)
        self.assertEqual(result.payload["notes"], [
            {"title": "Eigene", "text": "Mit Parmesan"},
            {"title": "Später", "text": "Nach dem Parsen ergänzt"},
            TIP,
            {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
        ])

    def test_unmarked_legacy_duplicate_dropped(self):
        notes = [{"title": "Tipp", "text": " Mit Salz abschmecken. "},
                 {"title": "Tipp", "text": "Mit Salz abschmecken und Pfeffer."},
                 {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION}]
        result = self.rebuild(parsed(notes), force=True)
        self.assertEqual(result.payload["notes"], [
            {"title": "Tipp", "text": "Mit Salz abschmecken und Pfeffer."},
            TIP,
            {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
        ])

    def test_note_with_marker_removed_by_user_survives(self):
        notes = [{"title": "Tipp", "text": "Mit Salz abschmecken, aber wenig."},
                 {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION}]
        result = self.rebuild(parsed(notes), force=True)
        self.assertEqual(result.payload["notes"][0], {"title": "Tipp", "text": "Mit Salz abschmecken, aber wenig."})

    def test_untitled_parsed_note(self):
        r = parse_caption(CAPTION)
        r.notes = [("", "Ohne Titel"), ("  ", "Nur Leerzeichen")]
        p = build_patch({"notes": [{"title": PARSED_NOTE_MARKER, "text": "Alt"}]}, r, "orig")
        self.assertEqual(p["notes"], [
            {"title": PARSED_NOTE_MARKER, "text": "Ohne Titel"},
            {"title": PARSED_NOTE_MARKER, "text": "Nur Leerzeichen"},
            {"title": CAPTION_NOTE_TITLE, "text": "orig"},
        ])


class TestCaptionNote(RebuildCase):
    def test_note_wins_over_description(self):
        result = self.rebuild(recipe(description=OTHER_CAPTION,
                                     notes=[{"title": CAPTION_NOTE_TITLE, "text": CAPTION}]))
        self.assertEqual([i["note"] for i in result.payload["recipeIngredient"]], ["200 g Nudeln", "1 Ei"])
        self.assertEqual(caption_notes(result.payload), [{"title": CAPTION_NOTE_TITLE, "text": CAPTION}])

    def test_last_non_empty_note_wins(self):
        notes = [{"title": CAPTION_NOTE_TITLE, "text": OTHER_CAPTION},
                 {"title": CAPTION_NOTE_TITLE, "text": CAPTION},
                 {"title": CAPTION_NOTE_TITLE, "text": ""}]
        result = self.rebuild(recipe(description="", notes=notes))
        self.assertEqual(caption_notes(result.payload), [{"title": CAPTION_NOTE_TITLE, "text": CAPTION}])

    def test_reparse_keeps_exactly_one_note(self):
        notes = [{"title": "Tipp", "text": "Heiß servieren"},
                 {"title": CAPTION_NOTE_TITLE, "text": CAPTION},
                 {"title": CAPTION_NOTE_TITLE, "text": ""}]
        result = self.rebuild(parsed(notes), force=True)
        self.assertEqual(len(caption_notes(result.payload)), 1)
        self.assertEqual(result.payload["notes"][0], {"title": "Tipp", "text": "Heiß servieren"})
        self.assertEqual(result.payload["notes"][-1]["title"], CAPTION_NOTE_TITLE)

    def test_no_caption_note(self):
        result = self.rebuild(recipe(), caption_note=False)
        self.assertEqual(caption_notes(result.payload), [])

    def test_no_caption_note_forced_without_note_creates_none(self):
        result = self.rebuild(recipe(), force=True, caption_note=False)
        self.assertEqual(caption_notes(result.payload), [])

    def test_caption_note_reparse_replaces_old_notes_with_one_new(self):
        notes = [{"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
                 {"title": "Eigene", "text": "Mit Parmesan"},
                 {"title": CAPTION_NOTE_TITLE, "text": ""}]
        result = self.rebuild(parsed(notes), force=True, caption_note=True)
        self.assertEqual(result.payload["notes"], [
            {"title": "Eigene", "text": "Mit Parmesan"},
            {"title": "Tipp (aus Caption)", "text": "Mit Salz abschmecken."},
            {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
        ])

    def test_no_caption_note_reparse_keeps_source_note_in_place(self):
        notes = [{"title": "Tipp", "text": "Heiß servieren"},
                 {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
                 {"title": "Eigene", "text": "Mit Parmesan"}]
        result = self.rebuild(parsed(notes), force=True, caption_note=False)
        self.assertEqual(result.payload["notes"], [
            {"title": "Tipp", "text": "Heiß servieren"},
            {"title": CAPTION_NOTE_TITLE, "text": TIP_CAPTION},
            {"title": "Eigene", "text": "Mit Parmesan"},
            {"title": "Tipp (aus Caption)", "text": "Mit Salz abschmecken."},
        ])

    def test_no_caption_note_reparse_keeps_only_last_non_empty_note(self):
        notes = [{"title": CAPTION_NOTE_TITLE, "text": ""},
                 {"title": CAPTION_NOTE_TITLE, "text": OTHER_CAPTION},
                 {"title": "Eigene", "text": "Mit Parmesan"},
                 {"title": CAPTION_NOTE_TITLE, "text": CAPTION},
                 {"title": CAPTION_NOTE_TITLE, "text": ""}]
        result = self.rebuild(parsed(notes), force=True, caption_note=False)
        self.assertEqual(result.payload["notes"], [
            {"title": "Eigene", "text": "Mit Parmesan"},
            {"title": CAPTION_NOTE_TITLE, "text": CAPTION},
        ])

    def test_input_not_mutated(self):
        r = parsed([{"title": CAPTION_NOTE_TITLE, "text": CAPTION}])
        before = copy.deepcopy(r)
        self.rebuild(r, force=True)
        self.assertEqual(r, before)


class TestFillOnlyEmpty(RebuildCase):
    CAPTION_WITH_TIMES = CAPTION + "\nVorbereitung: 10 Min\nKochzeit: 20 Min"

    def test_fills_empty_fields(self):
        result = self.rebuild(recipe(description=self.CAPTION_WITH_TIMES))
        self.assertEqual(result.payload["recipeServings"], 2)
        self.assertIn("recipeYield", result.payload)
        self.assertIn("prepTime", result.payload)
        self.assertIn("performTime", result.payload)

    def test_keeps_existing_fields(self):
        r = recipe(description=self.CAPTION_WITH_TIMES, recipeServings=4, recipeYield="4 Portionen",
                   prepTime="5 Min", performTime="1 Std", totalTime="2 Std")
        payload = self.rebuild(r).payload
        for key in ("recipeServings", "recipeYield", "prepTime", "performTime", "totalTime"):
            self.assertNotIn(key, payload)


class TestBilingualCaption(unittest.TestCase):
    def test_german_version_is_parsed_and_note_keeps_everything(self):
        german = "Einfache Suppe für alle\nZutaten:\n1 Kürbis\n500 ml Brühe\nZubereitung:\nDen Kürbis mit der Brühe kochen."
        english = "Easy soup for the family\nIngredients:\n1 pumpkin\n500 ml broth\nMethod:\nCook the pumpkin in the broth."
        caption = f"{english}\n-\n{german}"
        r = rebuild_recipe(recipe(caption), translation=Translation(), resolver=lambda: None)
        self.assertEqual([i["note"] for i in r.payload["recipeIngredient"]], ["1 Kürbis", "500 ml Brühe"])
        self.assertEqual(caption_notes(r.payload)[0]["text"], caption)


class TestResult(RebuildCase):
    def test_name_and_parsed(self):
        result = self.rebuild(recipe(name='Chef on Instagram: "…"'))
        self.assertEqual(result.name, "Cremige Pasta")
        self.assertEqual(result.payload["name"], "Cremige Pasta")
        self.assertEqual(result.parsed.steps[0].text, "Alles kochen.")
        self.assertFalse(result.view.translates_text)

    def test_keep_name(self):
        result = self.rebuild(recipe(name='Chef on Instagram: "…"'), keep_name=True)
        self.assertIsNone(result.name)
        self.assertNotIn("name", result.payload)

    def test_resolver_structures_ingredients(self):
        res = Resolver([{"id": "u1", "name": "Gramm", "abbreviation": "g"}], [{"id": "f1", "name": "Nudeln"}])
        result = rebuild_recipe(recipe(), translation=Translation(), resolver=lambda: res)
        first = result.payload["recipeIngredient"][0]
        self.assertEqual(first["quantity"], 200)
        self.assertEqual(first["unit"]["id"], "u1")
        self.assertEqual(first["food"]["id"], "f1")

    def test_german_recipe_skips_english_dictionary(self):
        # "Paprika" is the vegetable here, not the spice; "Pasta" stays "Pasta"
        caption = ("Pasta mit Paprika\nZutaten:\n250 g Pasta\n2 Paprika\nZubereitung:\n"
                   "Die Paprika in Streifen schneiden und mit der Pasta in die Pfanne geben.")
        created = []

        def create_food(name):
            created.append(name)
            return {"id": None, "name": name}

        res = Resolver([], [{"id": "f1", "name": "Paprikapulver"}], create_food=create_food)
        result = rebuild_recipe(recipe(description=caption), translation=Translation(), resolver=lambda: res)
        self.assertEqual(result.view.language, "de")
        foods = [i["food"]["name"] for i in result.payload["recipeIngredient"]]
        self.assertEqual(foods, ["Pasta", "Paprika"])
        self.assertEqual(created, ["Pasta", "Paprika"])


class TestHelpers(unittest.TestCase):
    def test_is_instagram(self):
        self.assertTrue(is_instagram({"orgURL": "https://www.Instagram.com/reel/x/"}))
        self.assertTrue(is_instagram({"org_url": "https://instagram.com/p/x"}))
        self.assertFalse(is_instagram({"orgURL": "https://example.com"}))

    def test_needs_parsing(self):
        self.assertTrue(needs_parsing(PLACEHOLDERS))
        self.assertTrue(needs_parsing({"recipeIngredient": [], "recipeInstructions": []}))
        self.assertFalse(needs_parsing({"recipeIngredient": [{"note": "1 Ei"}], "recipeInstructions": []}))

    def test_build_patch(self):
        r = parse_caption("Zutaten:\n1 Ei\n2 EL Mehl\nZubereitung:\nAlles verrühren.\nfür 2 Personen")
        p = build_patch({"notes": []}, r, "orig", "Neuer Name")
        self.assertEqual([i["note"] for i in p["recipeIngredient"]], ["1 Ei", "2 EL Mehl"])
        self.assertEqual(p["recipeInstructions"][0]["text"], "Alles verrühren.")
        self.assertEqual(p["name"], "Neuer Name")
        self.assertEqual(p["notes"][-1], {"title": CAPTION_NOTE_TITLE, "text": "orig"})
        self.assertEqual(p["recipeServings"], 2)


if __name__ == "__main__":
    unittest.main()
