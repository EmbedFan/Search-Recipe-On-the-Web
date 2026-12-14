# Plan: Recipe search on the web with DDGS, saving recipes as JSON

## Goal

Command-line tool: given a Hungarian dish name, it finds the recipe on the
internet (using the DDGS metasearch library), downloads the pages of the best
hits, extracts the recipe in structured form, and saves each recipe into its
own JSON file.

Example:

```bat
.venv\Scripts\python.exe recipe_search.py "csirkepaprikás" --count 5
```

## Decisions (accepted)

| Topic | Decision |
|---|---|
| DDGS usage | Python library: `from ddgs import DDGS`; the own script calls the `text()` / `extract()` methods |
| Processing | Hybrid: first schema.org JSON-LD from the HTML; if missing/incomplete, OpenRouter LLM fallback |
| Language/region | Hungarian: `region="hu-hu"`, Hungarian queries and pages, recipe JSON content in Hungarian |
| Input | Single-query CLI (`recipe_search.py "csirkepaprikás"`) |
| Runtime environment | Always run inside a Python virtual environment; the development venv is `.venv`, and dependencies are maintained in `requirements.txt` |

## Current state (verified)

- `.venv` Python 3.13.16 with `ddgs 9.16.1` installed (from the
  `ddgs-install\ddgs-9.16.1` wheel); the `ddgs.exe` CLI is also available.
- The project has no own code, schema, or LLM client yet — greenfield development.
- The installed DDGS API (verified from the wheel source):
  - `DDGS(proxy=None, timeout=5)` — the default 5-second timeout is too short
    for page downloads, so the plan uses `timeout=15`.
  - `DDGS().text(query, region="hu-hu", safesearch="moderate", max_results=..., backend="auto")`
    → `{"title", "href", "body"}` hits (DDGS already deduplicates and ranks by
    relevance). The engines split the region code as `country-language`
    (Bing/Brave/Google), and DuckDuckGo accepts the `hu-hu` code — so `hu-hu`
    is a good default.
  - `DDGS().extract(url, fmt="text")` → raw HTML (needed for JSON-LD),
    `fmt="text_markdown"` → cleaned Markdown (needed for the LLM fallback).
    Raises `DDGSException` on a non-200 response.

## Data flow

1. **CLI input** — query (+ optional switches: number of hits, region, output
   folder, model, `--no-llm`).
2. **Search** — `DDGS(timeout=15).text(query + " recept", region="hu-hu", max_results=...)`.
   The `" recept"` suffix (Hungarian for "recipe") improves hit quality and can
   be disabled with a switch.
3. **Hit filtering** — deduplication by URL (the DDGS result list is already
   ranked); the run uses per-hit error handling: one failing page does not
   stop the others.
4. **Page download** — `extract(url, fmt="text")` raw HTML.
5. **JSON-LD processing** — find the `@type: Recipe` object among the
   `application/ld+json` blocks (must handle both `@graph` form and list
   form), then map it onto the own recipe schema.
6. **LLM fallback** — only if there is no JSON-LD, or ingredients/instructions
   are missing: the `extract(url, fmt="text_markdown")` content goes to the
   OpenRouter model (OpenAI-compatible API,
   `base_url="https://openrouter.ai/api/v1"`), with the target JSON schema
   attached to the prompt; Pydantic validation after the response, 1 corrective
   retry on failure. Without an API key, the JSON-LD path still works.
7. **Saving** — each recipe as a separate JSON file (`recipes/<slug>.json`,
   UTF-8, `ensure_ascii=False`), plus a `recipes/index.json` manifest (name,
   file name, source URL, extraction method, timestamp, any errors).

## Recipe JSON schema (draft)

```json
{
  "name": "Csirkepaprikás galuskával",
  "description": "Hagyományos magyar recept …",
  "image": "https://…/kep.jpg",
  "prep_time_minutes": 20,
  "cook_time_minutes": 40,
  "total_time_minutes": 60,
  "yield": "4 adag",
  "ingredients": ["50 dkg csirkemell", "2 fej vöröshagyma", "…"],
  "instructions": ["A hagymát apróra vágjuk…", "…"],
  "keywords": ["csirkepaprikás", "magyar"],
  "language": "hu",
  "source_url": "https://…",
  "source_title": "…",
  "query": "csirkepaprikás",
  "extraction_method": "json-ld",
  "fetched_at": "2026-12-11T10:30:00+01:00"
}
```

Notes on the schema:

- Durations are converted from ISO 8601 (`PT1H30M`) to whole minutes;
  `null` if not parseable.
- `recipeInstructions` in schema.org can take many forms (plain text, list,
  `HowToStep`, `HowToSection`) — all normalized to `list[str]`.
- Source metadata (`source_url`, `extraction_method`, `fetched_at`) is
  required on every recipe, so provenance can always be checked afterwards.

## File structure (plan)

```text
recipe_search.py      CLI entry point (argparse) + pipeline orchestration
recipe/
  __init__.py
  schema.py           Pydantic Recipe model, duration conversion
  jsonld.py           extracting ld+json blocks from HTML, mapping onto the schema
  search.py           DDGS wrapper: text() search + extract() download
  llm_fallback.py     OpenRouter client (only for incomplete JSON-LD)
  storage.py          slug generation, JSON writing, index.json manifest
requirements.txt      ddgs, openai, pydantic (kept updated; installed into .venv)
.env.example          sample .env settings (OPENROUTER_MODEL; key via TESTWSAPIKEY env var)
recipes/              output JSON files
README.md             usage, examples
```

## Environment and dependencies

- The project always runs inside a Python virtual environment — never with the
  system Python. For development the venv is `.venv` in the project root
  (activate with `.venv\Scripts\activate`, or call `.venv\Scripts\python.exe`
  directly as in the example above).
- `requirements.txt` is the single maintained source of truth for runtime
  dependencies: whenever a package is added, updated, or removed, the file is
  updated in the same change and the venv is synced with
  `pip install -r requirements.txt`.
- `ddgs` — already installed (9.16.1); pinned in `requirements.txt`.
- `openai` — handles the OpenRouter OpenAI-compatible endpoint (via `base_url` redirect).
- `pydantic` — recipe schema definition, validation, and generating the
  JSON schema passed in the prompt.
- No extra library needed for HTML processing: `ld+json` blocks can be
  extracted with the standard library `html.parser` (or simple search).

## Implementation steps

1. Create `requirements.txt` (ddgs, openai, pydantic) and `.env.example`;
   install into the existing `.venv` with `pip install -r requirements.txt`
   (never the system Python).
2. `schema.py`: the Recipe Pydantic model and ISO 8601 → minutes conversion.
3. `jsonld.py`: ld+json extraction and schema.org → own-schema mapping
   (testable offline with the HTML of a few sample pages).
4. `search.py`: DDGS wrapper — Hungarian-region `text()` search, page
   downloads via `extract()` (HTML, and Markdown when needed).
5. `llm_fallback.py`: OpenRouter call with a schema prompt, Pydantic
   validation, single corrective retry; skips this branch without a key.
6. `recipe_search.py` CLI: switches (`--count`, `--region`, `--out`,
   `--model`, `--no-llm`), per-hit error handling and summary.
7. `storage.py`: save as UTF-8 JSON, file-name slug (accent-stripped),
   `index.json` manifest including both successful and failed hits.
8. `README.md`: venv setup (`python -m venv .venv`), `pip install -r
   requirements.txt`, running examples with `.venv\Scripts\python.exe`.

## Verification points

- Offline: test the JSON-LD mapping on saved sample HTML files (schema
  fields, time conversion, `HowToStep`/`HowToSection` forms).
- Live smoke test (run with the venv interpreter):
  `.venv\Scripts\python.exe recipe_search.py "csirkepaprikás" --count 3` —
  verify that 3 recipe JSON files + `index.json` are produced, fields are
  populated, `source_url` is reachable, and the saved JSON files also pass
  Pydantic validation when read back.
- Fallback test: verify the LLM branch (and its skipping via `--no-llm`)
  against a known page without JSON-LD.

## Risks and notes

- Metasearch engine availability and rate limits can change —
  `backend="auto"`, a longer timeout, and per-hit error handling reduce the risk.
- JSON-LD quality of recipe pages varies by site — that is why the LLM is
  only paid for on the incomplete path, and `--no-llm` disables it.
- The OpenRouter API key comes from the `TESTWSAPIKEY` environment variable
  (`OPENROUTER_API_KEY` accepted as fallback); a project `.env` file may
  supply defaults (notably `OPENROUTER_MODEL`), but real environment
  variables always win, and the key is never a literal in code.
- Mind the DDGS README disclaimer ("for educational purposes only"): this is
  a personal-use tool, and the source URL stays saved with every recipe.
- Possible later extensions (not part of this plan): batch mode with a query
  list file, and image search via `DDGS().images()` for the recipe picture.
