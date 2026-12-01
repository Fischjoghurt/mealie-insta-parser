"""Command line interface.

Examples:
    mealie-insta-parser parse-text caption.txt          # test the parser offline
    mealie-insta-parser run --dry-run                   # show what would change
    mealie-insta-parser run                             # update all unparsed Instagram recipes
    mealie-insta-parser run --slug my-recipe --force    # re-parse one recipe
    mealie-insta-parser watch --interval 300            # poll every 5 minutes
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .caption import ParsedRecipe, better_name, extract_caption, parse_caption
from .ingredients import translate_note
from .translate import detect_language, translate_recipe
from .mealie import MealieClient, MealieError, build_patch, is_instagram, needs_parsing


def _format_ingredient(item: dict) -> str:
    q = item.get("quantity") or 0
    qty = (f"{q:g}" if q else "").rjust(5)
    unit = (item.get("unit") or {}).get("name") or ""
    food = item.get("food") or {}
    food_s = (food.get("name") or "") + (" (neu)" if food and not food.get("id") else "")
    note = f"  [{item['note']}]" if item.get("note") else ""
    return f"{qty} {unit:<12} {food_s}{note}"


def _format(parsed: ParsedRecipe, name: str | None = None, ingredients: list[dict] | None = None) -> str:
    out = []
    if name:
        out.append(f"Name:        {name}")
    if parsed.yield_text:
        out.append(f"Portionen:   {parsed.yield_text}")
    for label, v in (("Vorbereitung", parsed.prep_time), ("Kochzeit", parsed.perform_time), ("Gesamtzeit", parsed.total_time)):
        if v:
            out.append(f"{label + ':':<13}{v}")
    if parsed.description:
        out.append("Beschreibung:\n  " + parsed.description.replace("\n", "\n  "))
    if ingredients is not None and any(i.get("food") or i.get("unit") for i in ingredients):
        out.append(f"Zutaten ({len(ingredients)}):  Menge | Einheit | Lebensmittel  [Notiz]")
        for item in ingredients:
            if item.get("title"):
                out.append(f"  [{item['title']}]")
            out.append(f"  {_format_ingredient(item)}")
    else:
        out.append(f"Zutaten ({len(parsed.ingredients)}):")
        for ing in parsed.ingredients:
            if ing.title:
                out.append(f"  [{ing.title}]")
            out.append(f"  - {ing.text}")
    out.append(f"Schritte ({len(parsed.steps)}):")
    for i, st in enumerate(parsed.steps, 1):
        if st.title:
            out.append(f"  [{st.title}]")
        out.append(f"  {i}. {st.text}")
    if parsed.notes:
        out.append("Notizen:")
        for title, text in parsed.notes:
            out.append(f"  * {title}: " + text.replace("\n", "\n    "))
    return "\n".join(out)


def cmd_parse_text(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    caption = extract_caption(text)
    parsed = parse_caption(caption)
    if args.json:
        from dataclasses import asdict
        print(json.dumps(asdict(parsed), ensure_ascii=False, indent=2))
    else:
        print(_format(parsed, better_name(None, caption)))
    return 0 if parsed.ok else 1


def _load_dotenv(path: str = ".env") -> None:
    """Read KEY=VALUE lines from .env into os.environ (existing env vars win)."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.removeprefix("export ").partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))
    except FileNotFoundError:
        pass


def _client(args: argparse.Namespace) -> MealieClient:
    _load_dotenv()
    url = args.url or os.environ.get("MEALIE_URL")
    token = args.token or os.environ.get("MEALIE_TOKEN")
    if not url or not token:
        sys.exit("MEALIE_URL und MEALIE_TOKEN müssen gesetzt sein (oder --url/--token).")
    return MealieClient(url, token)


def process(client: MealieClient, args: argparse.Namespace) -> tuple[int, int, int]:
    """Returns (updated, skipped, failed)."""
    if args.slug:
        candidates = [client.get_recipe(s) for s in args.slug]
    else:
        candidates = [r for r in client.iter_recipes() if is_instagram(r)]

    updated = skipped = failed = 0
    resolver = None
    libre = _translator(args)  # one instance: shares its cache between food matching and fallback
    text_translator = _text_translator(args, libre)
    for summary in candidates:
        slug = summary["slug"]
        try:
            recipe = summary if "recipeIngredient" in summary else client.get_recipe(slug)
            if not args.force and not needs_parsing(recipe):
                skipped += 1
                if args.verbose:
                    print(f"= {slug}: hat bereits Zutaten/Schritte, übersprungen")
                continue

            caption = extract_caption(recipe.get("description"), recipe.get("name"))
            # When re-parsing (--force) the description was already replaced; use the stored original
            for note in recipe.get("notes") or []:
                if note.get("title") == "Original-Caption" and note.get("text"):
                    caption = note["text"]
            if not caption:
                print(f"! {slug}: keine Beschreibung vorhanden")
                skipped += 1
                continue

            parsed = parse_caption(caption)
            if not parsed.ok:
                print(f"! {slug}: keine Zutaten erkannt, nicht verändert")
                skipped += 1
                continue

            new_name = None if args.keep_name else better_name(recipe.get("name"), caption)
            lang = detect_language(caption)
            translated_info = ""
            if text_translator and lang == "en":
                before = text_translator.primary.chars_sent if text_translator.primary else 0
                new_name = translate_recipe(parsed, new_name, text_translator)
                sent = (text_translator.primary.chars_sent if text_translator.primary else 0) - before
                translated_info = f", übersetzt (en→de, {sent} Zeichen an MyMemory)"
            # don't duplicate the Original-Caption note on --force
            recipe_for_patch = dict(recipe)
            recipe_for_patch["notes"] = [n for n in recipe.get("notes") or [] if n.get("title") != "Original-Caption"]
            if resolver is None and not args.no_structure:
                resolver = client.resolver(dry_run=args.dry_run, create=not args.no_create,
                                           translate=libre)
            if resolver:
                # English recipe: notes like "to taste" -> "nach Geschmack" (glossary, then LibreTranslate)
                resolver.note_translate = (
                    (lambda note: translate_note(note, libre)) if lang == "en" and not args.no_translate else None
                )
            payload = build_patch(recipe_for_patch, parsed, caption, new_name,
                                  keep_caption=not args.no_caption_note, resolver=resolver)

            print(f"{'~' if args.dry_run else '✓'} {slug}: {len(payload['recipeIngredient'])} Zutaten, "
                  f"{len(parsed.steps)} Schritte{translated_info}")
            for orig, german in resolver.translated if resolver else []:
                print(f"  übersetzt: {orig} → {german}")
            if resolver:
                resolver.translated.clear()
            if args.dry_run or args.verbose:
                print("  " + _format(parsed, new_name, payload["recipeIngredient"]).replace("\n", "\n  "))
            if not args.dry_run:
                client.patch_recipe(slug, payload)
            updated += 1
        except MealieError as e:
            print(f"✗ {slug}: {e}", file=sys.stderr)
            failed += 1
    if text_translator:
        text_translator.save()  # saves MyMemory and LibreTranslate caches
        if text_translator.primary and text_translator.primary.chars_sent:
            limit = "50.000" if text_translator.primary.email else "5.000"
            print(f"MyMemory: {text_translator.primary.chars_sent} Zeichen in diesem Lauf (Tageslimit ca. {limit})")
    elif libre:
        libre.save()
    return updated, skipped, failed


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "ja", "on")


