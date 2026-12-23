# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A stdlib-only Python CLI (no dependencies, no AI) that fixes Instagram-reel recipes in a Mealie instance. Mealie's OpenGraph fallback puts the whole caption into `description` and leaves "Could not detect ingredients/instructions" placeholders. This tool reads those recipes via the Mealie REST API, parses the caption heuristically, and PATCHes back structured ingredients, steps, servings, times and notes. The target Mealie install is German: CLI output, help texts, note titles (e.g. `Original-Caption`), and canonical unit/food names are German. Code comments are English.

## Commands

```bash
# All tests (unittest, no pytest)
python3 -m unittest discover -s tests

# Single file / single test
python3 -m unittest tests.test_caption
python3 -m unittest tests.test_ingredients.TestParseIngredient.test_quantities

# Try the caption parser offline (no Mealie needed); --json dumps the ParsedRecipe
python3 -m mealie_insta_parser parse-text caption.txt

# Against Mealie (needs MEALIE_URL + MEALIE_TOKEN, read from env or ./.env)
python3 -m mealie_insta_parser run --dry-run
python3 -m mealie_insta_parser run --slug <slug> --force
python3 -m mealie_insta_parser watch --interval 300

# HTTP service for Mealie notifier/recipe action (Docker CMD; takes the run flags too)
python3 -m mealie_insta_parser serve --port 8080 --bulk-delay 10
```

`--dry-run` never writes and simulates unit/food creation (created objects get `id: None`, shown as "(neu)"). There is no linter or formatter configured.

## Architecture

Pipeline: `process()` in `cli.py` selects candidates and hands each one to `RecipeProcessor.process()` (`pipeline.py`). The processor gets a frozen `ProcessOptions` (built from the flags by `cli._options()`; `pipeline.py` knows nothing of argparse); `force` is not an option but an argument per call. `RecipeProcessor.process()` returns a `RecipeResult`: `status` is a `Status` (updated / skipped / failed), `reason` a `SkipReason` (set only when skipped), `error` the message (set only when failed). A processor can be kept alive across many recipes (shared `Translation` and Resolver); `save_caches()` may be called after each one.

The processor only orchestrates: fetch the full recipe → `rebuild_recipe()` (`rebuild.py`) → print → PATCH → `RecipeResult`. `rebuild.py` (the recipe rebuild) holds every rule about what becomes of a recipe: steps 1, 2 (caption choice), 5 below and all `Original-Caption` rules (constant `CAPTION_NOTE_TITLE`). `rebuild_recipe(recipe, *, translation, resolver, force, keep_name, caption_note)` returns a `SkipReason` or a `Rebuild` (`payload`, `parsed`, `name`, `view`); it does no HTTP and prints nothing. `resolver` is a factory, called only once the recipe is not skipped, so skipped recipes never load units/foods. Its only side effect is unit/food creation through that Resolver. The processor maps each `SkipReason` to its German message.

