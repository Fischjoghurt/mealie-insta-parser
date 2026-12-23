"""Heuristic parser that turns an Instagram caption into a structured recipe.

Pure functions only, no I/O, so it can be tested in isolation.
Works for German and English captions.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from .translate import detect_language, language_counts

# --------------------------------------------------------------------------
# Result model
# --------------------------------------------------------------------------


@dataclass
class Ingredient:
    text: str
    title: str | None = None  # section header, e.g. "Für den Teig"


@dataclass
class Step:
    text: str
    title: str | None = None


@dataclass
class ParsedRecipe:
    name: str | None = None
    description: str = ""
    ingredients: list[Ingredient] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)  # (title, text)
    servings: float | None = None
    yield_text: str | None = None
    prep_time: str | None = None
    perform_time: str | None = None
    total_time: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.ingredients)


# --------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------

INGREDIENT_HEADERS = [
    "zutaten", "zutatenliste", "einkaufsliste", "du brauchst", "ihr braucht",
    "was du brauchst", "das brauchst du", "ingredients", "ingredient list",
    "you need", "you will need", "you'll need", "what you need", "shopping list",
]
STEP_HEADERS = [
    "zubereitung", "anleitung", "so geht's", "so gehts", "so geht es",
    "so wird's gemacht", "so wirds gemacht", "schritte", "vorgehen",
    "instructions", "instruction", "method", "directions", "steps", "preparation",
    "how to make it", "how to make",
]
NOTE_HEADERS = [
    "tipp", "tipps", "tip", "tips", "hinweis", "hinweise", "notiz", "notizen",
    "note", "notes", "nährwerte", "naehrwerte", "makros", "macros", "nutrition",
    "nutrition facts", "info", "pro portion", "per serving",
]

UNITS = [
    # German
    "g", "gr", "gramm", "kg", "mg", "ml", "cl", "dl", "l", "liter", "el", "tl",
    "esslöffel", "teelöffel", "msp", "messerspitze", "prise", "prisen", "pck",
    "pck.", "päckchen", "packung", "packungen", "dose", "dosen", "bund", "zehe",
    "zehen", "stk", "stk.", "stück", "scheibe", "scheiben", "handvoll", "becher",
    "tasse", "tassen", "glas", "gläser", "schuss", "spritzer", "würfel", "blatt",
    "blätter", "zweig", "zweige", "knolle", "kopf", "stange", "stangen", "tropfen",
    # English
    "tbsp", "tbs", "tsp", "cup", "cups", "oz", "ounce", "ounces", "lb", "lbs",
    "pound", "pounds", "pinch", "dash", "can", "cans", "clove", "cloves", "slice",
    "slices", "piece", "pieces", "handful", "bunch", "pack", "package", "stick",
    "sticks", "sprig", "sprigs", "jar", "tablespoon", "tablespoons", "teaspoon",
    "teaspoons",
]
NUMBER_WORDS = [
    "ein", "eine", "einen", "einer", "zwei", "drei", "vier", "fünf", "sechs",
    "halbe", "halber", "halbes", "etwas", "einige", "paar",
    "a", "an", "one", "two", "three", "four", "five", "six", "half", "some",
]
# Verbs that mark a line as an instruction (imperative EN / infinitive+imperative DE)
STEP_VERBS = [
    # German (infinitive at end, or imperative at start)
    "vorheizen", "heizen", "mischen", "vermischen", "verrühren", "rühren", "geben",
    "hinzugeben", "dazugeben", "backen", "kochen", "braten", "anbraten", "schneiden",
    "würfeln", "hacken", "schälen", "abgießen", "abschmecken", "würzen", "servieren",
    "verteilen", "füllen", "formen", "rollen", "ausrollen", "kneten", "schlagen",
    "aufschlagen", "pürieren", "mixen", "erhitzen", "köcheln", "garen", "lassen",
    "ziehen", "abkühlen", "auskühlen", "stellen", "legen", "streuen", "bestreuen",
    "unterheben", "zugeben", "einrühren", "anrichten", "toppen", "marinieren",
    "dünsten", "rösten", "frittieren", "reiben", "pressen", "waschen", "trocknen",
    "verquirlen", "aufkochen", "einkochen", "reduzieren", "ruhen", "gehen", "zerlassen",
    "schmelzen", "abdecken", "bestreichen", "einfetten", "auslegen", "halbieren",
    "vierteln", "zerkleinern", "genießen", "heiz", "misch", "verrühr", "rühr", "gib",
    "back", "koch", "brat", "schneid", "lass", "stell", "leg", "streu", "füll",
    "form", "knete", "schlag", "würz", "servier", "verteil", "erhitz", "nimm",
    "nehmen", "zuerst", "anschließend", "danach", "dann", "nun", "jetzt", "zum schluss",
    "zum schluß", "am ende", "ablöschen", "passieren",
    # English
    "add", "mix", "bake", "cook", "stir", "preheat", "place", "pour", "combine",
    "heat", "cut", "chop", "dice", "slice", "serve", "whisk", "let", "put", "fry",
    "season", "transfer", "remove", "bring", "blend", "spread", "roll", "fold",
    "simmer", "boil", "drain", "grill", "roast", "toss", "sprinkle", "garnish",
    "melt", "beat", "knead", "shape", "cover", "refrigerate", "chill", "marinate",
    "saute", "sauté", "wash", "peel", "grate", "squeeze", "enjoy", "start", "first",
    "then", "next", "finally", "once", "meanwhile", "in a", "in the", "using", "deglaze", "strain",
]
PROMO_PATTERNS = [
    r"\bfolg[te]?\b", r"\bfollow", r"link in (der |meiner )?bio", r"\bspeicher",
    r"\bsave (this|it|the (recipe|post|reel|video))\b", r"\bteil(e|t)? (das|dieses|es)", r"\bshare\b",
    r"\bkommentier", r"\bcomment\b", r"\bmarkier", r"\btag (a|your|someone)",
    r"\bwerbung\b", r"\banzeige\b", r"\bad\b", r"\bsponsored\b", r"\bgiveaway\b",
    r"\bgewinnspiel\b", r"\bdm\b", r"\bdirect message\b", r"\bnewsletter\b",
    r"\bkochbuch\b.*\b(link|bio|jetzt)\b", r"\bcookbook\b",
    r"\bschreib (mir|uns)\b", r"\blet me know\b", r"\bdouble tap\b",
    r"\blike (this|für)\b", r"\bgefällt\b", r"\bfür mehr\b", r"\bfor more\b",
]
ABBREVIATIONS = [
    "ca", "z.b", "bzw", "evtl", "ggf", "min", "std", "sek", "gr", "el", "tl",
    "etc", "approx", "tbsp", "tsp", "oz", "lb", "u.a", "usw", "inkl", "vs",
    "nr", "bspw", "pck", "stk", "msp", "e.g", "i.e", "z.t", "ggfs", "max",
]

# --------------------------------------------------------------------------
# Regexes
# --------------------------------------------------------------------------

_UNICODE_FRACTIONS = "½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"
_NUM = rf"(?:\d+(?:[.,/]\d+)?(?:\s*[{_UNICODE_FRACTIONS}])?|[{_UNICODE_FRACTIONS}])"
_RANGE = rf"{_NUM}(?:\s*(?:-|–|bis|to)\s*{_NUM})?"
QTY_RE = re.compile(rf"^(?:ca\.?\s*|etwa\s+|approx\.?\s*|~\s*)?{_RANGE}", re.IGNORECASE)
UNIT_RE = re.compile(
    rf"^(?:ca\.?\s*|etwa\s+|approx\.?\s*|~\s*)?{_RANGE}\s*(?:{'|'.join(map(re.escape, sorted(UNITS, key=len, reverse=True)))})\.?(?=\s|$|\)|,)",
    re.IGNORECASE,
)
NUMWORD_RE = re.compile(rf"^(?:{'|'.join(NUMBER_WORDS)})\s+\S", re.IGNORECASE)

# Emoji / pictographs / dingbats / variation selectors / ZWJ / flags / spacers
EMOJI_RE = re.compile(
    "["
    "\U0001f000-\U0001faff"
    "\U00002600-\U000027bf"
    "\U00002b00-\U00002bff"
    "\U0001f1e6-\U0001f1ff"
    "←-⇿"
    "⌀-⏿"
    "■-◿"
    "️︎‍⃣"
    "]+"
)
KEYCAP_RE = re.compile(r"(\d)️?⃣")
BULLET_RE = re.compile(r"^[\s\-–—•·*▪▫►▶➤➔→✓✔☑✅○●◦◆◇■□+>~|]+")
# A real list bullet at the start of a line ("-2 EL Mehl", "• Salz"), not an emoji
_LIST_BULLET_RE = re.compile(r"^\s*[\-–—•·*▪▫●○◦]\s*\w")
# "REZEPT (4-5 Portionen, 20min Zubereitungszeit):" announces the recipe, it describes nothing
_RECIPE_LABEL_RE = re.compile(r"^(?:rezept|recipe)\s*(?:\([^)]*\))?\s*:?$", re.IGNORECASE)
STEP_NUMBER_RE = re.compile(
    r"^(?:(?:schritt|step)\s*\d+\s*[:.)\-–]?|\d{1,2}\s*[.)\-–:](?!\d)|\(\d{1,2}\))\s*",
    re.IGNORECASE,
)
HASHTAG_RE = re.compile(r"(?<!\w)#[\wÀ-ɏ_]+")
INVISIBLE_RE = re.compile("[⠀​‌⁠­ㅤᅟᅠ]")

# Prefix Instagram puts into og:description, e.g.
#   '1,234 likes, 56 comments - chef.max on March 3, 2024: "Caption…"'
#   '1.234 „Gefällt mir“-Angaben, 56 Kommentare - chef.max am 3. März 2024: „Caption…“'
OG_PREFIX_RE = re.compile(
    r"^\s*[\d.,\skKmMTsd]+\s*(?:likes?|„?gefällt mir“?-angaben|„?gefällt mir“?|mal gefällt)"
    r".*?\s[-–]\s.*?:\s*[\"„“«]",
    re.IGNORECASE | re.DOTALL,
)
# og:title, e.g. 'Chef Max on Instagram: "Caption…"'
OG_TITLE_RE = re.compile(r"^(?P<user>.*?)\s+(?:on|auf) Instagram\s*:\s*[\"„“«](?P<rest>.*)$", re.IGNORECASE | re.DOTALL)

SERVINGS_RE = re.compile(
    r"(?:für|for|serves|ergibt|makes|portionen:?|servings:?)\s*(?:ca\.?\s*)?(\d+)(?:\s*(?:-|–|bis)\s*(\d+))?\s*"
    r"(personen|portionen|pers\.?|servings?|people|portions?|stück|stk\.?|pieces?)?",
    re.IGNORECASE,
)
SERVINGS_REVERSED_RE = re.compile(r"(\d+)\s*(personen|portionen|servings|portions)\b", re.IGNORECASE)
TIME_RE = re.compile(
    r"(?P<kind>zubereitungszeit|vorbereitungszeit|vorbereitung|prep(?:aration)?\s*time|prep|"
    r"backzeit|kochzeit|garzeit|cook(?:ing)?\s*time|bake\s*time|baking\s*time|"
    r"gesamtzeit|total\s*time|total|dauer|zeit|time)\s*[:\-–]?\s*"
    r"(?P<value>(?:ca\.?\s*)?\d+(?:\s*(?:-|–|bis)\s*\d+)?\s*"
    r"(?:min(?:uten|utes|\.)?|minute|std\.?|stunden?|h|hours?|hrs?)\b\.?"
    r"(?:\s*(?:und|and|\+)?\s*\d+\s*(?:min(?:uten|utes|\.)?)\b\.?)?)",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------


def _norm(s: str) -> str:
    """Lowercase, strip emojis, bullets and punctuation for keyword matching."""
    s = EMOJI_RE.sub(" ", s)
    s = BULLET_RE.sub("", s)
    s = re.sub(r"[\s:.!*_=\-–—]+$", "", s.strip())
    s = re.sub(r"^[\s:.!*_=\-–—]+", "", s)
    return re.sub(r"\s+", " ", s).lower()


def strip_decoration(s: str) -> str:
    """Remove emojis, bullets, hashtags and leftover whitespace from a line."""
    s = HASHTAG_RE.sub("", s)
    s = EMOJI_RE.sub(" ", s)
    s = BULLET_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.strip(" -–—•*|")


def _word_count(s: str) -> int:
    return len(re.findall(r"[\wäöüß]+", s))


def _starts_with_verb(s: str) -> bool:
    low = s.lower()
    for v in STEP_VERBS:
        if low == v or low.startswith(v + " ") or low.startswith(v + ","):
            return True
    return False


def _ends_with_verb(s: str) -> bool:
    words = re.findall(r"[\wäöüß']+", s.lower())
    return bool(words) and words[-1] in STEP_VERBS and len(words) >= 3


def is_promo(s: str) -> bool:
    low = s.lower()
    return any(re.search(p, low) for p in PROMO_PATTERNS)


def ingredient_score(line: str) -> int:
    """Higher = more likely an ingredient line. >=2 is a confident ingredient."""
    s = STEP_NUMBER_RE.sub("", line) if not QTY_RE.match(line + " x") or re.match(r"^\d+[.)]\s", line) else line
    s = s.strip()
    if not s:
        return -5
    score = 0
    words = _word_count(s)
    if UNIT_RE.match(s):
        score += 3
    elif QTY_RE.match(s) and not re.match(r"^\d+\s*(?:min|minuten|minutes|std|stunden|hours|grad|°|degrees)\b", s, re.I):
        score += 2
    elif NUMWORD_RE.match(s) and words <= 6:
        score += 1
    if words <= 6:
        score += 1
    elif words > 12:
        score -= 2
    if _starts_with_verb(s) or _ends_with_verb(s):
        score -= 3
    if s.endswith(".") and words > 5:
        score -= 1
    if s.endswith("?") or s.endswith("!"):
        score -= 1
    return score


def is_step_like(line: str) -> bool:
    s = line.strip()
    if STEP_NUMBER_RE.match(s) and ingredient_score(STEP_NUMBER_RE.sub("", s)) < 3:
        return True
    body = STEP_NUMBER_RE.sub("", s)
    return _starts_with_verb(body) or _ends_with_verb(body) or _word_count(body) > 10


def _match_header(line: str, headers: list[str]) -> tuple[bool, str]:
    """Return (is_header, inline_rest). Matches 'Zutaten:', '🛒 Zutaten (für 2):', 'Zutaten: 200g Mehl'."""
    raw = EMOJI_RE.sub(" ", line).strip()
    raw = BULLET_RE.sub("", raw).strip()
    low = raw.lower()
    for h in sorted(headers, key=len, reverse=True):
        if not low.startswith(h):
            continue
        after = raw[len(h):]
        if after and after[0].isalnum():  # e.g. "Rezeptidee" must not match "rezept"
            continue
        after_stripped = after.strip()
        # "Zutaten (für 2 Personen):" -> header with parenthesised info
        m = re.match(r"^(\([^)]*\)|(?:für|for|bei|pro|per|je)\s[^:]*)?\s*[:\-–]?\s*(.*)$", after_stripped, re.IGNORECASE)
        if not m:
            continue
        extra, rest = m.group(1) or "", m.group(2).strip()
        had_colon = ":" in after_stripped[: len(extra) + 3] or after_stripped.startswith(("-", "–"))
        if not rest:
            return True, extra
        if had_colon:
            return True, rest if not extra else f"{extra} {rest}"
    return False, ""


# --------------------------------------------------------------------------
# Caption extraction / cleanup
# --------------------------------------------------------------------------


def extract_caption(description: str | None, name: str | None = None) -> str:
    """Get the raw caption text out of what Mealie stored from og:description / og:title."""
    text = html.unescape(description or "").strip()
    m = OG_PREFIX_RE.match(text)
    if m:
        text = text[m.end():]
        text = re.sub(r"[\"“”«»]\s*\.?\s*$", "", text)
    if not text and name:
        mt = OG_TITLE_RE.match(html.unescape(name))
        if mt:
            text = re.sub(r"[\"“”«»]\s*\.?\s*$", "", mt.group("rest"))
    return text.strip()


def german_part(caption: str) -> str:
    """The German version of a caption that holds the same recipe in English and German.

    The versions must be separated by a blank or decoration-only line ("-", "🇩🇪") and each must
    parse as a recipe of its own; otherwise the caption is returned unchanged.
    """
    lines = caption.splitlines()
    best, best_score = caption, 0
    for i, line in enumerate(lines):
        if re.search(r"\w", line):
            continue
        first, second = "\n".join(lines[:i]), "\n".join(lines[i + 1:])
        langs = detect_language(first), detect_language(second)
        if langs == ("en", "de"):
            german, english = second, first
        elif langs == ("de", "en"):
            german, english = first, second
        else:
            continue
        (de_en, de_de), (en_en, en_de) = language_counts(german), language_counts(english)
        score = de_de - de_en + en_en - en_de  # highest where the languages separate most cleanly
        if score > best_score and all(len(parse_caption(p).ingredients) >= 2 for p in (german, english)):
            best, best_score = german.strip(), score
    return best


def better_name(name: str | None, caption: str) -> str | None:
    """Replace 'User on Instagram: "…"' style titles with the first meaningful caption line."""
    if name and not OG_TITLE_RE.match(name) and "instagram" not in name.lower():
        return None  # name already looks fine, keep it
    for line in caption.splitlines():
        cleaned = strip_decoration(line)
        cleaned = re.sub(r"^(rezept|recipe)\s*(?:(?:nr\.?|no\.?|#)?\s*\d+(?:\s*/\s*\d+)?)?\s*[:\-–]\s*", "", cleaned, flags=re.I)
        if _word_count(cleaned) < 2 or is_promo(cleaned):
            continue
        if _match_header(line, INGREDIENT_HEADERS + STEP_HEADERS)[0]:
            break
        # first sentence only, max ~70 chars
        cleaned = re.split(r"(?<=[.!?])\s", cleaned)[0].rstrip(".!:")
        if len(cleaned) > 90:
            cleaned = cleaned[:90].rsplit(" ", 1)[0] + "…"
        return cleaned
    return None


def _presplit(text: str) -> list[str]:
    """Normalise the caption and break it into candidate lines."""
    text = html.unescape(text)
    text = INVISIBLE_RE.sub("", text)
    text = KEYCAP_RE.sub(r"\1. ", text)
    text = text.replace("🔟", "10. ")
    lines: list[str] = []
    # splitlines() also breaks on \r, U+2028/U+2029 etc., which Instagram uses between list items
    for raw in text.splitlines():
        # Inline headers in a long line: "… Zutaten: 200 g Mehl … Zubereitung: Ofen …"
        parts = re.split(
            r"(?i)(?<=\S)\s+(?=(?:" + "|".join(re.escape(h) for h in INGREDIENT_HEADERS + STEP_HEADERS + NOTE_HEADERS) + r")\s*(?:\([^)]*\))?\s*:)",
            raw,
        )
        for part in parts:
            # Bullets used as separators inside one line: "200g Mehl • 2 Eier • …"
            for sub in re.split(r"\s+(?:[•▪►➤✓✔✅]|\s-\s)\s*", part):
                lines.append(sub.strip())
    # Drop lines that are just dots, dashes or hashtags (common spacers)
    out = []
    for line in lines:
        bare = HASHTAG_RE.sub("", line)
        bare = EMOJI_RE.sub("", bare).strip(" .·•-–—_*~|")
        if not bare:
            out.append("")  # keep as paragraph break
            continue
        out.append(line)
    return out


# Trailing usage notes on an ingredient without amount: "Salz, nach Geschmack", "Neutral oil, for frying"
_DESCRIPTOR_RE = re.compile(
    r"^(?:to taste|as needed|optional|for (?:\w+ing|serving|garnish)|to (?:serve|garnish)"
    r"|nach (?:geschmack|belieben|bedarf)|(?:zum|zur) \w+|optional)$",
    re.IGNORECASE,
)


def _strip_descriptor(text: str) -> str:
    """'Neutral oil, for frying' -> 'Neutral oil' (only for a known usage note after the last comma)."""
    head, sep, tail = text.rpartition(",")
    return head.strip() if sep and head.strip() and _DESCRIPTOR_RE.match(tail.strip()) else text


def _split_inline_ingredients(text: str) -> list[str]:
    """'200 g Mehl, 2 Eier, 1 Prise Salz' -> three ingredients."""
    parts = [p.strip() for p in re.split(r"\s*[,;]\s*|\s+(?:und|and|&)\s+(?=\d)", text) if p.strip()]
    # "Salt, to taste": the usage note sticks to the item before it
    for i in range(len(parts) - 1, 0, -1):
        if _DESCRIPTOR_RE.match(parts[i]):
            parts[i - 1 : i + 1] = [f"{parts[i - 1]}, {parts[i]}"]
    if len(parts) < 2:
        return _split_run_on(text)
    def led(p: str) -> bool:
        return bool(QTY_RE.match(p) or NUMWORD_RE.match(p))

    qty_led = sum(1 for p in parts if led(p))
    if qty_led == 0:
        # plain list without amounts: "Mehl, Eier, Zucker"
        return parts if all(_word_count(p) <= 4 for p in parts) else [text]
    if qty_led < 2:
        return _split_run_on(text)
    # "1 TL Paprikapulver, edelsüß, 2 Eier" -> descriptors stick to the previous ingredient
    merged: list[str] = []
    for p in parts:
        if merged and not led(p):
            merged[-1] = f"{merged[-1]}, {p}"
        else:
            merged.append(p)
    out = []
    for p in merged:
        out.extend(_split_run_on(p))
    return out


# "Austernpilze in 2 großen Clustern", "2 Dosen à 400 g": the number belongs to the item before
_NO_SPLIT_AFTER = {"in", "zu", "je", "à", "a", "von", "aus", "mit", "für", "of", "with", "from", "into", "bis", "to"}
# Words that start an item without quantity inside a collapsed list: "… Knoblauchpulver Salz und Pfeffer"
_QTYLESS_STARTS = {"salz", "pfeffer", "etwas", "frisch", "frische", "frischer", "optional", "einige", "wenig",
                   "salt", "pepper", "some", "freshly"}
_RUN_ON_QTY = rf"(?:(?:ca\.?|etwa|approx\.?|~)\s*)?{_RANGE}\s*[A-Za-zäöüÄÖÜß]"


def _split_run_on(text: str) -> list[str]:
    """'200g Mehl 2 Eier 1 Prise Salz' -> split before each new quantity (also '1–3 EL', 'Ca. 300 ml')."""
    if len(re.findall(_NUM, text)) < 2 or _word_count(text) < 5:
        return [text]
    cuts = [m.start(1) for m in re.finditer(rf"(?<=[A-Za-zäöüÄÖÜß)])\s+({_RUN_ON_QTY})", text, re.IGNORECASE)
            if text[: m.start()].split()[-1].lower() not in _NO_SPLIT_AFTER]
    pieces = [text[a:b].strip() for a, b in zip([0, *cuts], [*cuts, len(text)])]
    if len(pieces) < 2:
        return [text]
    return [q for p in pieces for q in _split_qtyless(p)]


def _split_qtyless(piece: str) -> list[str]:
    """Inside a collapsed list, cut before an item that has no quantity:
    '¼ TL Knoblauchpulver Salz und Pfeffer' -> ['¼ TL Knoblauchpulver', 'Salz und Pfeffer']."""
    words = piece.split(" ")
    for i in range(2, len(words)):
        prev, word = words[i - 1], words[i]
        if word.lower() in _QTYLESS_STARTS and word[:1].isupper() and prev[:1].isupper() and not UNIT_RE.match(f"1 {prev}"):
            return [" ".join(words[:i]), *_split_qtyless(" ".join(words[i:]))]
    return [piece]


def _split_sentences(text: str) -> list[str]:
    protected = text
    for abbr in ABBREVIATIONS:
        protected = re.sub(rf"(?i)\b{re.escape(abbr)}\.", lambda m: m.group(0).replace(".", "§"), protected)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ0-9])", protected)
    return [p.replace("§", ".").strip() for p in parts if p.strip()]


def _clean_ingredient(line: str) -> str:
    s = strip_decoration(line)
    # numbered ingredient lists "1. 200 g Mehl" -> "200 g Mehl"
    m = re.match(r"^\d{1,2}[.)]\s+(.*)$", s)
    if m and (QTY_RE.match(m.group(1)) or NUMWORD_RE.match(m.group(1))):
        s = m.group(1)
    return s.rstrip(",;").strip()


def _clean_step(line: str) -> str:
    s = strip_decoration(line)
    s = STEP_NUMBER_RE.sub("", s).strip()
    return s


def _is_subheader(line: str) -> str | None:
    """'Für den Teig:' / 'Sauce:' / 'For the dressing:' -> section title."""
    s = strip_decoration(line)
    if not s.endswith(":"):
        if re.match(r"^(für|for)\s+(den|die|das|the)\s+\w+", s, re.I) and _word_count(s) <= 5 and not QTY_RE.match(s):
            return s.rstrip(":").strip()
        # "Zum Servieren", "Zum Garnieren", "To serve", "For serving"
        if re.match(r"^(?:(?:zum|zur)\s+\w+|to\s+(?:serve|garnish)|for\s+(?:serving|garnish(?:ing)?))$", s, re.I):
            return s
        return None
    body = s[:-1].strip()
    if not body or _word_count(body) > 6 or QTY_RE.match(body):
        return None
    return body


# --------------------------------------------------------------------------
# Main entry
# --------------------------------------------------------------------------


def parse_caption(caption: str) -> ParsedRecipe:
    result = ParsedRecipe()
    _extract_meta(caption, result)

    lines = _presplit(caption)
    has_ing_header = any(_match_header(l, INGREDIENT_HEADERS)[0] for l in lines if l)

    state = "intro"
    intro: list[str] = []
    step_lines: list[tuple[str, str | None]] = []
    ing_title: str | None = None
    step_title: str | None = None
    explicit_steps = False  # a step header was seen; from then on subheaders are step sections
    # Interleaved recipes ("-2 EL Mehl" / "Einrühren" / "-500ml Wasser" / …): ingredients are
    # bulleted, the steps between them are not.
    all_bulleted = True  # every ingredient line so far had a bullet
    interleaved = False
    group: list[str] = []  # ingredients since the last step
    groups: dict[int, list[str]] = {}  # index in step_lines -> ingredients listed right before it

    def add_ing(text: str) -> None:
        nonlocal ing_title, all_bulleted
        text = strip_decoration(text)
        for piece in _split_inline_ingredients(text) if ("," in text or ";" in text or _word_count(text) > 5) else [text]:
            cleaned = _clean_ingredient(piece)
            if cleaned and not is_promo(cleaned):
                result.ingredients.append(Ingredient(cleaned, ing_title))
                group.append(cleaned)
                all_bulleted = all_bulleted and bulleted
                ing_title = None

    for idx, line in enumerate(lines):
        if not line:
            continue
        bulleted = bool(_LIST_BULLET_RE.match(line))

        # ---- explicit headers --------------------------------------------
        is_h, rest = _match_header(line, INGREDIENT_HEADERS)
        if is_h:
            state = "ingredients"
            ing_title = None
            if rest and not re.match(r"^\(.*\)$|^(für|for)\b", rest, re.I):
                add_ing(rest)
            continue
        is_h, rest = _match_header(line, STEP_HEADERS)
        if is_h:
            state = "steps"
            explicit_steps = True
            step_title = None
            if rest:
                step_lines.append((rest, None))
            continue
        is_h, rest = _match_header(line, NOTE_HEADERS)
        if is_h and state != "intro":
            state = "notes"
            title = strip_decoration(line).split(":")[0].strip()
            if rest and rest in title:  # "Nährwerte bei 3 Portionen:" -> qualifier is part of the title
                rest = ""
            result.notes.append((title, rest))
            continue

        # ---- implicit content ---------------------------------------------
        if state == "steps" and not explicit_steps and groups and bulleted and ingredient_score(
                _strip_descriptor(strip_decoration(line))) >= 1:
            state = "ingredients"
            interleaved = True

        if state == "intro":
            if not has_ing_header and _looks_like_ingredient_block(lines, idx):
                state = "ingredients"
                # "Für die Austernpilze" directly above the first block is its section title, not intro
                if intro and idx and lines[idx - 1] == intro[-1] and _is_subheader(intro[-1]):
                    if not _RECIPE_LABEL_RE.match(strip_decoration(intro[-1])):
                        ing_title = _is_subheader(intro.pop())
            else:
                intro.append(line)
                continue

        if state == "ingredients" and interleaved and not bulleted and not _is_subheader(line):
            state = "steps"

        if state == "ingredients":
            sub = _is_subheader(line)
            if sub:
                ing_title = sub
                continue
            plain = strip_decoration(line)
            # a long "(nach Gefühl für den typischen Crunch)" must not make the line look like prose
            head = re.sub(r"\s*\([^)]*\)", "", _strip_descriptor(plain)).strip() or plain
            score = ingredient_score(head)
            if score >= 2 or (score >= 1 and (interleaved or _word_count(head) <= 4) and not head.endswith(".")):
                add_ing(line)
                continue
            if "," in plain and score >= 0 and len(_split_inline_ingredients(plain)) > 2:
                add_ing(line)
                continue
            if not result.ingredients:
                # header said ingredients but nothing yet; trust the header for short lines
                if _word_count(plain) <= 8 and not is_step_like(plain):
                    add_ing(line)
                    continue
            if ing_title and not (_starts_with_verb(plain) or _ends_with_verb(plain) or plain.endswith(".")):
                # first line under a section title ("Zum Servieren"), possibly a collapsed list without amounts
                add_ing(line)
                continue
            if is_promo(plain):
                continue
            # Anything else ends the ingredient list -> instructions
            state = "steps"

        if state == "steps":
            plain = strip_decoration(line)
            if is_promo(plain) and not _starts_with_verb(STEP_NUMBER_RE.sub("", plain)):
                continue
            sub = _is_subheader(line)
            if sub and not STEP_NUMBER_RE.match(plain):
                if not explicit_steps and _looks_like_ingredient_block(lines, idx + 1):
                    # "👉 Kekse mixen …" inside a section ended the list; the next section is ingredients again
                    state = "ingredients"
                    ing_title = sub
                    continue
                step_title = sub
                continue
            if group and all_bulleted and not bulleted and not explicit_steps:
                groups[len(step_lines)] = group
            group = []
            step_lines.append((line, step_title))
            step_title = None
            continue

        if state == "notes":
            plain = strip_decoration(line)
            if is_promo(plain) or not plain:
                continue
            title, text = result.notes[-1]
            result.notes[-1] = (title, f"{text}\n{plain}" if text else plain)

    # ---- build steps ------------------------------------------------------
    cleaned_steps = []
    for i, (line, title) in enumerate(step_lines):
        text = _clean_step(line)
        if interleaved and i in groups and text:
            # "Einrühren" only makes sense together with the ingredients listed above it
            text = f"{', '.join(g.rstrip('.') for g in groups[i])}: {text}"
        if _word_count(text) >= 2:
            cleaned_steps.append((text, title))
    if len(cleaned_steps) == 1 and len(_split_sentences(cleaned_steps[0][0])) > 1:
        text, title = cleaned_steps[0]
        cleaned_steps = [(s, title if i == 0 else None) for i, s in enumerate(_split_sentences(text)) if _word_count(s) >= 2]
    result.steps = [Step(t, title) for t, title in cleaned_steps]
    result.notes = [(t, x.strip()) for t, x in result.notes if x.strip()]

    # ---- description ------------------------------------------------------
    desc_lines = [strip_decoration(l) for l in intro]
    desc_lines = [l for l in desc_lines if l and not is_promo(l) and not _RECIPE_LABEL_RE.match(l)]
    result.description = "\n".join(desc_lines).strip()
    return result


def _looks_like_ingredient_block(lines: list[str], idx: int) -> bool:
    """True if lines[idx] starts a run of >=2 ingredient-like lines (no explicit header present)."""
    run = 0
    for line in lines[idx: idx + 4]:
        if not line:
            if run:
                break
            continue
        plain = strip_decoration(line)
        if ingredient_score(plain) >= 2:
            run += 1
        else:
            break
    if run >= 2:
        return True
    # a single comma separated line with several quantities
    plain = strip_decoration(lines[idx])
    return len(_split_inline_ingredients(plain)) >= 3 and ingredient_score(_split_inline_ingredients(plain)[0]) >= 2


def _extract_meta(caption: str, result: ParsedRecipe) -> None:
    flat = " ".join(caption.split())
    m = SERVINGS_RE.search(flat)
    if m and (m.group(3) or re.search(r"(serves|portionen|servings)", m.group(0), re.I)):
        n = int(m.group(1))
        if 0 < n <= 50:
            result.servings = float(n)
            unit = (m.group(3) or "Portionen").strip()
            hi = f"-{m.group(2)}" if m.group(2) else ""
            result.yield_text = f"{n}{hi} {unit}"
    else:
        m2 = SERVINGS_REVERSED_RE.search(flat)
        if m2 and 0 < int(m2.group(1)) <= 50:
            result.servings = float(m2.group(1))
            result.yield_text = f"{m2.group(1)} {m2.group(2)}"

    for tm in TIME_RE.finditer(flat):
        kind = tm.group("kind").lower()
        value = tm.group("value").strip().rstrip(".")
        if re.match(r"(zubereitungszeit|vorbereitung|prep)", kind):
            result.prep_time = result.prep_time or value
        elif re.match(r"(backzeit|kochzeit|garzeit|cook|bake|baking)", kind):
            result.perform_time = result.perform_time or value
        elif re.match(r"(gesamtzeit|total|dauer)", kind):
            result.total_time = result.total_time or value
