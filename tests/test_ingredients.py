import unittest

from mealie_insta_parser.ingredients import Resolver, parse_ingredient, split_combined
from mealie_insta_parser.translate import Translation, translate_note

ENGLISH = "Add the oil to the pan and stir it for 5 minutes."
GERMAN = "Die Zwiebel und den Knoblauch in der Pfanne mit dem Öl anbraten."
UNCLEAR = "Pasta Paprika"

UNITS = [
    {"id": "u-g", "name": "Gramm", "abbreviation": "g"},
    {"id": "u-el", "name": "Esslöffel", "abbreviation": "EL"},
    {"id": "u-tl", "name": "Teelöffel", "abbreviation": "TL"},
    {"id": "u-dose", "name": "Dose", "pluralName": "Dosen"},
]
FOODS = [
    {"id": f"f-{n}", "name": n, "pluralName": pl, "aliases": []}
    for n, pl in [
        ("Kartoffel", "Kartoffeln"), ("Kichererbse", None), ("Paprikapulver", None), ("Rote Zwiebel", None),
        ("Salz", None), ("Pfeffer", None), ("Öl", None), ("Sahne", None), ("Petersilie", None), ("Wasser", None),
        ("Senf", None),
    ]
]


def resolver(create=True):
    created = []

    def create_food(name):
        created.append(name)
        return {"id": f"new-{name}", "name": name}

    def create_unit(name, plural, abbr):
        return {"id": f"new-{name}", "name": name}

    r = Resolver(UNITS, FOODS, create_unit if create else None, create_food if create else None)
    return r, created


def english_view():
    """English recipe without any service: food dictionary and note glossary only."""
    return Translation().for_recipe(ENGLISH)


def resolve(text, create=True, view=None):
    r, created = resolver(create)
    res = r.resolve(parse_ingredient(text), view)
    return (
        res["quantity"],
        (res["unit"] or {}).get("name"),
        (res["food"] or {}).get("name"),
        res["note"],
    ), created


class TestParseIngredient(unittest.TestCase):
    def test_quantities(self):
        self.assertEqual(parse_ingredient("¾ TL Salz").quantity, 0.75)
        self.assertEqual(parse_ingredient("1 1/2 EL Öl").quantity, 1.5)
        self.assertEqual(parse_ingredient("1½ EL Öl").quantity, 1.5)
        self.assertEqual(parse_ingredient("0,5 l Milch").quantity, 0.5)
        self.assertEqual(parse_ingredient("500ml Sahne").quantity, 500)
        self.assertEqual(parse_ingredient("eine halbe Zitrone").quantity, 0.5)
        self.assertEqual(parse_ingredient("ca. 200 g Mehl").quantity, 200)

    def test_range_goes_to_note(self):
        p = parse_ingredient("2-3 EL Öl")
        self.assertEqual(p.quantity, 2)
        self.assertEqual(p.note, "2–3")

    def test_etwas_is_not_etwa(self):
        p = parse_ingredient("etwas Zitronenabrieb (Bio-Zitrone)")
        self.assertEqual(p.food, "Zitronenabrieb")
        self.assertEqual(p.note, "etwas, Bio-Zitrone")

    def test_split_combined(self):
        self.assertEqual(split_combined("Salz und Pfeffer"), ["Salz", "Pfeffer"])
        self.assertEqual(split_combined("Salt & pepper to taste"), ["Salt to taste", "pepper to taste"])
        self.assertEqual(split_combined("1 EL Salz und Pfeffer"), ["1 EL Salz und Pfeffer"])
        self.assertEqual(split_combined("Salz und schwarzer Pfeffer"), ["Salz", "schwarzer Pfeffer"])
        self.assertEqual(split_combined("Salz und Pfeffer nach Geschmack"),
                         ["Salz nach Geschmack", "Pfeffer nach Geschmack"])


class FoodOnlyView:
    """Minimal per-recipe view: translates food lines only, notes stay as they are."""

    def __init__(self, food):
        self.food = food
        self.matches = []

    def note(self, s):
        return s

    def record_match(self, original, food_name):
        self.matches.append((original, food_name))


