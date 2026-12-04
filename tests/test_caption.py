import unittest

from mealie_insta_parser.caption import better_name, extract_caption, parse_caption


def texts(items):
    return [i.text for i in items]


class TestHeaders(unittest.TestCase):
    def test_german_with_headers_and_emojis(self):
        cap = """Die cremigste One-Pot-Pasta 🍝 in nur 15 Minuten!

🛒 Zutaten (für 2 Personen):
• 250 g Spaghetti
• 1 Zwiebel
• 2 Knoblauchzehen
• 200 ml Sahne
• 1 Prise Salz
• Parmesan

👩‍🍳 Zubereitung:
1️⃣ Zwiebel und Knoblauch fein hacken.
2️⃣ Alles mit 500 ml Wasser in einen Topf geben und aufkochen.
3️⃣ 10 Min. köcheln lassen, dabei regelmäßig rühren.

💡 Tipp: Mit frischem Basilikum servieren.

Folgt mir für mehr Rezepte! 💛
#pasta #onepot #rezept"""
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["250 g Spaghetti", "1 Zwiebel", "2 Knoblauchzehen", "200 ml Sahne", "1 Prise Salz", "Parmesan"])
        self.assertEqual(len(r.steps), 3)
        self.assertEqual(r.steps[0].text, "Zwiebel und Knoblauch fein hacken.")
        self.assertTrue(r.steps[2].text.startswith("10 Min. köcheln"))
        self.assertEqual(r.servings, 2)
        self.assertIn("One-Pot-Pasta", r.description)
        self.assertNotIn("#", r.description)
        self.assertEqual(r.notes, [("Tipp", "Mit frischem Basilikum servieren.")])

    def test_english_with_sections(self):
        cap = """Crispy chickpea bowl 🥗

Ingredients:
For the bowl:
- 1 can chickpeas
- 1 tbsp olive oil
- 1 cup rice
For the dressing:
- 2 tbsp tahini
- juice of 1 lemon

Instructions:
Preheat the oven to 200C.
Toss chickpeas with oil and roast for 25 minutes.
Whisk the dressing and serve over rice.

Save this for later! #healthy"""
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["1 can chickpeas", "1 tbsp olive oil", "1 cup rice", "2 tbsp tahini", "juice of 1 lemon"])
        self.assertEqual(r.ingredients[0].title, "For the bowl")
        self.assertEqual(r.ingredients[3].title, "For the dressing")
        self.assertIsNone(r.ingredients[1].title)
        self.assertEqual(len(r.steps), 3)
        self.assertEqual(r.description, "Crispy chickpea bowl")

    def test_inline_header_comma_list(self):
        cap = "Schnelle Pancakes!\nZutaten: 200 g Mehl, 2 Eier, 300 ml Milch, 1 EL Zucker\nZubereitung: Alles verrühren. Pfanne erhitzen. Portionsweise ausbacken."
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["200 g Mehl", "2 Eier", "300 ml Milch", "1 EL Zucker"])
        self.assertEqual(texts(r.steps), ["Alles verrühren.", "Pfanne erhitzen.", "Portionsweise ausbacken."])

    def test_collapsed_single_line(self):
        cap = "Bester Hummus Zutaten: 1 Dose Kichererbsen • 2 EL Tahin • 1 Zitrone • 1 Knoblauchzehe Zubereitung: Alles in den Mixer geben und cremig pürieren."
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["1 Dose Kichererbsen", "2 EL Tahin", "1 Zitrone", "1 Knoblauchzehe"])
        self.assertEqual(texts(r.steps), ["Alles in den Mixer geben und cremig pürieren."])
        self.assertEqual(r.description, "Bester Hummus")