1. **Select** (`rebuild.py`): `is_instagram()` checks `orgURL`; `needs_parsing()` is true only when ingredients and steps are all placeholders. `--force` skips that check.
2. **Caption** (`caption.py`): `extract_caption()` gets the text from `description`. On re-parse, the stored `Original-Caption` note wins (the last non-empty one), because the description was already overwritten on the first run; that choice is made in `rebuild.py`, `extract_caption()` only knows the description. `parse_caption()` returns a `ParsedRecipe` (ingredients with optional section titles, steps, notes, servings/times). For bilingual captions `german_part()` first picks the German version (both versions must parse as recipes and be separated by a blank/decoration line); `rebuild_recipe()` parses, names and translates from that part, the `Original-Caption` note keeps the full caption. Interleaved recipes (bulleted ingredients with unbulleted steps between them) are collected into one ingredient list, and each step is prefixed with the ingredients listed right before it. Pure, heuristic: header matching, ingredient scoring, step detection, promo/hashtag/emoji stripping. `ParsedRecipe.ok` false means the recipe is left untouched.
3. **Translate** (optional, `translate.py`): one `Translation` per processor (`RecipeProcessor(client, options, translation=None)`; default `Translation.from_env(options.translate)`, reading `TRANSLATE_URL`, `TRANSLATE_STEPS`, `TRANSLATE_TARGET`, `TRANSLATE_API_KEY`, `MYMEMORY_EMAIL`; `--no-translate` gives a disabled one). It owns the two adapters, `MyMemoryTranslator` (only with `TRANSLATE_STEPS=1`) and LibreTranslate `Translator` (only with `TRANSLATE_URL`), their caches (`Cache`, files `translations.json`/`mymemory.json` under `~/.cache/mealie-insta-parser/`, keys unchanged) and their outages. `Translation.for_recipe(caption)` is the only place that decides by language: it runs `detect_language()` (local heuristic) and returns a `RecipeTranslation`, the per-recipe view. For English recipes the view translates `text()` (steps, name, description, section titles, tips via `apply()`: MyMemory, else LibreTranslate, else the original; only with MyMemory configured), `food()` (whole ingredient line, LibreTranslate), `dictionary_food()` (the built-in `EN_DE_FOODS` dictionary, no service needed) and `note()` (`NOTE_GLOSSARY` first, then LibreTranslate); for German/unclear recipes and with `--no-translate` it does nothing (`text`/`note` return their input, `food`/`dictionary_food` return None). The dictionary must stay English-only: in a German recipe "Paprika" is the vegetable, not "Paprikapulver". It also collects this recipe's `matches` (the "übersetzt:" lines) and `chars_sent`. Error contract: adapters raise `TranslationUnavailable` on an outage and keep raising until `reset_failure()`; LibreTranslate's `None` only means "already German". `Translation`/`RecipeTranslation` never raise and warn once per outage. `Translation.new_job()` resets outages (per run in `run`, per interval in `watch`, per job in `serve`, so at most one failed request per service and job); `save()` writes every configured cache; `usage()` returns `(chars, MyMemoryTranslator.daily_limit)` for the MyMemory line the caller prints. The view calls only `Translation.text()`/`phrase()`, never the adapters.
4. **Ingredients** (`ingredients.py`): `parse_ingredient()` (pure) splits a line into quantity/unit/food/note parts. `split_combined()` splits lines like "Salz und Pfeffer" into separate ingredients. `Resolver` matches against Mealie's unit and food lists in this order: existing name/plural/alias (also singularised, with leading descriptors dropped), then the built-in `EN_DE_FOODS` dictionary via `view.dictionary_food()` (English recipes only; a dictionary hit may create the German food), then LibreTranslate via the recipe's `RecipeTranslation` (`resolve(p, view)`, passed through `build_patch()`/`build_ingredients()`; the view also translates the final note and gets `record_match()` per LibreTranslate hit, not per dictionary hit). The Resolver holds no per-recipe state and decides nothing by language; without a view (`view=None`) it uses neither the dictionary nor LibreTranslate. A translation is used only if it hits an existing food; otherwise the food is created under its original name. Missing units/foods are created through callbacks injected by `MealieClient.resolver()`; with `--no-create`, unknowns stay in the note.
5. **Patch** (`rebuild.py`): `build_patch()` builds the PATCH payload. It only fills servings/yield/times when the recipe has none and appends parsed notes. `Original-Caption` notes: with `caption_note`, all old ones are dropped (so `--force` doesn't duplicate them) and exactly one new one is appended; without it (`--no-caption-note`), no new note is created: the note the caption came from (the last non-empty one) stays at its position, all other `Original-Caption` notes are dropped. Parsed notes get the title marker ` (aus Caption)` (`PARSED_NOTE_MARKER`; untitled: just `aus Caption`); a re-parse drops every marked note, plus unmarked ones identical to a new parsed note (from runs before the marker), and appends the new ones before the `Original-Caption` note. Unmarked notes belong to the user (`docs/adr/0002-markierte-caption-notizen.md`).

### Event mode (`serve`, `server.py`)

`serve` is the Docker mode; Mealie triggers it, there is no polling and no catch-up on start (see `docs/adr/0001-event-getrieben-statt-polling.md`). HTTP handlers only turn the payload into `Job`s and answer 202; one `Worker` thread runs jobs in order through a single long-lived `RecipeProcessor` (`RecipeProcessor.new_job()` per job: Resolver rebuilt, so unit/food changes in Mealie are seen, and translator outages reset), logs any exception and keeps going, saving caches after each job. Results go only to the logs (German), one line per job outcome; failures to stderr like in `run`. Requests: unknown path → 404 before the body is read, missing/invalid `Content-Length` → 411/400, body over 1 MiB → 413. Port: `--port`, else env `PORT`, else 8080.

Shutdown (`docker stop`: SIGTERM, 10 s grace): stop accepting, finish only the current job (the bulk delay and a running bulk pass are cut short), log and drop queued jobs, save caches. Jobs arriving after shutdown began are dropped with a log line and answered 503. A second SIGTERM is ignored.

- `POST /webhook` (notifier, Apprise `json://`): only `recipe_created` is acted on; every other event is ignored, as a loop guard against the `recipe_updated` our own PATCH triggers. With `document_data.recipe_slug` → one recipe, unforced. Without a slug (bulk import) → an `ALL` job that waits `--bulk-delay` seconds, then processes all unparsed Instagram recipes (always unforced). `serve` accepts `--force` only for old setups (hidden, no effect): every job decides `force` itself.
- `POST /import` (Mealie import hook, `RECIPE_IMPORT_HOOK_URL` in the Mealie fork; `docs/adr/0003-synchroner-import-hook.md`): the only synchronous route. Body `{"slug", "orgURL", ...}`; a non-Instagram `orgURL` is answered `skipped` at once without asking Mealie. Otherwise one unforced RECIPE job carrying a `Reply` goes through the same queue; the handler waits up to `--import-timeout` (default 110 s, below Mealie's 120 s) and answers 200 `{"status": "updated"|"skipped"|"failed", "message": <German>}` (Mealie shows `message` as a warning on `failed`). `_reply_for()` maps a `RecipeResult`: NO_CAPTION/NO_INGREDIENTS count as `failed` (the user should learn the recipe was not parsed), ALREADY_PARSED as `skipped`. Worker handlers return a `Reply`; the loop finishes the job's reply from it, on an exception, and (as a fallback) always in `finally`; dropped jobs finish theirs as failed, so no request waits forever. On timeout the job keeps running.
- `POST /reparse` (recipe action, type POST): `content.slug` → one recipe, forced (re-parses from the `Original-Caption` note).
- `GET /status`: Docker healthcheck.

No auth: the service is only reachable inside the Compose network. To add a route, add `path -> fn(body) -> list[Job]` to `ParserServer.routes` (raise `BadRequest` for 400); for a new job kind, add a `JobKind` member and register its handler in `Worker._handlers`. Docker files: `Dockerfile` (`ENTRYPOINT mealie-insta-parser`, `CMD serve`, cache in volume `/cache`), `docker-compose.example.yml`, `.env.example`; operator setup is in README, section „Docker“.

`MealieClient` (`mealie.py`) is a thin `urllib` wrapper and holds no recipe rules; `MealieClient.resolver()` only wires a Resolver to its HTTP calls. `Resolver` is built lazily once per run (per job in `serve`, via `RecipeProcessor.new_job()`); everything that depends on a recipe's language lives in its `RecipeTranslation`.

## Tests

Tests use `unittest` only. `test_translation.py` tests `Translation`/`RecipeTranslation` with fake adapters (`FakeMyMemory`, `FakeLibre`), which pipeline tests reuse by passing `RecipeProcessor(..., translation=Translation(...))` instead of patching env vars. Adapter tests (`test_translate.py`, `test_mymemory.py`) start a local `http.server` fake of LibreTranslate/MyMemory on port 0, with temp cache files. `tests/fake_mealie.py` provides `FakeMealie`, a threaded fake of the Mealie REST API (recipes, units, foods; records PATCH/POST; `fail(slug)` forces errors, `slow(slug, s)` delays answers, `replace_foods()` swaps the food list) plus `instagram_recipe()`/`parsed_recipe()` builders; use it for any test that talks to Mealie. `test_rebuild.py` tests the recipe rebuild with plain dicts (no `FakeMealie`): pass `Translation()` (disabled) and `resolver=lambda: None` or a `Resolver` built from lists. No test needs a real Mealie or network access.

## Constraints

- Keep the package stdlib-only (`dependencies = []` in `pyproject.toml`). Minimum Python is 3.11 (`enum.StrEnum`).
- `.env` holds real credentials and is gitignored.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues (`Fischjoghurt/mealie-insta-parser`) via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
