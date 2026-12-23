"""Translation of English recipes into German.

`Translation` (one per `RecipeProcessor`) owns the two services, their caches and outages:
LibreTranslate (self-hosted, `TRANSLATE_URL`) and MyMemory (`TRANSLATE_STEPS=1`).
`Translation.for_recipe(caption)` detects the caption's language and returns a `RecipeTranslation`,
the per-recipe view the pipeline and the Resolver use: steps/name/description/section titles/tips
(`text`, MyMemory -> LibreTranslate -> original), food lines (`food`, LibreTranslate) and ingredient
notes (`note`, glossary -> LibreTranslate). For German or unclear recipes the view does nothing.

Error contract: the adapters (`Translator`, `MyMemoryTranslator`) raise `TranslationUnavailable` on an
outage and keep raising until `reset_failure()`; `None` from LibreTranslate only means "already in the
target language". `Translation` and `RecipeTranslation` never raise; they warn once per outage.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .caption import ParsedRecipe


def default_cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "mealie-insta-parser" / "translations.json"


class TranslationUnavailable(RuntimeError):
    """Quota exhausted or service unreachable; caller should fall back."""


class Cache:
    """A JSON file of translations (key -> text, or None for "nothing to translate"), written on save()."""

    def __init__(self, path: Path, label: str) -> None:
        self.path = path
        self.label = label  # for the error message, e.g. "Übersetzungs-Cache"
        try:
            self._data: dict[str, str | None] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._data = {}
        self._dirty = False

    def __contains__(self, key: str) -> bool:
        return key in self._data

    def __getitem__(self, key: str) -> str | None:
        return self._data[key]

    def set(self, key: str, value: str | None) -> None:
        self._data[key] = value
        self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
            self._dirty = False
        except OSError as e:
            print(f"{self.label} nicht gespeichert: {e}", file=sys.stderr)


class _Adapter:
    """What both adapters share: a cache and an outage that lasts until `reset_failure()`."""

    cache: Cache
    _unavailable: str | None = None  # set after the first failure, until reset_failure()

    def reset_failure(self) -> None:
        """Ask the service again after an outage; the cache is kept."""
        self._unavailable = None

    def save(self) -> None:
        self.cache.save()


class Translator(_Adapter):
    """LibreTranslate adapter: translates text to `target`. Returns None if the text already is in
    `target`; raises TranslationUnavailable when the server fails (and from then on, until reset_failure())."""

    def __init__(self, url: str, target: str = "de", api_key: str | None = None,
                 cache_path: Path | None = None, timeout: float = 15) -> None:
        self.url = url.rstrip("/")
        self.target = target
        self.api_key = api_key
        self.timeout = timeout
        self.cache = Cache(cache_path if cache_path is not None else default_cache_path(), "Übersetzungs-Cache")

    def __call__(self, text: str) -> str | None:
        key = f"{self.target}:{text.strip().lower()}"
        if key in self.cache:
            return self.cache[key]
        if self._unavailable:
            raise TranslationUnavailable(self._unavailable)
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
            self._unavailable = str(e)
            raise TranslationUnavailable(self._unavailable) from e

        detected = (data.get("detectedLanguage") or {}).get("language")
        result = data.get("translatedText")
        if detected == self.target or not result or result.strip().lower() == text.strip().lower():
            result = None  # already German (e.g. "Sojaskyr") -> nothing to translate
        self.cache.set(key, result)
        return result


# --------------------------------------------------------------------------
# MyMemory (better sentence quality, daily quota) for steps, name, description
# --------------------------------------------------------------------------

MYMEMORY_URL = "https://api.mymemory.translated.net"
MAX_BYTES = 480  # API limit is 500 bytes per request; keep a margin


def _chunks(text: str, limit: int = MAX_BYTES) -> list[str]:
    """Split text into pieces of at most `limit` UTF-8 bytes, preferring sentence boundaries."""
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


class MyMemoryTranslator(_Adapter):
    """MyMemory /get adapter. 5,000 chars/day anonymously, 50,000 with an email (`de` parameter).
    Raises TranslationUnavailable on quota/network problems (and from then on, until reset_failure())."""

    def __init__(self, email: str | None = None, source: str = "en", target: str = "de",
                 base_url: str = MYMEMORY_URL, cache_path: Path | None = None, timeout: float = 20) -> None:
        self.email = email
        self.source = source
        self.target = target
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.chars_sent = 0
        self.cache = Cache(cache_path if cache_path is not None else default_cache_path().with_name("mymemory.json"),
                           "MyMemory-Cache")

    @property
    def daily_limit(self) -> int:
        """Approximate characters per day: 5,000 anonymously, 50,000 with an email."""
        return 50_000 if self.email else 5_000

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
        if key in self.cache:
            return self.cache[key]
        if self._unavailable:
            raise TranslationUnavailable(self._unavailable)
        try:
            result = " ".join(self._get(chunk) for chunk in _chunks(text))
        except TranslationUnavailable as e:
            self._unavailable = str(e)
            raise
        self.cache.set(key, result)
        return result


# --------------------------------------------------------------------------
# Language detection (local, no API quota): count frequent function words
# --------------------------------------------------------------------------

_EN_WORDS = {"the", "and", "with", "add", "until", "of", "to", "in", "for", "your", "it", "on", "into",
             "minutes", "then", "a", "is", "this", "or", "over", "heat", "cook", "mix", "stir", "bake"}
_DE_WORDS = {"und", "der", "die", "das", "mit", "für", "bis", "minuten", "den", "zu", "auf", "dann",
             "ein", "eine", "im", "in", "ist", "oder", "von", "dem", "etwas", "geben", "lassen", "alles"}


def language_counts(text: str) -> tuple[int, int]:
    """Number of (English, German) function words in `text`."""
    words = re.findall(r"[a-zäöüß]+", text.lower())
    return sum(w in _EN_WORDS for w in words), sum(w in _DE_WORDS for w in words)


def detect_language(text: str) -> str | None:
    """'en', 'de' or None if unclear."""
    en, de = language_counts(text)
    if en + de < 3:
        return None
    if en >= 2 * de:
        return "en"
    if de >= 2 * en:
        return "de"
    return None


# --------------------------------------------------------------------------
# Ingredient notes: English -> German (glossary first, translator only for the rest)
# --------------------------------------------------------------------------

# Common English ingredient names -> German Mealie food names, for English recipes only
# (RecipeTranslation.dictionary_food). Never for German ones: there "Paprika" is the vegetable,
# not "Paprikapulver", and "Pasta" stays "Pasta" (map it with an alias in Mealie).
EN_DE_FOODS = {
    "oil": "Öl", "olive oil": "Olivenöl", "vegetable oil": "Pflanzenöl", "sunflower oil": "Sonnenblumenöl",
    "sesame oil": "Sesamöl", "chili oil": "Chili-Öl", "coconut oil": "Kokosöl", "butter": "Butter",
    "salt": "Salz", "pepper": "Pfeffer", "black pepper": "Pfeffer", "sugar": "Zucker",
    "brown sugar": "Brauner Zucker", "powdered sugar": "Puderzucker", "icing sugar": "Puderzucker",
    "honey": "Honig", "maple syrup": "Ahornsirup", "flour": "Mehl", "all-purpose flour": "Mehl",
    "baking powder": "Backpulver", "baking soda": "Natron", "yeast": "Hefe", "egg": "Ei",
    "milk": "Milch", "cream": "Sahne", "heavy cream": "Sahne", "whipping cream": "Sahne",
    "sour cream": "Saure Sahne", "cream cheese": "Frischkäse", "yogurt": "Joghurt", "yoghurt": "Joghurt",
    "greek yogurt": "Griechischer Joghurt", "cheese": "Käse", "parmesan": "Parmesan",
    "mozzarella": "Mozzarella", "feta": "Feta", "onion": "Zwiebel", "red onion": "Rote Zwiebel",
    "spring onion": "Frühlingszwiebel", "green onion": "Frühlingszwiebel", "shallot": "Schalotte",
    "garlic": "Knoblauch", "garlic clove": "Knoblauchzehe", "garlic powder": "Knoblauchpulver",
    "onion powder": "Zwiebelpulver", "paprika": "Paprikapulver", "smoked paprika": "Geräuchertes Paprikapulver",
    "chili flakes": "Chiliflocken", "red pepper flakes": "Chiliflocken", "cumin": "Kreuzkümmel",
    "cinnamon": "Zimt", "nutmeg": "Muskatnuss", "oregano": "Oregano", "thyme": "Thymian",
    "rosemary": "Rosmarin", "basil": "Basilikum", "parsley": "Petersilie", "cilantro": "Koriander",
    "coriander": "Koriander", "dill": "Dill", "chives": "Schnittlauch", "mint": "Minze",
    "tomato": "Tomate", "cherry tomato": "Kirschtomate", "tomato paste": "Tomatenmark",
    "canned tomatoes": "Dosentomaten", "potato": "Kartoffel", "sweet potato": "Süßkartoffel",
    "carrot": "Karotte", "bell pepper": "Paprika", "zucchini": "Zucchini", "cucumber": "Gurke",
    "spinach": "Spinat", "broccoli": "Brokkoli", "mushroom": "Champignon", "lemon": "Zitrone",
    "lemon juice": "Zitronensaft", "lime": "Limette", "lime juice": "Limettensaft",
    "avocado": "Avocado", "banana": "Banane", "apple": "Apfel", "rice": "Reis", "pasta": "Nudeln",
    "spaghetti": "Spaghetti", "noodles": "Nudeln", "oats": "Haferflocken", "rolled oats": "Haferflocken",
    "chickpeas": "Kichererbse", "chickpea": "Kichererbse", "beans": "Bohnen", "lentils": "Linsen",
    "chicken breast": "Hähnchenbrust", "chicken": "Hähnchen", "ground beef": "Rinderhackfleisch",
    "minced meat": "Hackfleisch", "bacon": "Speck", "water": "Wasser", "soy sauce": "Sojasauce",
    "vinegar": "Essig", "mustard": "Senf", "ketchup": "Ketchup", "mayonnaise": "Mayonnaise",
    "broth": "Brühe", "stock": "Brühe", "vegetable broth": "Gemüsebrühe", "chicken broth": "Hühnerbrühe",
    "vanilla extract": "Vanilleextrakt", "cocoa powder": "Kakaopulver", "chocolate": "Schokolade",
    "dark chocolate": "Zartbitterschokolade", "nuts": "Nüsse", "walnuts": "Walnüsse", "almonds": "Mandeln",
    "peanut butter": "Erdnussbutter", "tofu": "Tofu", "ginger": "Ingwer", "breadcrumbs": "Paniermehl",
    "chicken stock": "Hühnerbrühe", "vegetable stock": "Gemüsebrühe", "beef stock": "Rinderbrühe",
    "beef broth": "Rinderbrühe", "celery": "Staudensellerie", "scallion": "Frühlingszwiebel",
    "rice vinegar": "Reisessig", "apple cider vinegar": "Apfelessig", "balsamic vinegar": "Balsamico",
    "cabbage": "Weißkohl", "red cabbage": "Rotkohl", "ground pork": "Schweinehackfleisch",
    "sesame seeds": "Sesam", "sesame": "Sesam", "fish sauce": "Fischsauce", "oyster sauce": "Austernsauce",
    "cornstarch": "Speisestärke", "corn starch": "Speisestärke", "leek": "Lauch", "eggplant": "Aubergine",
    "aubergine": "Aubergine", "pumpkin": "Kürbis", "corn": "Mais", "peas": "Erbsen", "kidney beans": "Kidneybohnen",
    "black beans": "Schwarze Bohnen", "coconut milk": "Kokosmilch", "lemon zest": "Zitronenabrieb",
    "salmon": "Lachs", "shrimp": "Garnelen", "prawns": "Garnelen", "tuna": "Thunfisch", "ham": "Schinken",
    "jalapeno": "Jalapeño", "cherry tomatoes": "Kirschtomate", "sweet corn": "Mais", "sriracha": "Sriracha",
}


NOTE_GLOSSARY = {
    # phrases
    "to taste": "nach Geschmack", "plus more to taste": "plus mehr nach Geschmack",
    "plus more for serving": "plus etwas mehr zum Servieren", "plus more for garnish": "plus etwas mehr zum Garnieren",
    "for garnish": "zum Garnieren", "to garnish": "zum Garnieren", "for serving": "zum Servieren",
    "to serve": "zum Servieren", "for frying": "zum Braten", "for greasing": "zum Einfetten",
    "for dusting": "zum Bestäuben", "as needed": "nach Bedarf", "if needed": "bei Bedarf", "or more": "oder mehr",
    "room temperature": "zimmerwarm", "at room temperature": "zimmerwarm",
    "drained and rinsed": "abgetropft und abgespült", "peeled and deveined": "geschält und entdarmt",
    "juice and zest": "Saft und Abrieb", "zest and juice": "Abrieb und Saft",
    "cut into cubes": "in Würfel geschnitten", "cut into pieces": "in Stücke geschnitten",
    "cut into strips": "in Streifen geschnitten", "cut into wedges": "in Spalten geschnitten",
    "cut into bite-sized pieces": "in mundgerechte Stücke geschnitten", "bite-sized pieces": "mundgerechte Stücke",
    "stems removed": "ohne Stiele", "seeds removed": "ohne Kerne", "skin on": "mit Haut", "skin-on": "mit Haut",
    "bone-in": "mit Knochen", "store-bought": "gekauft", "loosely packed": "locker gefüllt",
    "firmly packed": "festgedrückt", "lightly packed": "locker gefüllt", "any kind": "beliebige Sorte",
    "of choice": "nach Wahl", "of your choice": "nach Wahl",
    # single words (also used word by word: "finely grated" -> "fein gerieben")
    "fresh": "frisch", "chopped": "gehackt", "minced": "fein gehackt", "diced": "gewürfelt", "cubed": "gewürfelt",
    "sliced": "in Scheiben", "melted": "geschmolzen", "softened": "zimmerwarm", "optional": "optional",
    "divided": "aufgeteilt", "drained": "abgetropft", "rinsed": "abgespült", "packed": "festgedrückt",
    "shredded": "geraspelt", "grated": "gerieben", "ground": "gemahlen", "juiced": "ausgepresst",
    "zested": "abgerieben", "peeled": "geschält", "deveined": "entdarmt", "seeded": "entkernt",
    "deseeded": "entkernt", "pitted": "entsteint", "cored": "entkernt", "halved": "halbiert",
    "quartered": "geviertelt", "crushed": "zerdrückt", "smashed": "angedrückt", "mashed": "zerstampft",
    "cooked": "gekocht", "uncooked": "ungekocht", "raw": "roh", "frozen": "tiefgekühlt", "thawed": "aufgetaut",
    "dried": "getrocknet", "toasted": "geröstet", "roasted": "geröstet", "boneless": "ohne Knochen",
    "skinless": "ohne Haut", "large": "groß", "small": "klein", "medium": "mittelgroß", "ripe": "reif",
    "heaping": "gehäuft", "heaped": "gehäuft", "level": "gestrichen", "warm": "warm", "cold": "kalt",
    "chilled": "gekühlt", "beaten": "verquirlt", "whisked": "verquirlt", "sifted": "gesiebt",
    "unsalted": "ungesalzen", "salted": "gesalzen", "unsweetened": "ungesüßt", "sweetened": "gesüßt",
    "plain": "natur", "trimmed": "geputzt", "washed": "gewaschen", "soaked": "eingeweicht",
    "homemade": "selbstgemacht", "about": "etwa", "approximately": "ungefähr", "roughly": "grob",
    "finely": "fein", "coarsely": "grob", "thinly": "dünn", "thickly": "dick", "lightly": "leicht",
    "freshly": "frisch", "well": "gut", "and": "und", "or": "oder", "extra": "extra", "more": "mehr",
    "hot": "heiß", "boiling": "kochend", "lukewarm": "lauwarm", "whole": "ganz", "fine": "fein",
    "thick": "dick", "thin": "dünn", "big": "groß", "little": "klein", "leftover": "übrig",
    "organic": "Bio", "smoked": "geräuchert", "sweet": "süß", "spicy": "scharf", "mild": "mild",
}


def translate_note(note: str, fallback: Callable[[str], str | None] | None = None) -> str:
    """Translate an English ingredient note part by part ("finely chopped, divided" -> "fein gehackt, aufgeteilt")."""
    if not note:
        return note
    out = []
    for part in [p.strip() for p in note.split(",")]:
        key = part.lower().strip(" .")
        if not re.search(r"[A-Za-z]", key):  # "2–3", "480 g"
            out.append(part)
        elif key in NOTE_GLOSSARY:
            out.append(NOTE_GLOSSARY[key])
        elif all(w in NOTE_GLOSSARY for w in key.split()):
            out.append(" ".join(NOTE_GLOSSARY[w] for w in key.split()))
        else:
            translated = fallback(part) if fallback else None
            out.append(translated or part)  # None: already German or translator unavailable
    return ", ".join(dict.fromkeys(p for p in out if p))  # drop duplicates, keep order


# --------------------------------------------------------------------------
# Translation (one per processor) and its per-recipe view
# --------------------------------------------------------------------------

def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "ja", "on")


class Translation:
    """The translation services (MyMemory, LibreTranslate) with their caches and outages; one per
    processor. `enabled=False` (`--no-translate`) turns everything off, including the note glossary.
    Never raises; an outage is warned about once and lasts until `new_job()`."""

    def __init__(self, mymemory: MyMemoryTranslator | None = None, libre: Translator | None = None,
                 *, enabled: bool = True) -> None:
        self.mymemory = mymemory
        self.libre = libre
        self.enabled = enabled
        self._warned: set[str] = set()  # services already warned about in this outage

    @classmethod
    def from_env(cls, enabled: bool = True) -> "Translation":
        """LibreTranslate if TRANSLATE_URL is set; MyMemory if TRANSLATE_STEPS is on; nothing if not
        `enabled` (`--no-translate`)."""
        if not enabled:
            return cls(enabled=False)
        target = os.environ.get("TRANSLATE_TARGET", "de")
        url = os.environ.get("TRANSLATE_URL")
        libre = Translator(url, target=target, api_key=os.environ.get("TRANSLATE_API_KEY") or None) if url else None
        mymemory = (MyMemoryTranslator(email=os.environ.get("MYMEMORY_EMAIL") or None, target=target)
                    if _env_flag("TRANSLATE_STEPS") else None)
        return cls(mymemory, libre)

    def for_recipe(self, caption: str) -> "RecipeTranslation":
        """The view for one recipe; the only place that decides by language what gets translated."""
        return RecipeTranslation(self, detect_language(caption))

    def _adapters(self) -> list[_Adapter]:
        return [a for a in (self.mymemory, self.libre) if a]

    def new_job(self) -> None:
        """Ask both services again after an outage (and warn again); caches are kept."""
        self._warned.clear()
        for adapter in self._adapters():
            adapter.reset_failure()

    def save(self) -> None:
        """Persist every configured cache; cheap if nothing changed."""
        for adapter in self._adapters():
            adapter.save()

    def usage(self) -> tuple[int, int] | None:
        """(characters sent to MyMemory, approximate daily limit), or None if nothing was sent."""
        if not self.mymemory or not self.mymemory.chars_sent:
            return None
        return self.mymemory.chars_sent, self.mymemory.daily_limit

    # -- calls for the views (never raise) ------------------------------------
    def text(self, s: str) -> tuple[str | None, int]:
        """MyMemory, else LibreTranslate. Returns (translation or None, characters sent to MyMemory)."""
        sent = 0
        result = None
        if self.mymemory:
            before = self.mymemory.chars_sent
            result = self._mymemory(s)
            sent = self.mymemory.chars_sent - before
        if result is None and self.libre:
            result = self.phrase(s)
        return result, sent

    def phrase(self, s: str) -> str | None:
        """A food line or note part via LibreTranslate; None if not translated (already German,
        no LibreTranslate, or an outage)."""
        return self._libre(s) if self.libre else None

    def _warn_once(self, service: str, message: str) -> None:
        if service not in self._warned:
            self._warned.add(service)
            print(message, file=sys.stderr)

    def _mymemory(self, text: str) -> str | None:
        try:
            return self.mymemory(text)
        except TranslationUnavailable as e:
            target = "LibreTranslate" if self.libre else "Originaltext"
            self._warn_once("mymemory", f"MyMemory nicht verfügbar ({e}), weiter mit {target}.")
            return None

    def _libre(self, text: str) -> str | None:
        try:
            return self.libre(text)
        except TranslationUnavailable as e:
            self._warn_once("libre", f"LibreTranslate nicht erreichbar ({self.libre.url}): {e}. "
                                     "Übersetzung bis zum nächsten Auftrag bzw. Lauf aus.")
            return None


class RecipeTranslation:
    """What gets translated for one recipe. Active only for English captions; for German or unclear
    ones `text`/`note` return their input and `food`/`dictionary_food` return None. Collects this recipe's food
    matches and MyMemory characters for the console output."""

    def __init__(self, translation: Translation, language: str | None) -> None:
        self.language = language
        self._t = translation
        self._english = language == "en" and translation.enabled
        self.chars_sent = 0  # characters sent to MyMemory for this recipe
        self.matches: list[tuple[str, str]] = []  # (original food, matched German food)

    @property
    def translates_text(self) -> bool:
        """True if steps/name/description are translated (English recipe and MyMemory configured)."""
        return self._english and self._t.mymemory is not None

    def text(self, s: str) -> str:
        """Step/name/description/title/tip: MyMemory, else LibreTranslate, else the original."""
        if not self.translates_text or not s or not s.strip():
            return s
        result, sent = self._t.text(s)
        self.chars_sent += sent
        return result or s

    def food(self, line: str) -> str | None:
        """A whole ingredient line via LibreTranslate, for food matching; None if not translated."""
        return self._t.phrase(line) if self._english else None

    def dictionary_food(self, name: str) -> str | None:
        """German food name for a lowercase English food from `EN_DE_FOODS`; None if unknown or the
        recipe isn't English (German names like "Paprika" must not go through the English dictionary)."""
        return EN_DE_FOODS.get(name) if self._english else None

    def note(self, s: str) -> str:
        """An ingredient note: glossary first, then LibreTranslate for the rest."""
        if not self._english:
            return s
        return translate_note(s, self._t.phrase)

    def record_match(self, original: str, food_name: str) -> None:
        """Called by the Resolver when a translated line matched an existing food."""
        self.matches.append((original, food_name))

    def apply(self, parsed: ParsedRecipe, name: str | None) -> str | None:
        """Translate steps, step/ingredient section titles, description and notes of `parsed` in place.
        Returns the translated name (or the given one, None stays None)."""
        if not self.translates_text:
            return name
        for step in parsed.steps:
            step.text = self.text(step.text)
            if step.title:
                step.title = self.text(step.title)
        titles: dict[str, str] = {}
        for ing in parsed.ingredients:
            if ing.title:
                titles.setdefault(ing.title, self.text(ing.title))
                ing.title = titles[ing.title]
        if parsed.description:
            parsed.description = self.text(parsed.description)
        parsed.notes = [(self.text(t) if t else t, self.text(x)) for t, x in parsed.notes]
        return self.text(name) if name else None