def _text_translator(args: argparse.Namespace, libre=None):
    """MyMemory for steps/name/description if TRANSLATE_STEPS is on; LibreTranslate as fallback."""
    if args.no_translate or not _env_flag("TRANSLATE_STEPS"):
        return None
    from .translate import MyMemoryTranslator, TextTranslator
    target = os.environ.get("TRANSLATE_TARGET", "de")
    primary = MyMemoryTranslator(email=os.environ.get("MYMEMORY_EMAIL") or None, target=target)
    return TextTranslator(primary, fallback=libre)


def _translator(args: argparse.Namespace):
    """LibreTranslate client if TRANSLATE_URL is configured, else None."""
    url = os.environ.get("TRANSLATE_URL")
    if not url or args.no_translate:
        return None
    from .translate import Translator
    return Translator(url, target=os.environ.get("TRANSLATE_TARGET", "de"),
                      api_key=os.environ.get("TRANSLATE_API_KEY") or None)


def cmd_run(args: argparse.Namespace) -> int:
    client = _client(args)
    try:
        u, s, f = process(client, args)
    except MealieError as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2
    verb = "würden aktualisiert" if args.dry_run else "aktualisiert"
    print(f"\n{u} {verb}, {s} übersprungen, {f} fehlgeschlagen")
    return 1 if f else 0


def cmd_watch(args: argparse.Namespace) -> int:
    client = _client(args)
    args.slug = None
    print(f"Prüfe alle {args.interval}s auf neue Instagram-Rezepte …", flush=True)
    while True:
        try:
            u, _, f = process(client, args)
            if u or f:
                print(f"{u} aktualisiert, {f} fehlgeschlagen", flush=True)
        except MealieError as e:
            print(f"Fehler: {e}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mealie-insta-parser", description="Parst Instagram-Captions in Mealie zu Zutaten und Schritten.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pt = sub.add_parser("parse-text", help="Caption aus Datei/stdin parsen (offline, zum Testen)")
    pt.add_argument("file", nargs="?", default="-")
    pt.add_argument("--json", action="store_true")
    pt.set_defaults(func=cmd_parse_text)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--url", help="Mealie-URL (oder MEALIE_URL)")
        sp.add_argument("--token", help="API-Token (oder MEALIE_TOKEN)")
        sp.add_argument("--dry-run", action="store_true", help="nichts schreiben, nur anzeigen")
        sp.add_argument("--force", action="store_true", help="auch Rezepte mit vorhandenen Zutaten neu parsen")
        sp.add_argument("--keep-name", action="store_true", help="Rezeptnamen nicht ändern")
        sp.add_argument("--no-caption-note", action="store_true", help="Original-Caption nicht als Notiz speichern")
        sp.add_argument("--no-create", action="store_true",
                        help="keine neuen Lebensmittel/Einheiten in Mealie anlegen (Unbekanntes landet in der Notiz)")
        sp.add_argument("--no-translate", action="store_true",
                        help="LibreTranslate nicht verwenden, auch wenn TRANSLATE_URL gesetzt ist")
        sp.add_argument("--no-structure", action="store_true",
                        help="Zutaten nur als Freitext speichern, ohne Menge/Einheit/Lebensmittel")
        sp.add_argument("-v", "--verbose", action="store_true")

    pr = sub.add_parser("run", help="Instagram-Rezepte in Mealie einmalig verarbeiten")
    common(pr)
    pr.add_argument("--slug", action="append", help="nur dieses Rezept (mehrfach möglich)")
    pr.set_defaults(func=cmd_run)

    pw = sub.add_parser("watch", help="regelmäßig neue Instagram-Rezepte verarbeiten")
    common(pw)
    pw.add_argument("--interval", type=int, default=300)
    pw.set_defaults(func=cmd_watch)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