class TestRealWorld(unittest.TestCase):
    def test_usage_note_without_amount(self):
        cap = "Zutaten\n200 g Mehl\nÖl, zum Braten\nSalz, nach Geschmack\n\nZubereitung\nMehl mit Öl verrühren und braten."
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["200 g Mehl", "Öl, zum Braten", "Salz, nach Geschmack"])
        self.assertEqual(len(r.steps), 1)

    def test_unicode_line_separators(self):
        # Instagram sometimes joins list lines with U+2028 instead of "\n".
        cap = (
            "Garlic Tofu Sandwich\n\nIngredients\n\n"
            "For the Tofu:\u20281 block tofu, pressed\u20281 cup all-purpose flour\u2028Salt, to taste\n"
            "For the Sandwich:\u2028Burger buns\u2028Pickles\n\n"
            "Instructions\n\nPress the tofu and cut it into pieces.\n\n"
            "Save the cut-off tofu pieces for other recipes.\n\n"
            "Fry the tofu until golden.\n\nSave this for later!"
        )
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), [
            "1 block tofu, pressed", "1 cup all-purpose flour", "Salt, to taste", "Burger buns", "Pickles",
        ])
        self.assertEqual(r.ingredients[0].title, "For the Tofu")
        self.assertEqual(r.ingredients[3].title, "For the Sandwich")
        self.assertEqual(texts(r.steps), [
            "Press the tofu and cut it into pieces.",
            "Save the cut-off tofu pieces for other recipes.",
            "Fry the tofu until golden.",
        ])

    def test_step_between_ingredient_sections(self):
        # No "Zutaten:" header; a step line inside the first section must not
        # turn the following ingredient sections into steps.
        cap = (
            "Veganer Cheesecake\n\n"
            "Für den Boden:\n• 300 g vegane Haferkekse\n• 2 EL Backkakao\n"
            "👉 Kekse und Kakao fein mixen und in die Springform drücken.\n\n"
            "Für die Füllung:\n• 250 g vegane Mascarpone\n• 2 Päckchen Vanillezucker\n"
            "• Vegane, ungesüßte Reispops (nach Gefühl für den typischen Crunch)\n\n"
            "Für das Topping:\n• 100 ml vegane Schlagsahne\n• 10 g vegane Butter\n\n"
            "Zubereitung:\n1. Mascarpone und Vanillezucker glatt rühren.\n2. Kalt genießen!"
        )
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), [
            "300 g vegane Haferkekse", "2 EL Backkakao", "250 g vegane Mascarpone",
            "2 Päckchen Vanillezucker", "Vegane, ungesüßte Reispops (nach Gefühl für den typischen Crunch)",
            "100 ml vegane Schlagsahne", "10 g vegane Butter",
        ])
        self.assertEqual(r.ingredients[2].title, "Für die Füllung")
        self.assertEqual(r.ingredients[5].title, "Für das Topping")
        self.assertEqual(texts(r.steps), [
            "Kekse und Kakao fein mixen und in die Springform drücken.",
            "Mascarpone und Vanillezucker glatt rühren.",
            "Kalt genießen!",
        ])

    def test_comma_descriptors_and_nutrition(self):
        cap = """Rezept 60/100 - Knusprige Bowl 🥔🌱

Zutaten für 3 Portionen

Für die knusprigen Kartoffeln
* 1 kg kleine Kartoffeln (Drillinge)
* 1 TL Paprikapulver, edelsüß
* Pfeffer

Für das Kichererbsen-Topping
* 2 Dosen Kichererbsen (insg. 480 g Abtropfgewicht)
* 1 rote Paprika, klein gewürfelt
* Salz und Pfeffer

Zubereitung
1. Kartoffeln waschen und im Airfryer bei 190 °C etwa 30 Minuten backen.
2. Alles auf drei Bowls verteilen. Guten Appetit! 🌱

Nährwerte bei 3 Portionen:
Kalorien: 677 kcal
Protein: 30 g"""
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), [
            "1 kg kleine Kartoffeln (Drillinge)", "1 TL Paprikapulver, edelsüß", "Pfeffer",
            "2 Dosen Kichererbsen (insg. 480 g Abtropfgewicht)", "1 rote Paprika, klein gewürfelt", "Salz und Pfeffer",
        ])
        self.assertEqual(r.ingredients[0].title, "Für die knusprigen Kartoffeln")
        self.assertEqual(r.ingredients[3].title, "Für das Kichererbsen-Topping")
        self.assertEqual(len(r.steps), 2)
        self.assertEqual(r.notes, [("Nährwerte bei 3 Portionen", "Kalorien: 677 kcal\nProtein: 30 g")])
        self.assertEqual(r.servings, 3)

    def test_sections_collapsed_into_one_line_each(self):
        # As stored by Mealie: the line breaks inside each section are gone
        cap = """EP2: Veganes Chicken Alfredo mit krossen Austernpilzen 🍄

🍽️ Portionen: 2 | 🔥 Schwierigkeit: einfach

Für die Austernpilze
350–400 g Austernpilze in 2 großen, möglichst flachen Clustern 1 EL neutrales Öl ½ TL geräuchertes Paprikapulver ¼ TL Knoblauchpulver Salz und schwarzer Pfeffer

Für die Pasta und Soße
250 g Bandnudeln ohne Ei 1 EL vegane Butter 3 Knoblauchzehen 250 ml ungesüßte Hafersahne Ca. 300 ml Nudelwasser, nach Bedarf 1–3 EL Cashewparmesan 1–2 TL Zitronensaft Salz und schwarzer Pfeffer

Für den Cashewparmesan
40 g Cashewkerne 2 EL Hefeflocken ¼ TL Knoblauchpulver ¼ TL Salz

Zum Servieren
Etwas Cashewparmesan 1–2 EL frische Petersilie Frisch gemahlener schwarzer Pfeffer

👨🏽‍🍳 ZUBEREITUNG
1. Cashewkerne, Hefeflocken, Knoblauchpulver und Salz fein und krümelig mixen.
2. Öl in einer großen Pfanne erhitzen. Pilzcluster hineingeben und 4–6 Minuten braten."""
        r = parse_caption(cap)
        self.assertEqual([(i.text, i.title) for i in r.ingredients], [
            ("350–400 g Austernpilze in 2 großen, möglichst flachen Clustern", "Für die Austernpilze"),
            ("1 EL neutrales Öl", None),
            ("½ TL geräuchertes Paprikapulver", None),
            ("¼ TL Knoblauchpulver", None),
            ("Salz und schwarzer Pfeffer", None),
            ("250 g Bandnudeln ohne Ei", "Für die Pasta und Soße"),
            ("1 EL vegane Butter", None),
            ("3 Knoblauchzehen", None),
            ("250 ml ungesüßte Hafersahne", None),
            ("Ca. 300 ml Nudelwasser, nach Bedarf", None),
            ("1–3 EL Cashewparmesan", None),
            ("1–2 TL Zitronensaft", None),
            ("Salz und schwarzer Pfeffer", None),
            ("40 g Cashewkerne", "Für den Cashewparmesan"),
            ("2 EL Hefeflocken", None),
            ("¼ TL Knoblauchpulver", None),
            ("¼ TL Salz", None),
            ("Etwas Cashewparmesan", "Zum Servieren"),
            ("1–2 EL frische Petersilie", None),
            ("Frisch gemahlener schwarzer Pfeffer", None),
        ])
        self.assertEqual([s.text[:12] for s in r.steps], ["Cashewkerne,", "Öl in einer "])
        self.assertNotIn("Für die Austernpilze", r.description)


