# SearchRecipeOnWeb

Searches meal recipes on the web with the [DDGS](https://github.com/deedy5/ddgs)
metasearch library and saves each recipe as a structured JSON file.

The tool targets Hungarian recipe sites by default (`region="hu-hu"`), extracts
the recipe from the page's schema.org JSON-LD first, and falls back to an
OpenRouter LLM only when JSON-LD is missing or incomplete. Without an API key
the JSON-LD path works on its own.

**Version:** `0.1.1` (see `VERSION` and `CHANGELOG.md`). Check it with
`recipe_search.py --version` or `recipe_query.py --version`.

## Prerequisites

- **Windows** with Command Prompt (`cmd.exe`) — the project targets
  `win32` and `setup.bat` is a Windows batch script.
- **Python 3.12 or newer** on `PATH`, discoverable either via the
  `py` launcher (`py -3`) or as `python` — `setup.bat` checks both and
  fails with a clear message if neither is found. Download:
  <https://www.python.org/downloads/> (tick *"Add python.exe to PATH"*
  during install if you use `python` directly).
- **Internet access** — dependencies are downloaded from PyPI during
  setup, and web searches/page downloads need the network at runtime.
- **Git** (any recent version) — only if you cloned the repository or
  want version control; not required to run the tools.

Optional, only for the LLM features (extraction fallback, ingredient
structuring, collection ranking — everything else works without it):

- An **OpenRouter API key** in the `TESTWSAPIKEY` environment variable
  (see *Optional: LLM fallback* below).

## Setup

The project always runs inside a Python virtual environment (`.venv`).
`setup.bat` (committed in this repository) creates or reuses `.venv`,
upgrades `pip`, installs everything from `requirements.txt`
(pinned `ddgs==9.16.1`, `openai`, `pydantic`), and verifies the
installation by importing the packages:

```bat
setup.bat
.venv\Scripts\activate
```

Useful variants:

```bat
setup.bat --recreate   delete .venv and rebuild it from scratch
setup.bat --help       show the script's built-in help
```

Manual equivalent (what `setup.bat` does under the hood):

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Optional: LLM fallback

Set your OpenRouter key in the `TESTWSAPIKEY` environment variable (the
standard `OPENROUTER_API_KEY` is also accepted). Optionally, a project-root
`.env` file (see `.env.example`) can supply `OPENROUTER_MODEL` — and the key
too; real environment variables always take precedence over `.env`:

```bat
setx TESTWSAPIKEY "sk-or-..."
set OPENROUTER_MODEL=openai/gpt-4o-mini
```

## Usage

```bat
.venv\Scripts\python.exe recipe_search.py "csirkepaprikás" --count 5
```

### Boolean queries

The query may use logical operators: `&` AND, `|` OR, `!` NOT,
parentheses for grouping, and `"quoted phrases"`. Adjacent words are
implicitly AND-ed; precedence is `!` > `&` > `|`. Matching is
accent-insensitive, and Hungarian suffix variants count as the same
word (`keverős` also finds `kevert`).

```bat
.venv\Scripts\python.exe recipe_search.py "(\"keverős\" & \"egyszerű\") & \"sütemény\"" --count 5
.venv\Scripts\python.exe recipe_search.py "torta | sütemény & !csokis" --count 5
.venv\Scripts\python.exe recipe_search.py "\"csirke leves\" recept" --count 3
```

The expression is expanded to disjunctive normal form — one AND-only
engine query per `OR` branch (e.g. `(keverős | egyszerű) & (sütemény |
desszert)` becomes four searches: `keverős sütemény`, `keverős
desszert`, `egyszerű sütemény`, `egyszerű desszert`, each also carrying
the automatic `recept` term) — because flattening `OR` into a single
engine query loses the grouping and returns unrelated one-term pages.
Results are merged round-robin, ranked by boolean relevance of the
title/snippet, and relevant links from listing pages are processed
before unrelated remaining hits. The expression is then enforced
exactly on each fetched recipe (name, description, keywords,
ingredients, instructions, plus the listing-page title a recipe was
discovered from) before it is saved. Non-matching recipes are skipped
and logged as `filtered` in the manifest, and more candidates are
examined so `--count` remains the number of *saved* recipes. A plain
query without any boolean symbols behaves exactly as before.

