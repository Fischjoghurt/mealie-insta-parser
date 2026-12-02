import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from mealie_insta_parser.ingredients import Resolver, parse_ingredient
from mealie_insta_parser.translate import Translation, TranslationUnavailable, Translator

ENGLISH = "Add the oil to the pan and stir it for 5 minutes."

# Fake LibreTranslate: /translate with source=auto, answers like the real API
DICTIONARY = {
    "2 cups shredded cabbage": ("en", "2 Tassen geriebener Kohl"),
    "1 tbsp gochujang": ("en", "1 EL Gochujang"),
    "400 g Sojaskyr": ("de", "400 g Sojaskyr"),
}


class FakeLibreTranslate(BaseHTTPRequestHandler):
    calls: list[dict] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLibreTranslate.calls.append(body)
        lang, text = DICTIONARY.get(body["q"], ("en", body["q"]))
        out = json.dumps({"translatedText": text, "detectedLanguage": {"confidence": 90, "language": lang}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class TestTranslator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeLibreTranslate)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeLibreTranslate.calls.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "t.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_translates_and_caches(self):
        t = Translator(self.url, cache_path=self.cache)
        self.assertEqual(t("2 cups shredded cabbage"), "2 Tassen geriebener Kohl")
        self.assertEqual(t("2 cups shredded cabbage"), "2 Tassen geriebener Kohl")
        self.assertEqual(len(FakeLibreTranslate.calls), 1)
        self.assertEqual(FakeLibreTranslate.calls[0]["source"], "auto")
        t.save()
        # a new instance reads the cache from disk, no request
        t2 = Translator(self.url, cache_path=self.cache)
        self.assertEqual(t2("2 cups shredded cabbage"), "2 Tassen geriebener Kohl")
        self.assertEqual(len(FakeLibreTranslate.calls), 1)

    def test_german_text_returns_none(self):
        t = Translator(self.url, cache_path=self.cache)
        self.assertIsNone(t("400 g Sojaskyr"))

    def test_unreachable_server_disables_translation(self):
        t = Translator("http://127.0.0.1:1", cache_path=self.cache, timeout=1)
        with self.assertRaises(TranslationUnavailable):
            t("1 tbsp gochujang")
        t.url = self.url  # would answer now, but the outage lasts until reset_failure()
        with self.assertRaises(TranslationUnavailable):
            t("2 cups shredded cabbage")
        self.assertEqual(FakeLibreTranslate.calls, [])
        t.reset_failure()
        self.assertEqual(t("2 cups shredded cabbage"), "2 Tassen geriebener Kohl")

    def test_api_key_sent(self):
        t = Translator(self.url, api_key="k", cache_path=self.cache)
        t("1 tbsp gochujang")
        self.assertEqual(FakeLibreTranslate.calls[0]["api_key"], "k")


class TestResolverWithTranslation(unittest.TestCase):
    FOODS = [{"id": "f-kohl", "name": "Kohl"}, {"id": "f-salz", "name": "Salz"}]

    def make(self, translations):
        created = []

        def create_food(name):
            created.append(name)
            return {"id": f"new-{name}", "name": name}

        r = Resolver([{"id": "u-tasse", "name": "Tasse", "pluralName": "Tassen"}], self.FOODS,
                     create_food=create_food, create_unit=lambda *a: {"id": "u", "name": a[0]})
        self.view = Translation(libre=translations.get).for_recipe(ENGLISH)
        return r, created

    def test_translation_matches_existing_food(self):
        r, created = self.make({"2 cups napa cabbage": "2 Tassen Chinakohl Kohl"})
        res = r.resolve(parse_ingredient("2 cups napa cabbage"), self.view)
        self.assertEqual(res["food"]["name"], "Kohl")
        self.assertEqual(res["note"], "Chinakohl")
        self.assertEqual(created, [])
        self.assertEqual(self.view.matches, [("napa cabbage", "Kohl")])

    def test_lowercase_translation(self):
        r, created = self.make({"200 g savoy cabbage": "200 g wirsing kohl"})
        res = r.resolve(parse_ingredient("200 g savoy cabbage"), self.view)
        self.assertEqual(res["food"]["name"], "Kohl")
        self.assertEqual(created, [])

    def test_translation_without_match_creates_original(self):
        # translation exists but is not a known food -> keep the original name
        r, created = self.make({"1 tbsp gochujang": "1 EL Gochujang-Paste"})
        res = r.resolve(parse_ingredient("1 tbsp gochujang"), self.view)
        self.assertEqual(res["food"]["name"], "Gochujang")
        self.assertEqual(created, ["Gochujang"])

    def test_dictionary_wins_over_translation(self):
        calls = []
        r = Resolver([], self.FOODS)
        view = Translation(libre=lambda t: calls.append(t)).for_recipe(ENGLISH)
        self.assertEqual(r.resolve(parse_ingredient("salt"), view)["food"]["name"], "Salz")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
