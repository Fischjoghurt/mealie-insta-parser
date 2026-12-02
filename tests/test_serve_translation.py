"""`serve`: a translator outage counts per job; the next job tries the service again."""

import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from mealie_insta_parser.mealie import MealieClient
from mealie_insta_parser.pipeline import ProcessOptions, RecipeProcessor
from mealie_insta_parser.server import ParserServer
from tests.fake_mealie import FakeMealie, instagram_recipe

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


class FlakyService:
    """A fake translation service on port 0; `down` makes every request fail, `requests` records them."""

    def __init__(self, handler_body) -> None:
        self.down = True
        self.requests: list[tuple[bool, str]] = []  # (failed, query)
        self._lock = threading.Lock()
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, query):
                with service._lock:
                    down = service.down
                    service.requests.append((down, query))
                status, payload = handler_body(query, down)
                out = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):  # LibreTranslate
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self._answer(body["q"])

            def do_GET(self):  # MyMemory
                params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                self._answer(params["q"][0])

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> "FlakyService":
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def failed(self) -> int:
        with self._lock:
            return sum(1 for failed, _ in self.requests if failed)

    def succeeded(self) -> int:
        with self._lock:
            return sum(1 for failed, _ in self.requests if not failed)


def libretranslate_body(query, down):
    if down:
        return 503, {"error": "unavailable"}
    text = "2 EL Zauberpulver" if "zorblax" in query else f"de {query}"
    return 200, {"translatedText": text, "detectedLanguage": {"language": "en"}}


def mymemory_body(query, down):
    if down:
        return 200, {"responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY."},
                     "responseStatus": 429, "quotaFinished": True}
    return 200, {"responseData": {"translatedText": f"DE[{query}]"}, "responseStatus": 200, "quotaFinished": False}


class ServeTranslationBase(unittest.TestCase):
    options = ProcessOptions()

    def setUp(self):
        self.mealie = FakeMealie(
            recipes=[instagram_recipe("reel-en-1", ENGLISH_CAPTION), instagram_recipe("reel-en-2", ENGLISH_CAPTION)],
            foods=[{"id": "f-zauber", "name": "Zauberpulver"}],
        )
        self.mealie.start()
        self.addCleanup(self.mealie.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TRANSLATE_", "MYMEMORY_"))}
        env["XDG_CACHE_HOME"] = tmp.name
        env.update(self.start_services())
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("sys.stdout", "sys.stderr"):
            patcher = mock.patch(name, io.StringIO())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.processor = RecipeProcessor(MealieClient(self.mealie.url, "t"), self.options)
        self.configure(self.processor)
        self.server = ParserServer(self.processor, host="127.0.0.1", port=0)
        self.server.start()
        self.addCleanup(self.server.stop)

    def start_services(self) -> dict[str, str]:
        return {}

    def configure(self, processor) -> None:
        pass

    def reparse(self, slug):
        data = json.dumps({"content": {"slug": slug}}).encode()
        req = urllib.request.Request(self.server.url + "/reparse", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 202)

    def run_job(self, slug, patches_so_far):
        self.reparse(slug)
        return self.mealie.wait_for_patches(patches_so_far + 1)[-1][1]


class TestServeLibreTranslateRecovers(ServeTranslationBase):
    # without creating foods: otherwise job 1 creates the unknown food and job 2 matches it untranslated
    options = ProcessOptions(create=False)

    def start_services(self):
        self.libre = FlakyService(libretranslate_body).start()
        self.addCleanup(self.libre.stop)
        return {"TRANSLATE_URL": self.libre.url}

    def zorblax_food(self, payload):
        [item] = [i for i in payload["recipeIngredient"] if "zorblax" in json.dumps(i).lower()
                  or (i.get("food") or {}).get("name") == "Zauberpulver"]
        return item.get("food") or {}

    def test_second_job_uses_libretranslate_again(self):
        first = self.run_job("reel-en-1", 0)
        self.assertEqual(self.libre.failed(), 1)  # at most one failed request within a job
        self.assertNotEqual(self.zorblax_food(first).get("id"), "f-zauber")

        self.libre.down = False
        second = self.run_job("reel-en-2", 1)
        self.assertGreater(self.libre.succeeded(), 0)
        self.assertEqual(self.zorblax_food(second).get("id"), "f-zauber")

    def test_outage_lasting_two_jobs_costs_one_failed_request_each(self):
        self.run_job("reel-en-1", 0)
        self.run_job("reel-en-2", 1)
        self.assertEqual(self.libre.failed(), 2)


class TestServeMyMemoryRecovers(ServeTranslationBase):
    def start_services(self):
        self.mymemory = FlakyService(mymemory_body).start()
        self.addCleanup(self.mymemory.stop)
        return {"TRANSLATE_STEPS": "1"}

    def configure(self, processor):
        processor.text_translator.primary.base_url = self.mymemory.url

    @staticmethod
    def steps(payload):
        return [s["text"] for s in payload["recipeInstructions"]]

    def test_second_job_translates_steps_again(self):
        first = self.run_job("reel-en-1", 0)
        self.assertEqual(self.mymemory.failed(), 1)  # at most one failed request within a job
        self.assertEqual(self.steps(first)[0], "Preheat the oven to 200C.")

        self.mymemory.down = False
        second = self.run_job("reel-en-2", 1)
        self.assertEqual(self.steps(second)[0], "DE[Preheat the oven to 200C.]")

    def test_quota_exhausted_for_two_jobs_costs_one_request_each(self):
        self.run_job("reel-en-1", 0)
        self.run_job("reel-en-2", 1)
        self.assertEqual(self.mymemory.failed(), 2)


class TestServeLibreTranslateFallbackRecovers(ServeTranslationBase):
    """MyMemory stays at its limit; LibreTranslate as the step fallback is down in job 1, up in job 2."""

    def start_services(self):
        self.mymemory = FlakyService(mymemory_body).start()
        self.addCleanup(self.mymemory.stop)
        self.libre = FlakyService(libretranslate_body).start()
        self.addCleanup(self.libre.stop)
        return {"TRANSLATE_STEPS": "1", "TRANSLATE_URL": self.libre.url}

    def configure(self, processor):
        processor.text_translator.primary.base_url = self.mymemory.url

    def test_second_job_translates_steps_via_fallback_again(self):
        first = self.run_job("reel-en-1", 0)
        self.assertEqual(self.libre.failed(), 1)  # at most one failed request within a job
        self.assertEqual(first["recipeInstructions"][0]["text"], "Preheat the oven to 200C.")

        self.libre.down = False
        second = self.run_job("reel-en-2", 1)
        self.assertEqual(second["recipeInstructions"][0]["text"], "de Preheat the oven to 200C.")


if __name__ == "__main__":
    unittest.main()