class TestNoHeaders(unittest.TestCase):
    def test_ingredients_detected_without_header(self):
        cap = """Mein Lieblings-Frühstück ☀️

200 g Haferflocken
400 ml Milch
1 Banane
1 TL Zimt

Haferflocken mit Milch aufkochen und 5 Minuten quellen lassen.
Banane in Scheiben schneiden und mit Zimt darüber streuen.

Speichert euch das Rezept! #breakfast"""
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["200 g Haferflocken", "400 ml Milch", "1 Banane", "1 TL Zimt"])
        self.assertEqual(len(r.steps), 2)
        self.assertEqual(r.description, "Mein Lieblings-Frühstück")

    def test_intro_with_number_not_ingredient(self):
        cap = "5 Minuten Snack, der immer geht!\n\nZutaten:\n2 Eier\n1 Avocado\n\nEier kochen, Avocado zerdrücken und alles anrichten."
        r = parse_caption(cap)
        self.assertEqual(texts(r.ingredients), ["2 Eier", "1 Avocado"])
        self.assertIn("5 Minuten Snack", r.description)

    def test_no_recipe(self):
        r = parse_caption("Was für ein schöner Tag am See! 🌊 #sommer")
        self.assertFalse(r.ok)

    def test_numbered_steps_without_header(self):
        cap = """Zutaten:
500 g Hackfleisch
1 Ei
1 Zwiebel
1. Zwiebel würfeln.
2. Alles vermengen und Bällchen formen.
3. In der Pfanne 10 Minuten braten."""
        r = parse_caption(cap)
        self.assertEqual(len(r.ingredients), 3)
        self.assertEqual(texts(r.steps), ["Zwiebel würfeln.", "Alles vermengen und Bällchen formen.", "In der Pfanne 10 Minuten braten."])


class TestMeta(unittest.TestCase):
    def test_times_and_servings(self):
        cap = "Zubereitungszeit: 15 Min\nBackzeit: 25 Minuten\nfür 4 Portionen\nZutaten:\n1 kg Kartoffeln\n2 EL Öl"
        r = parse_caption(cap)
        self.assertEqual(r.prep_time, "15 Min")
        self.assertEqual(r.perform_time, "25 Minuten")
        self.assertEqual(r.servings, 4)


class TestOgExtraction(unittest.TestCase):
    def test_strip_english_prefix(self):
        desc = '1,234 likes, 56 comments - chef.max on March 3, 2024: "Pasta night!\nZutaten:\n200 g Nudeln". '
        self.assertEqual(extract_caption(desc), "Pasta night!\nZutaten:\n200 g Nudeln")

    def test_strip_german_prefix(self):
        desc = '1.234 „Gefällt mir“-Angaben, 56 Kommentare - chef.max am 3. März 2024: „Leckere Suppe\nZutaten: 1 Kürbis“'
        self.assertEqual(extract_caption(desc), "Leckere Suppe\nZutaten: 1 Kürbis")

    def test_plain_caption_untouched(self):
        self.assertEqual(extract_caption("Einfach lecker"), "Einfach lecker")

    def test_from_title_when_description_empty(self):
        self.assertEqual(extract_caption("", 'Chef Max on Instagram: "Pizza Zutaten: 1 Teig"'), "Pizza Zutaten: 1 Teig")

    def test_better_name(self):
        self.assertEqual(better_name('Chef Max on Instagram: "…"', "Die beste Lasagne 🍝 ever!\nZutaten:\n1 Packung Platten"), "Die beste Lasagne ever")
        self.assertIsNone(better_name("Lasagne", "irrelevant"))


if __name__ == "__main__":
    unittest.main()