Each processed hit produces one JSON file in `recipes/` plus a run manifest
`recipes/index.json` (saved/partial/failed hits with source URL, extraction
method and error where applicable).

| Switch | Default | Meaning |
|---|---|---|
| `query` | — | dish name or boolean expression, e.g. `csirkepaprikás` or `("keverős" & "egyszerű") & "sütemény"` |
| `-n, --count` | 5 | number of recipes to save; listing pages are followed to individual recipes |
| `-r, --region` | `hu-hu` | DDGS region code (`us-en`, `hu-hu`, …) |
| `-o, --out` | `recipes` | output directory |
| `--model` | env / default | OpenRouter model for the LLM fallback |
| `--no-llm` | off | disable the LLM fallback (JSON-LD only) |
| `--no-structure` | off | skip LLM ingredient structuring |
| `--no-recept-suffix` | off | do not append ` recept` to the search query |
| `--backend` | `auto` | DDGS backend(s), comma-delimited |
| `--timeout` | 15 | HTTP timeout in seconds |
| `--proxy` | — | proxy URL, e.g. `socks5h://127.0.0.1:9150` |
| `--verbose` | off | print AI connection URL + model at startup, every AI request (URL, model, full messages) and token usage per call and in total |
| `--version` | — | print the project version (`VERSION` file) and exit |

## Output example

```json
{
  "name": "Csirkepaprikás galuskával",
  "prep_time_minutes": 20,
  "cook_time_minutes": 40,
  "total_time_minutes": 60,
  "yield": "4 adag",
  "ingredients": ["50 dkg csirkemell", "2 fej vöröshagyma"],
  "structured_ingredients": [
    {"name": "csirkemell", "amount": 50.0, "unit": "dkg", "note": null, "raw": "50 dkg csirkemell"}
  ],
  "instructions": ["A hagymát apróra vágjuk…"],
  "language": "hu",
  "source_url": "https://…",
  "extraction_method": "json-ld",
  "fetched_at": "2026-12-11T10:30:00+01:00"
}
```

Times are whole minutes converted from ISO 8601 (`PT1H30M`). Source metadata
(`source_url`, `extraction_method`, `fetched_at`) is always present.

When the LLM is enabled, each saved recipe also gets
`structured_ingredients` (name/amount/unit/note per line, with the original
raw line preserved) — disable with `--no-structure`.

## Searching your saved recipes

`recipe_query.py` searches the local `recipes\` collection (no web search):

```bat
.venv\Scripts\python.exe recipe_query.py --list
.venv\Scripts\python.exe recipe_query.py --keyword leves
.venv\Scripts\python.exe recipe_query.py --ingredient csirke --max-minutes 60
.venv\Scripts\python.exe recipe_query.py "vegetarian soups under 40 minutes"
.venv\Scripts\python.exe recipe_query.py --show frankfurti
```

A positional question is ranked by the LLM when a key is configured
(`--no-llm` forces plain keyword search). `--show` prints one recipe in
full, including the structured ingredient table.

Both tools accept `--verbose`: it prints the AI connection URL and
model at startup and every AI request and token usage during the run.
Every completed run (verbose or not) ends with an *Obtained recipes*
list giving each recipe's name and file name.

## Project layout

```text
VERSION               project version (semantic versioning; single source of truth)
CHANGELOG.md          release history (Keep a Changelog format)
recipe_search.py      CLI entry point (web search + save)
recipe_query.py       CLI entry point (search the saved collection)
recipe/
  boolean_query.py    Boolean query parser (& | ! ( ) "phrases"), engine translation, exact recipe filter
  schema.py           Pydantic Recipe model, duration conversion
  jsonld.py           ld+json extraction and mapping onto the schema
  search.py           DDGS wrapper (text search + extract download + link following)
  llm_fallback.py     OpenRouter client (extraction fallback + ingredient structuring)
  storage.py          slug generation, JSON writing, index.json manifest
tests/test_offline.py offline parser/storage checks (no network)
requirements.txt      ddgs, openai, pydantic — kept updated, installed into .venv
setup.bat             virtual-environment generator (create/reuse .venv, install requirements)
.env.example          sample .env settings (OPENROUTER_MODEL; key via TESTWSAPIKEY env var)
LICENSE               MIT license
```

## Tests

```bat
.venv\Scripts\python.exe tests\test_offline.py
.venv\Scripts\python.exe recipe_search.py "csirkepaprikás" --count 3
```
