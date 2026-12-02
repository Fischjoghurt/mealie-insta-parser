"""Split an ingredient line into quantity / unit / food / note and match it against Mealie.

    "2 Dosen Kichererbsen (insg. 480 g Abtropfgewicht)"
        -> quantity 2, unit "Dose", food "Kichererbse", note "insg. 480 g Abtropfgewicht"

Parsing is pure. Matching uses the unit/food lists loaded from Mealie (see `Resolver`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Callable

# --------------------------------------------------------------------------
# Units: token -> (canonical name, plural, abbreviation)
# The canonical name is what a German Mealie install uses; English tokens map onto it.
# --------------------------------------------------------------------------

_UNIT_DEFS: list[tuple[tuple[str, str | None, str | None], list[str]]] = [
    (("Gramm", None, "g"), ["g", "gr", "gr.", "gramm", "gram", "grams"]),
    (("Kilogramm", None, "kg"), ["kg", "kilo", "kilogramm", "kilogram", "kilograms"]),
    (("Milligramm", None, "mg"), ["mg", "milligramm"]),
    (("Milliliter", None, "ml"), ["ml", "milliliter", "millilitre", "milliliters"]),
    (("Centiliter", None, "cl"), ["cl", "centiliter"]),
    (("Deziliter", None, "dl"), ["dl", "deziliter"]),
    (("Liter", None, "L"), ["l", "liter", "litre", "liters", "litres"]),
    (("Esslöffel", None, "EL"), ["el", "el.", "esslöffel", "tbsp", "tbs", "tbsp.", "tablespoon", "tablespoons"]),
    (("Teelöffel", None, "TL"), ["tl", "tl.", "teelöffel", "tsp", "tsp.", "teaspoon", "teaspoons"]),
    (("Tasse", "Tassen", "c"), ["tasse", "tassen", "cup", "cups"]),
    (("Prise", "Prisen", None), ["prise", "prisen", "pinch", "pinches"]),
    (("Messerspitze", "Messerspitzen", "Msp."), ["msp", "msp.", "messerspitze", "messerspitzen"]),
    (("Packung", "Packungen", None), ["pck", "pck.", "pkg", "päckchen", "packung", "packungen", "package", "packages", "pack", "packs"]),
    (("Dose", "Dosen", None), ["dose", "dosen", "can", "cans", "tin", "tins"]),
    (("Bund", None, None), ["bund", "bunch", "bunches"]),
    (("Zehe", "Zehen", None), ["zehe", "zehen", "clove", "cloves"]),
    (("Kopf", "Köpfe", None), ["kopf", "köpfe", "head", "heads"]),
    (("Zweig", "Zweige", None), ["zweig", "zweige", "sprig", "sprigs"]),
    (("Schuss", None, None), ["schuss", "dash", "splash"]),
    (("Spritzer", None, None), ["spritzer"]),
    (("Unze", "Unzen", "oz"), ["oz", "ounce", "ounces"]),
    (("Pfund", None, "Pfd."), ["lb", "lbs", "pound", "pounds", "pfund"]),
    (("Scheibe", "Scheiben", None), ["scheibe", "scheiben", "slice", "slices"]),
    (("Handvoll", None, None), ["handvoll", "handful", "handfuls"]),
    (("Becher", None, None), ["becher"]),
    (("Glas", "Gläser", None), ["glas", "gläser", "jar", "jars"]),
    (("Stange", "Stangen", None), ["stange", "stangen", "stick", "sticks", "stalk", "stalks"]),
    (("Blatt", "Blätter", None), ["blatt", "blätter"]),
    (("Tropfen", None, None), ["tropfen", "drop", "drops"]),
    (("Würfel", None, None), ["würfel"]),
]
UNIT_TOKENS: dict[str, tuple[str, str | None, str | None]] = {
    tok: canon for canon, toks in _UNIT_DEFS for tok in toks
}
# "Stück" is a count, not a unit in Mealie
COUNT_TOKENS = {"stück", "stk", "stk.", "piece", "pieces", "pc", "pcs"}

NUMBER_WORDS = {
    "ein": 1, "eine": 1, "einen": 1, "einer": 1, "eins": 1, "a": 1, "an": 1, "one": 1,
    "zwei": 2, "two": 2, "drei": 3, "three": 3, "vier": 4, "four": 4, "fünf": 5, "five": 5,
    "sechs": 6, "six": 6, "halbe": 0.5, "halber": 0.5, "halbes": 0.5, "half": 0.5,
}
# Leading words that carry no quantity but belong into the note
VAGUE_AMOUNTS = ["etwas", "einige", "ein paar", "wenig", "viel", "some", "a little", "a few", "a bit of"]
# Trailing phrases that are notes
NOTE_PHRASES = [
    "nach belieben", "nach bedarf", "nach geschmack", "zum garnieren", "zum servieren",
    "zum bestreuen", "zum braten", "zum anbraten", "optional", "to taste", "for garnish",
    "for serving", "for frying", "as needed", "if needed",
]
# Adjectives that may be moved into the note when the bare food exists / is created
DESCRIPTORS = {
    "frisch", "frische", "frischer", "frischen", "frisches", "fresh", "klein", "kleine", "kleiner",
    "kleinen", "kleines", "groß", "große", "großer", "großen", "großes", "mittelgroß", "mittelgroße",
    "mittelgroßer", "mittelgroßen", "small", "medium", "large", "gehackt", "gehackte", "gehackter",
    "chopped", "minced", "diced", "gewürfelt", "gewürfelte", "fein", "grob", "reif", "reife",
    "ripe", "tiefgekühlt", "tk", "frozen", "getrocknet", "getrocknete", "dried", "gemahlen",
    "gemahlener", "gemahlene", "ground", "geriebener", "geriebene", "grated", "weich", "weiche",
    "kalt", "kalte", "kaltes", "warm", "warme", "warmes", "zimmerwarm", "zimmerwarme",
    "shredded", "sliced", "softened", "melted", "cooked", "uncooked", "boneless", "skinless", "finely",
    "roughly", "thinly", "freshly", "plain", "unsalted", "salted",
}

# Common English ingredient names -> German Mealie food names (used when the English name is unknown)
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

_FRAC = {"½": 0.5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 0.25, "¾": 0.75, "⅕": 0.2, "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875}
_NUM_RE = re.compile(
    r"^(?P<num>(?:\d+\s+\d+/\d+)|(?:\d+/\d+)|(?:\d+(?:[.,]\d+)?\s*[½⅓⅔¼¾⅕⅛⅜⅝⅞]?)|[½⅓⅔¼¾⅕⅛⅜⅝⅞])"
    r"(?:\s*(?:-|–|bis|to)\s*(?P<hi>\d+(?:[.,]\d+)?|[½⅓⅔¼¾]))?"
)


@dataclass
class ParsedIngredient:
    original: str
    quantity: float | None = None
    unit: tuple[str, str | None, str | None] | None = None  # canonical (name, plural, abbr)
    unit_token: str | None = None  # as written, used if the unit is unknown to Mealie
    food: str = ""
    note_parts: list[str] = field(default_factory=list)

    @property
    def note(self) -> str:
        return ", ".join(p for p in self.note_parts if p)


def _to_float(s: str) -> float:
    s = s.strip().replace(",", ".")
    total = 0.0
    for ch, v in _FRAC.items():
        if ch in s:
            total += v
            s = s.replace(ch, "").strip()
    if not s:
        return total
    if " " in s:  # "1 1/2"
        whole, frac = s.split(None, 1)
        return total + float(whole) + float(Fraction(frac))
    if "/" in s:
        return total + float(Fraction(s))
    return total + float(s)


def parse_ingredient(text: str) -> ParsedIngredient:
    p = ParsedIngredient(original=text)
    s = text.strip()

    # notes in parentheses: "Kartoffeln (Drillinge)"; a prefix like "(Mandel-)Kochcreme" means
    # "Mandelkochcreme or Kochcreme": note "Mandel", and keep the space so "ml" stays apart
    for m in re.findall(r"\(([^)]*)\)", s):
        p.note_parts.append(re.sub(r"(?<=\w)-$", "", m.strip()))
    s = re.sub(r"\s+", " ", re.sub(r"\s*\([^)]*\)\s*", " ", s)).strip()

    # descriptor after the first comma: "Paprikapulver, edelsüß"
    cm = re.search(r",(?!\d)", s)  # not the decimal comma in "0,5 l"
    if cm:
        p.note_parts.append(s[cm.end():].strip())
        s = s[: cm.start()].strip()

    # counted phrase after the food: "Austernpilze in 2 großen, möglichst flachen Clustern"
    pm = re.search(r"(?<=\S)\s+((?:in|zu|je)\s+\d.*)$", s)
    if pm:
        if cm:  # one note: "in 2 großen, möglichst flachen Clustern"
            p.note_parts[-1] = f"{pm.group(1)}, {p.note_parts[-1]}"
        else:
            p.note_parts.append(pm.group(1))
        s = s[: pm.start()].strip()

    # trailing note phrases
    low = s.lower()
    for phrase in NOTE_PHRASES:
        if low.endswith(" " + phrase) or low == phrase:
            p.note_parts.insert(0, s[len(s) - len(phrase):])
            s = s[: len(s) - len(phrase)].strip().rstrip(",")
            low = s.lower()

    # leading "Optional", "optional:", "Optional -": a note, not part of the food
    # (otherwise LibreTranslate turns it into "Fakultatives" while matching the food)
    om = re.match(r"(optional)\b\s*[:\-–]?\s*(?=\S)", s, flags=re.I)
    if om:
        p.note_parts.insert(0, om.group(1))
        s = s[om.end():]

    # "ca." / "etwa" / "approx."
    s = re.sub(r"^(?:ca\.|ca\b|etwa\b|circa\b|approx\.?|~)\s*", "", s, flags=re.I)

    # quantity
    m = _NUM_RE.match(s)
    if m:
        p.quantity = _to_float(m.group("num"))
        if m.group("hi"):
            p.note_parts.insert(0, f"{m.group('num').strip()}–{m.group('hi')}")
        s = s[m.end():].strip()
    else:
        low = s.lower()
        for vague in VAGUE_AMOUNTS:
            if low.startswith(vague + " "):
                p.note_parts.insert(0, vague)
                s = s[len(vague):].strip()
                break
        else:
            first, _, rest = s.partition(" ")
            if first.lower() in NUMBER_WORDS and rest:
                p.quantity = float(NUMBER_WORDS[first.lower()])
                s = rest.strip()
                # "eine halbe Zitrone"
                second, _, rest2 = s.partition(" ")
                if second.lower() in ("halbe", "halber", "halbes", "half") and rest2:
                    p.quantity *= 0.5
                    s = rest2.strip()

    # unit: "200g" or "200 g" or "EL"
    um = re.match(r"^([A-Za-zÄÖÜäöüß]+\.?)(?=\s|$)", s)
    if um:
        tok = um.group(1).lower()
        if tok in UNIT_TOKENS or tok.rstrip(".") in UNIT_TOKENS:
            p.unit = UNIT_TOKENS.get(tok) or UNIT_TOKENS[tok.rstrip(".")]
            p.unit_token = um.group(1)
            s = s[um.end():].strip()
        elif tok in COUNT_TOKENS:
            s = s[um.end():].strip()
    s = re.sub(r"^(?:of|von)\s+", "", s, flags=re.I)  # "1 cup of flour"

    p.food = s.strip(" .,-–")
    return p


def split_combined(text: str) -> list[str]:
    """'Salz und Pfeffer' / 'Salt & pepper to taste' -> two ingredients (only without quantity)."""
    if re.match(r"^\s*[\d½⅓⅔¼¾]", text):
        return [text]
    m = re.match(r"^\s*([A-Za-zÄÖÜäöüß-]+)\s+(?:und|and|&|\+)\s+([A-Za-zÄÖÜäöüß-].*?)\s*$", text)
    if not m:
        return [text]
    first, second = m.group(1), m.group(2)
    # only a trailing note phrase is shared: "Salt & pepper to taste"; "Salz und schwarzer Pfeffer" is not
    low = second.lower()
    for phrase in NOTE_PHRASES:
        if low.endswith(" " + phrase):
            return [f"{first} {second[len(second) - len(phrase):]}", second]
    return [first, second]


# --------------------------------------------------------------------------
# Matching against Mealie
# --------------------------------------------------------------------------


def _singular_candidates(word: str) -> list[str]:
    w = word.lower()
    out = [w]
    for suffix in ("en", "n", "e", "s", "es"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            out.append(w[: -len(suffix)])
    if w.endswith("ies"):
        out.append(w[:-3] + "y")
    return out


class Resolver:
    """Maps ParsedIngredients onto Mealie unit/food objects, creating missing ones if allowed."""

    def __init__(
        self,
        units: list[dict],
        foods: list[dict],
        create_unit: Callable[[str, str | None, str | None], dict] | None = None,
        create_food: Callable[[str], dict] | None = None,
        translate: Callable[[str], str | None] | None = None,
    ) -> None:
        self.translate = translate
        # set per recipe: translates the final note (English recipes only), see translate_note()
        self.note_translate: Callable[[str], str] | None = None
        self.translated: list[tuple[str, str]] = []  # (original food, matched German food)
        self.create_unit = create_unit
        self.create_food = create_food
        self.created_units: list[str] = []
        self.created_foods: list[str] = []
        self._units: dict[str, dict] = {}
        self._foods: dict[str, dict] = {}
        for u in units:
            self._index_unit(u)
        for f in foods:
            self._index_food(f)

    def _index_unit(self, u: dict) -> None:
        keys = [u.get("name"), u.get("pluralName"), u.get("abbreviation"), u.get("pluralAbbreviation")]
        keys += [a.get("name") for a in u.get("aliases") or []]
        for k in keys:
            if k:
                self._units.setdefault(k.lower().rstrip("."), u)

    def _index_food(self, f: dict) -> None:
        keys = [f.get("name"), f.get("pluralName")] + [a.get("name") for a in f.get("aliases") or []]
        for k in keys:
            if k:
                self._foods.setdefault(k.lower(), f)

    # -- units ------------------------------------------------------------
    def unit(self, p: ParsedIngredient) -> dict | None:
        if not p.unit:
            return None
        name, plural, abbr = p.unit
        for key in (name, plural, abbr, p.unit_token):
            if key and key.lower().rstrip(".") in self._units:
                return self._units[key.lower().rstrip(".")]
        if self.create_unit:
            u = self.create_unit(name, plural, abbr)
            self._index_unit(u)
            self.created_units.append(name)
            return u
        return None

    # -- foods ------------------------------------------------------------
    def _lookup_food(self, phrase: str) -> dict | None:
        words = phrase.split()
        if not words:
            return None
        head, last = words[:-1], words[-1]
        for cand in _singular_candidates(last):
            key = " ".join([*map(str.lower, head), cand])
            if key in self._foods:
                return self._foods[key]
        return None

    def _match_existing(self, words: list[str], any_prefix: bool = False) -> tuple[dict | None, list[str]]:
        """Full phrase, then without leading adjectives ("kleine rote Zwiebel" -> "rote Zwiebel" -> "Zwiebel").
        German adjectives are lowercase before a capitalised noun; otherwise only known descriptors are dropped."""
        has_noun = any(w[:1].isupper() for w in words[1:])
        for i in range(len(words)):
            if i and not (any_prefix or words[i - 1].lower() in DESCRIPTORS
                          or (has_noun and words[i - 1][:1].islower())):
                break
            f = self._lookup_food(" ".join(words[i:]))
            if f:
                return f, [" ".join(words[:i])] if i else []
        return None, []

    def _match_translated(self, p: ParsedIngredient) -> tuple[dict | None, list[str]]:
        """Translate the whole line (more context than the bare word), accept only existing foods."""
        if not self.translate:
            return None, []
        translated = self.translate(p.original)
        if not translated:
            return None, []
        words = parse_ingredient(translated).food.split()
        if not words:
            return None, []
        # LibreTranslate output is often all lowercase, so capitalisation can't tell adjectives apart;
        # any leading word may go - only a hit on an existing food is accepted anyway.
        f, extra = self._match_existing(words, any_prefix=True)
        if not f:
            return None, []
        self.translated.append((p.food, f["name"]))
        return f, extra  # German leftovers from the translation, e.g. "gemahlenes"

    def food(self, p: ParsedIngredient) -> tuple[dict | None, list[str]]:
        """Return (food, extra note words)."""
        words = p.food.split()
        if not words:
            return None, []
        # 1) existing food in Mealie
        f, extra = self._match_existing(words)
        if f:
            return f, extra
        # 1b) English name of a common food -> German food in Mealie
        german = EN_DE_FOODS.get(" ".join(w.lower() for w in words if w.lower() not in DESCRIPTORS))
        if not german:
            for cand in _singular_candidates(" ".join(w.lower() for w in words if w.lower() not in DESCRIPTORS)):
                german = german or EN_DE_FOODS.get(cand)
        if german:
            dropped = [w for w in words if w.lower() in DESCRIPTORS]
            f = self._lookup_food(german)
            if f is None and self.create_food:
                f = self.create_food(german)
                self._index_food(f)
                self.created_foods.append(german)
            if f:
                return f, [" ".join(dropped)] if dropped else []
        # 1c) LibreTranslate, if configured
        f, extra = self._match_translated(p)
        if f:
            return f, extra
        # 2) unknown: strip known descriptors, create the rest
        dropped = []
        while len(words) > 1 and words[0].lower() in DESCRIPTORS:
            dropped.append(words.pop(0))
        name = " ".join(words)
        f = self._lookup_food(name)
        if f:
            return f, [" ".join(dropped)] if dropped else []
        if self.create_food:
            f = self.create_food(name[0].upper() + name[1:])
            self._index_food(f)
            self.created_foods.append(f["name"])
            return f, [" ".join(dropped)] if dropped else []
        return None, []

    def resolve(self, p: ParsedIngredient) -> dict:
        """Mealie RecipeIngredient fields (quantity/unit/food/note) for a parsed line."""
        unit = self.unit(p)
        food, extra = self.food(p)
        note_parts = [*extra, *p.note_parts]
        if p.unit and not unit:  # unknown unit and not allowed to create: keep it in the note
            note_parts.insert(0, p.unit_token or p.unit[0])
        if not food and p.food:  # unknown food and not allowed to create
            note_parts.insert(0, p.food)
        note = ", ".join(x for x in note_parts if x)
        if note and self.note_translate:
            note = self.note_translate(note)
        return {
            "quantity": p.quantity or 0,
            "unit": unit,
            "food": food,
            "note": note,
            "originalText": p.original,
        }


# --------------------------------------------------------------------------
# Ingredient notes: English -> German (glossary first, translator only for the rest)
# --------------------------------------------------------------------------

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