class TestResolver(unittest.TestCase):
    def test_german_lines(self):
        cases = {
            "1 kg kleine Kartoffeln (Drillinge)": (1, None, "Kartoffel", "kleine, Drillinge"),
            "1 TL Paprikapulver, edelsüß": (1, "Teelöffel", "Paprikapulver", "edelsüß"),
            "2 Dosen Kichererbsen (insg. 480 g Abtropfgewicht)": (2, "Dose", "Kichererbse", "insg. 480 g Abtropfgewicht"),
            "1 kleine rote Zwiebel, fein gewürfelt": (1, None, "Rote Zwiebel", "kleine, fein gewürfelt"),
            "1 TL mittelscharfer Senf": (1, "Teelöffel", "Senf", "mittelscharfer"),
            "Etwas Wasser nach Bedarf": (0, None, "Wasser", "etwas, nach Bedarf"),
        }
        for text, expected in cases.items():
            got, created = resolve(text)
            # kg is not in the test unit list -> gets created
            if text.startswith("1 kg"):
                expected = (1, "Kilogramm", "Kartoffel", "kleine, Drillinge")
            with self.subTest(text=text):
                self.assertEqual(got, expected)
                self.assertEqual(created, [])

    def test_english_maps_to_german(self):
        view = english_view()
        self.assertEqual(resolve("500ml heavy cream", view=view)[0][2], "Sahne")
        self.assertEqual(resolve("4 tbsp fresh parsley", view=view)[0], (4, "Esslöffel", "Petersilie", "frisch"))
        self.assertEqual(resolve("4 tbsp oil", view=view)[0][:3], (4, "Esslöffel", "Öl"))

    def test_chili_oil_is_not_oil(self):
        got, created = resolve("2 tbsp chili oil", view=english_view())
        self.assertEqual(got[2], "Chili-Öl")
        self.assertEqual(created, ["Chili-Öl"])

    def test_dictionary_not_used_for_german_recipe(self):
        # German "Paprika" is the vegetable; the English dictionary would turn it into the spice
        view = Translation().for_recipe(GERMAN)
        got, created = resolve("2 Paprika", view=view)
        self.assertEqual(got[2], "Paprika")
        self.assertEqual(created, ["Paprika"])
        got, created = resolve("250 g Pasta", view=view)
        self.assertEqual(got[2], "Pasta")
        self.assertEqual(created, ["Pasta"])

    def test_dictionary_only_for_english_recipes(self):
        views = {
            "unclear": Translation().for_recipe(UNCLEAR),
            "no-translate": Translation(enabled=False).for_recipe(ENGLISH),
            "no view": None,
        }
        for label, view in views.items():
            with self.subTest(view=label):
                got, created = resolve("1 tbsp olive oil", view=view)
                self.assertEqual(got[2], "Olive oil")
                self.assertEqual(created, ["Olive oil"])

    def test_dictionary_used_for_english_recipe(self):
        got, created = resolve("1 tbsp olive oil", view=english_view())
        self.assertEqual(got[2], "Olivenöl")
        self.assertEqual(created, ["Olivenöl"])
        got, created = resolve("2 paprika", view=english_view())
        self.assertEqual((got[2], created), ("Paprikapulver", []))

    def test_unknown_food_created(self):
        got, created = resolve("400 g Sojaskyr")
        self.assertEqual(got, (400, "Gramm", "Sojaskyr", ""))
        self.assertEqual(created, ["Sojaskyr"])

    def test_comma_between_adjectives_is_not_a_note(self):
        # "Vegane, ungesüßte Reispops": the comma joins two adjectives, the food is not "Vegane"
        got, created = resolve("Vegane, ungesüßte Reispops (nach Gefühl)")
        self.assertEqual(got, (0, None, "Vegane ungesüßte Reispops", "nach Gefühl"))
        self.assertEqual(created, ["Vegane ungesüßte Reispops"])
        got, _ = resolve("1 Zwiebel, große, rote")  # rest ends lowercase: stays a note
        self.assertEqual(got[2:], ("Zwiebel", "große, rote"))
        got, _ = resolve("Kartoffeln, in Würfeln")  # rest starts with no adjective: stays a note
        self.assertEqual(got[2:], ("Kartoffel", "in Würfeln"))

    def test_amount_phrase_after_food_goes_to_note(self):
        got, _ = resolve("350–400 g Austernpilze in 2 großen, möglichst flachen Clustern")
        self.assertEqual(got, (350, "Gramm", "Austernpilze", "350–400, in 2 großen, möglichst flachen Clustern"))
        got, _ = resolve("Ca. 300 ml Wasser, nach Bedarf")
        self.assertEqual(got, (300, "Milliliter", "Wasser", "nach Bedarf"))

    def test_parenthesised_prefix_becomes_note(self):
        # "(Mandel-)Kochcreme" = Mandelkochcreme or plain Kochcreme: base food, prefix in the note
        for text, expected in {
            "200 ml (Mandel-)Kochcreme": (200, "Milliliter", "Kochcreme", "Mandel"),
            "1 Dose (Kokos-)Sahne": (1, "Dose", "Sahne", "Kokos"),
        }.items():
            got, created = resolve(text)
            with self.subTest(text=text):
                self.assertEqual(got, expected)
                self.assertNotIn("MlKochcreme", created)

    def test_leading_optional_stays_in_note(self):
        # LibreTranslate turns the whole line into "Fakultatives Senf"; that must not be needed
        r = Resolver(UNITS, FOODS)
        view = FoodOnlyView(lambda text: text.replace("Optional", "Fakultatives"))
        for text, expected in {
            "Optional Senf": (0, None, "Senf", "Optional"),
            "optional: 1 TL Senf": (1, "Teelöffel", "Senf", "optional"),
            "Optional - Petersilie zum Garnieren": (0, None, "Petersilie", "Optional, zum Garnieren"),
        }.items():
            res = r.resolve(parse_ingredient(text), view)
            got = (res["quantity"], (res["unit"] or {}).get("name"), (res["food"] or {}).get("name"), res["note"])
            with self.subTest(text=text):
                self.assertEqual(got, expected)

    def test_no_create_keeps_text_in_note(self):
        got, _ = resolve("400 g Sojaskyr", create=False)
        self.assertEqual(got, (400, "Gramm", None, "Sojaskyr"))


