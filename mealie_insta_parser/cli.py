"""Command line interface.

Examples:
    mealie-insta-parser parse-text caption.txt          # test the parser offline
    mealie-insta-parser run --dry-run                   # show what would change
    mealie-insta-parser run                             # update all unparsed Instagram recipes
    mealie-insta-parser run --slug my-recipe --force    # re-parse one recipe
    mealie-insta-parser watch --interval 300            # poll every 5 minutes
    mealie-insta-parser serve --port 8080               # HTTP service for Mealie webhooks
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .caption import better_name, extract_caption, parse_caption
from .mealie import MealieClient, MealieError, is_instagram
from .pipeline import RecipeProcessor, Status, format_parsed
from .server import DEFAULT_BULK_DELAY, ParserServer

DEFAULT_PORT = 8080


def cmd_parse_text(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    caption = extract_caption(text)
    parsed = parse_caption(caption)
    if args.json:
        from dataclasses import asdict
        print(json.dumps(asdict(parsed), ensure_ascii=False, indent=2))
    else:
        print(format_parsed(parsed, better_name(None, caption)))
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

    processor = RecipeProcessor(client, args)
    counts = processor.process_many(candidates)
    processor.save_caches()
    processor.report_usage()
    return counts[Status.UPDATED], counts[Status.SKIPPED], counts[Status.FAILED]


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


def cmd_serve(args: argparse.Namespace) -> int:
    import signal

    client = _client(args)  # also loads .env, so PORT may come from there
    args.slug = None
    port = args.port
    if port is None:
        try:
            port = int(os.environ.get("PORT") or DEFAULT_PORT)
        except ValueError:
            sys.exit(f"PORT ist keine gültige Portnummer: {os.environ['PORT']!r}")
    server = ParserServer(RecipeProcessor(client, args), host=args.host, port=port,
                          bulk_delay=args.bulk_delay)

    def on_sigterm(signum, frame):  # docker stop sends SIGTERM; shut down cleanly
        # A second SIGTERM/Ctrl+C during shutdown must not interrupt it with a traceback
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_sigterm)
    server.serve_forever()
    return 0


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

    ps = sub.add_parser("serve", help="HTTP-Dienst für Mealie-Benachrichtigungen (Webhook)")
    common(ps)
    ps.add_argument("--host", default="0.0.0.0", help="Adresse (Standard: 0.0.0.0)")
    ps.add_argument("--port", type=int, default=None, help=f"Port (Standard: PORT oder {DEFAULT_PORT})")
    ps.add_argument("--bulk-delay", type=float, default=DEFAULT_BULK_DELAY,
                    help=f"Wartezeit in s vor dem Durchlauf nach einem Massenimport (Standard: {DEFAULT_BULK_DELAY:g})")
    ps.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
