"""Optional LibreTranslate client (self-hosted), with a small on-disk cache.

Only used for ingredient lines whose food is neither in Mealie nor in the built-in dictionary.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def default_cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "mealie-insta-parser" / "translations.json"


class Translator:
    """Translates text to `target` via LibreTranslate. Returns None if the text already is in `target`."""

    def __init__(self, url: str, target: str = "de", api_key: str | None = None,
                 cache_path: Path | None = None, timeout: float = 15) -> None:
        self.url = url.rstrip("/")
        self.target = target
        self.api_key = api_key
        self.timeout = timeout
        self.cache_path = cache_path if cache_path is not None else default_cache_path()
        self._cache: dict[str, str | None] = self._load()
        self._dirty = False
        self._failed = False  # stop asking after the server failed once, until reset_failure()

    def _load(self) -> dict[str, str | None]:
        try:
            return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def reset_failure(self) -> None:
        """Ask the server again after an outage; the cache is kept."""
        self._failed = False

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1), encoding="utf-8")
            self._dirty = False
        except OSError as e:
            print(f"Übersetzungs-Cache nicht gespeichert: {e}", file=sys.stderr)

    def __call__(self, text: str) -> str | None:
        key = f"{self.target}:{text.strip().lower()}"
        if key in self._cache:
            return self._cache[key]
        if self._failed:
            return None
        body = {"q": text, "source": "auto", "target": self.target, "format": "text"}
        if self.api_key:
            body["api_key"] = self.api_key
        req = urllib.request.Request(
            f"{self.url}/translate", data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "User-Agent": "mealie-insta-parser/0.1"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
        except (urllib.error.URLError, OSError, ValueError) as e:
            print(f"LibreTranslate nicht erreichbar ({self.url}): {e}. Übersetzung bis zum nächsten Auftrag bzw. Lauf aus.",
                  file=sys.stderr)
            self._failed = True
            return None

        detected = (data.get("detectedLanguage") or {}).get("language")
        result = data.get("translatedText")
        if detected == self.target or not result or result.strip().lower() == text.strip().lower():
            result = None  # already German (e.g. "Sojaskyr") -> nothing to translate
        self._cache[key] = result
        self._dirty = True
        return result


# --------------------------------------------------------------------------
# MyMemory (better sentence quality, daily quota) for steps, name, description
# --------------------------------------------------------------------------

MYMEMORY_URL = "https://api.mymemory.translated.net"
MAX_BYTES = 480  # API limit is 500 bytes per request; keep a margin


class TranslationUnavailable(RuntimeError):
    """Quota exhausted or service unreachable; caller should fall back."""


def _chunks(text: str, limit: int = MAX_BYTES) -> list[str]:
    """Split text into pieces of at most `limit` UTF-8 bytes, preferring sentence boundaries."""
    import re
    if len(text.encode()) <= limit:
        return [text]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    pieces: list[str] = []
    for s in sentences:
        while len(s.encode()) > limit:  # one very long sentence: cut at a comma or space
            cut = s[:limit]
            while len(cut.encode()) > limit:
                cut = cut[:-10]
            pos = max(cut.rfind(", "), cut.rfind(" "))
            pos = pos if pos > 0 else len(cut)
            pieces.append(s[:pos].strip())
            s = s[pos:].strip(" ,")
        if pieces and len((pieces[-1] + " " + s).encode()) <= limit:
            pieces[-1] = pieces[-1] + " " + s
        else:
            pieces.append(s)
    return [p for p in pieces if p]


class MyMemoryTranslator:
    """MyMemory /get. 5,000 chars/day anonymously, 50,000 with an email (`de` parameter)."""

    def __init__(self, email: str | None = None, source: str = "en", target: str = "de",
                 base_url: str = MYMEMORY_URL, cache_path: Path | None = None, timeout: float = 20) -> None:
        self.email = email
        self.source = source
        self.target = target
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.chars_sent = 0
        self.cache_path = cache_path if cache_path is not None else default_cache_path().with_name("mymemory.json")
        try:
            self._cache: dict[str, str] = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache = {}
        self._dirty = False
        self._unavailable: str | None = None  # set after the first failure, until reset_failure()

    def reset_failure(self) -> None:
        """Ask MyMemory again after a quota/network failure; the cache is kept."""
        self._unavailable = None

    def save(self) -> None:
        if self._dirty:
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1), encoding="utf-8")
                self._dirty = False
            except OSError as e:
                print(f"MyMemory-Cache nicht gespeichert: {e}", file=sys.stderr)

    def _get(self, q: str) -> str:
        import html
        import urllib.parse
        params = {"q": q, "langpair": f"{self.source}|{self.target}"}
        if self.email:
            params["de"] = self.email
        req = urllib.request.Request(f"{self.base_url}/get?{urllib.parse.urlencode(params)}",
                                     headers={"User-Agent": "mealie-insta-parser/0.1", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise TranslationUnavailable(f"HTTP {e.code}") from e
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TranslationUnavailable(str(e)) from e
        text = (data.get("responseData") or {}).get("translatedText") or ""
        status = str(data.get("responseStatus"))
        if data.get("quotaFinished") or status == "429" or "MYMEMORY WARNING" in text.upper():
            raise TranslationUnavailable("Tageslimit erreicht")
        if status != "200" or not text:
            raise TranslationUnavailable(f"Antwort {status}: {data.get('responseDetails') or text[:100]}")
        self.chars_sent += len(q)
        return html.unescape(text)

    def __call__(self, text: str) -> str:
        """Translate; raises TranslationUnavailable on quota/network problems."""
        text = text.strip()
        if not text:
            return text
        key = f"{self.source}|{self.target}:{text}"
        if key in self._cache:
            return self._cache[key]
        if self._unavailable:
            raise TranslationUnavailable(self._unavailable)
        try:
            result = " ".join(self._get(chunk) for chunk in _chunks(text))
        except TranslationUnavailable as e:
            self._unavailable = str(e)
            raise
        self._cache[key] = result
        self._dirty = True
        return result


class TextTranslator:
    """MyMemory first, LibreTranslate as fallback. Returns the original text if nothing works."""

    def __init__(self, primary: MyMemoryTranslator | None, fallback: "Translator | None" = None) -> None:
        self.primary = primary
        self.fallback = fallback
        self.warned = False
        self.used_fallback = 0

    def __call__(self, text: str) -> str:
        if not text or not text.strip():
            return text
        if self.primary:
            try:
                return self.primary(text)
            except TranslationUnavailable as e:
                if not self.warned:
                    target = "LibreTranslate" if self.fallback else "Originaltext"
                    print(f"MyMemory nicht verfügbar ({e}), weiter mit {target}.", file=sys.stderr)
                    self.warned = True
        if self.fallback:
            result = self.fallback(text)
            if result:
                self.used_fallback += 1
                return result
        return text

    def reset_failure(self) -> None:
        """Retry both services (and warn again) after an outage; caches are kept."""
        self.warned = False
        for t in (self.primary, self.fallback):
            if t:
                t.reset_failure()

    def save(self) -> None:
        for t in (self.primary, self.fallback):
            if t:
                t.save()


# --------------------------------------------------------------------------
# Language detection (local, no API quota): count frequent function words
# --------------------------------------------------------------------------

_EN_WORDS = {"the", "and", "with", "add", "until", "of", "to", "in", "for", "your", "it", "on", "into",
             "minutes", "then", "a", "is", "this", "or", "over", "heat", "cook", "mix", "stir", "bake"}
_DE_WORDS = {"und", "der", "die", "das", "mit", "für", "bis", "minuten", "den", "zu", "auf", "dann",
             "ein", "eine", "im", "in", "ist", "oder", "von", "dem", "etwas", "geben", "lassen", "alles"}


def detect_language(text: str) -> str | None:
    """'en', 'de' or None if unclear."""
    import re
    words = re.findall(r"[a-zäöüß]+", text.lower())
    en = sum(w in _EN_WORDS for w in words)
    de = sum(w in _DE_WORDS for w in words)
    if en + de < 3:
        return None
    if en >= 2 * de:
        return "en"
    if de >= 2 * en:
        return "de"
    return None


def translate_recipe(parsed, new_name: str | None, translate) -> str | None:
    """Translate steps, step/ingredient section titles, description and notes in place.
    Returns the translated name (or None if there was no new name)."""
    for step in parsed.steps:
        step.text = translate(step.text)
        if step.title:
            step.title = translate(step.title)
    titles: dict[str, str] = {}
    for ing in parsed.ingredients:
        if ing.title:
            titles.setdefault(ing.title, translate(ing.title))
            ing.title = titles[ing.title]
    if parsed.description:
        parsed.description = translate(parsed.description)
    parsed.notes = [(translate(t) if t else t, translate(x)) for t, x in parsed.notes]
    return translate(new_name) if new_name else None