class TestNoteTranslation(unittest.TestCase):
    def test_glossary_phrases_and_words(self):
        self.assertEqual(translate_note("to taste"), "nach Geschmack")
        self.assertEqual(translate_note("finely chopped, divided"), "fein gehackt, aufgeteilt")
        self.assertEqual(translate_note("peeled and deveined"), "geschält und entdarmt")
        self.assertEqual(translate_note("at room temperature, softened"), "zimmerwarm")

    def test_numbers_and_unknown_without_fallback(self):
        self.assertEqual(translate_note("2–3"), "2–3")
        self.assertEqual(translate_note("Drillinge"), "Drillinge")

    def test_fallback_only_for_unknown_parts(self):
        calls = []

        def fallback(text):
            calls.append(text)
            return "in Ringe geschnitten"

        self.assertEqual(translate_note("fresh, cut into rings", fallback), "frisch, in Ringe geschnitten")
        self.assertEqual(calls, ["cut into rings"])

    def test_fallback_none_keeps_original(self):
        self.assertEqual(translate_note("Bio-Zitrone", lambda t: None), "Bio-Zitrone")

    def test_resolver_applies_note_translation(self):
        r, _ = resolver()
        view = Translation().for_recipe(ENGLISH)  # glossary only, no service
        res = r.resolve(parse_ingredient("4 tbsp fresh parsley"), view)
        self.assertEqual((res["food"]["name"], res["note"]), ("Petersilie", "frisch"))
        res = r.resolve(parse_ingredient("Salz to taste"), view)
        self.assertEqual(res["note"], "nach Geschmack")

    def test_resolver_without_view_keeps_note(self):
        r, _ = resolver()
        self.assertEqual(r.resolve(parse_ingredient("Salz to taste"))["note"], "to taste")


if __name__ == "__main__":
    unittest.main()
