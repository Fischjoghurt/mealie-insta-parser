import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from mealie_insta_parser.translate import (
    MyMemoryTranslator, Translation, TranslationUnavailable, _chunks, detect_language,
)

ENGLISH = "Add the oil to the pan and stir it for 5 minutes."


class FakeMyMemory(BaseHTTPRequestHandler):
    requests: list[dict] = []
    quota_left = 10_000

    def do_GET(self):
        params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        FakeMyMemory.requests.append(params)
        q = params["q"]
        if FakeMyMemory.quota_left < len(q):
            body = {"responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY."},
                    "responseStatus": 429, "quotaFinished": True}
        else:
            FakeMyMemory.quota_left -= len(q)
            body = {"responseData": {"translatedText": f"DE[{q}] &amp; ok", "match": 0.85},
                    "responseStatus": 200, "quotaFinished": False}
        out = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeMyMemory)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeMyMemory.requests.clear()
        FakeMyMemory.quota_left = 10_000
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "mm.json"

    def tearDown(self):
        self.tmp.cleanup()

    def mm(self, **kw):
        return MyMemoryTranslator(base_url=self.url, cache_path=self.cache, **kw)


class TestMyMemory(Base):
    def test_translate_unescapes_and_counts(self):
        t = self.mm()
        self.assertEqual(t("Add the oil."), "DE[Add the oil.] & ok")
        self.assertEqual(FakeMyMemory.requests[0]["langpair"], "en|de")
        self.assertNotIn("de", FakeMyMemory.requests[0])
        self.assertEqual(t.chars_sent, len("Add the oil."))

    def test_email_is_sent(self):
        self.mm(email="me@example.org")("Stir.")
        self.assertEqual(FakeMyMemory.requests[0]["de"], "me@example.org")

    def test_daily_limit_depends_on_email(self):
        self.assertEqual(self.mm().daily_limit, 5_000)
        self.assertEqual(self.mm(email="me@example.org").daily_limit, 50_000)

    def test_cache(self):
        t = self.mm()
        t("Stir well.")
        t("Stir well.")
        self.assertEqual(len(FakeMyMemory.requests), 1)
        t.save()
        self.mm()("Stir well.")
        self.assertEqual(len(FakeMyMemory.requests), 1)

    def test_long_text_is_chunked(self):
        text = " ".join(f"Sentence number {i} is about cooking the onions slowly." for i in range(20))
        t = self.mm()
        t(text)
        self.assertGreater(len(FakeMyMemory.requests), 1)
        self.assertTrue(all(len(r["q"].encode()) <= 500 for r in FakeMyMemory.requests))
        self.assertEqual(" ".join(r["q"] for r in FakeMyMemory.requests), text)

    def test_quota_raises_and_stops(self):
        FakeMyMemory.quota_left = 5
        t = self.mm()
        with self.assertRaises(TranslationUnavailable):
            t("Add the oil and butter.")
        with self.assertRaises(TranslationUnavailable):
            t("Something else.")
        self.assertEqual(len(FakeMyMemory.requests), 1)  # no further requests after the quota hit

    def text(self, translation, text):
        with contextlib.redirect_stderr(io.StringIO()):
            return translation.for_recipe(ENGLISH).text(text)

    def test_fallback_to_libretranslate(self):
        FakeMyMemory.quota_left = 0
        libre = lambda text: f"LT[{text}]"  # noqa: E731
        self.assertEqual(self.text(Translation(mymemory=self.mm(), libre=libre), "Stir."), "LT[Stir.]")

    def test_no_fallback_keeps_original(self):
        FakeMyMemory.quota_left = 0
        self.assertEqual(self.text(Translation(mymemory=self.mm()), "Stir."), "Stir.")


class TestChunks(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(_chunks("Kurz."), ["Kurz."])

    def test_single_huge_sentence(self):
        text = ", ".join(["onions and garlic"] * 60)
        pieces = _chunks(text)
        self.assertTrue(all(len(p.encode()) <= 480 for p in pieces))
        self.assertGreater(len(pieces), 1)

    def test_umlauts_count_as_two_bytes(self):
        text = "ä" * 300  # 600 bytes, no spaces
        self.assertTrue(all(len(p.encode()) <= 480 for p in _chunks(text)))


class TestDetectLanguage(unittest.TestCase):
    def test_english(self):
        self.assertEqual(detect_language("First, on low heat add the oil & butter. Stir it for 5 minutes."), "en")

    def test_german(self):
        self.assertEqual(detect_language("Die Zwiebeln in einer Pfanne mit etwas Öl anbraten und dann alles mischen."), "de")

    def test_unclear(self):
        self.assertIsNone(detect_language("Pasta 🍝"))


if __name__ == "__main__":
    unittest.main()
