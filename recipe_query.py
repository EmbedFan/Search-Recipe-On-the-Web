"""Search the locally saved recipe collection (recipes/*.json).

Supports keyword/ingredient/time filtering, optional natural-language
ranking via the OpenRouter LLM, and printing a single recipe in full.

Examples:
    .venv\\Scripts\\python.exe recipe_query.py --keyword leves
    .venv\\Scripts\\python.exe recipe_query.py --ingredient csirke --max-minutes 45
    .venv\\Scripts\\python.exe recipe_query.py "vegetarian soups under 30 minutes"
    .venv\\Scripts\\python.exe recipe_query.py --show frankfurti-leves-alaprecept
    .venv\\Scripts\\python.exe recipe_query.py --list
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

from recipe import __version__
from recipe.llm_fallback import OPENROUTER_BASE_URL, load_env_files, resolve_model
from recipe.llm_fallback import _parse_json_object
from recipe.schema import Recipe


def _fold(text: str) -> str:
    """Lowercase + accent-strip for matching."""
    folded = unicodedata.normalize("NFKD", text or "")
    folded = folded.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", folded)


def _total_minutes(recipe: Recipe) -> int | None:
    if recipe.total_time_minutes is not None:
        return recipe.total_time_minutes
    prep = recipe.prep_time_minutes or 0
    cook = recipe.cook_time_minutes or 0
    if prep or cook:
        return prep + cook
    return None


def load_collection(folder: str | Path) -> list[Recipe]:
    """Load all valid recipe JSON files from a folder (index.json excluded)."""
    recipes: list[Recipe] = []
    directory = Path(folder)
    if not directory.is_dir():
        return recipes
    for path in sorted(directory.glob("*.json")):
        if path.name == "index.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        try:
            recipe = Recipe.model_validate(data)
        except Exception:
            continue
        # Keep the file reachable by --show later (model fields are fixed,
        # so stash the path on the instance dict directly).
        object.__setattr__(recipe, "_path", path)
        recipes.append(recipe)
    return recipes


def _matches(recipe: Recipe, keyword_folded: str, ingredient_folded: str) -> bool:
    if keyword_folded:
        haystack = _fold(
            " ".join(
                [
                    recipe.name,
                    " ".join(recipe.keywords),
                    recipe.description or "",
                    " ".join(recipe.ingredients),
                ]
            )
        )
        if keyword_folded not in haystack:
            return False
    if ingredient_folded:
        haystack = _fold(" ".join(recipe.ingredients))
        if ingredient_folded not in haystack:
            return False
    return True


def _sort_key(recipe: Recipe):
    minutes = _total_minutes(recipe) or 10**9
    return (minutes, (recipe.name or "").lower())


def _print_summary(recipe: Recipe, rank: int | None = None) -> None:
    minutes = _total_minutes(recipe)
    time_text = f"{minutes} min" if minutes is not None else "? min"
    prefix = f"[{rank}] " if rank is not None else "- "
    extra = "; ".join(
        part
        for part in [
            recipe.yield_ or "",
            ", ".join(recipe.keywords[:4]),
        ]
        if part
    )
    suffix = f"  ({extra})" if extra else ""
    print(f"{prefix}{recipe.name}  —  {time_text}{suffix}")


def _print_full(recipe: Recipe) -> None:
    print(f"# {recipe.name}")
    if recipe.description:
        print(f"\n{recipe.description}\n")
    minutes = _total_minutes(recipe)
    meta = []
    if recipe.prep_time_minutes is not None:
        meta.append(f"prep: {recipe.prep_time_minutes} min")
    if recipe.cook_time_minutes is not None:
        meta.append(f"cook: {recipe.cook_time_minutes} min")
    if minutes is not None:
        meta.append(f"total: {minutes} min")
    if recipe.yield_:
        meta.append(f"yield: {recipe.yield_}")
    if meta:
        print(" | ".join(meta) + "\n")
    print("## Ingredients")
    for item in recipe.ingredients:
        print(f"- {item}")
    if recipe.structured_ingredients:
        print("\n## Structured ingredients")
        print("| name | amount | unit | note |")
        print("|---|---|---|---|")
        for ing in recipe.structured_ingredients:
            amount = "" if ing.amount is None else str(ing.amount)
            print(
                f"| {ing.name} | {amount} | {ing.unit or ''} | {ing.note or ''} |"
            )
            print(f"  raw: {ing.raw}")
    print("\n## Instructions")
    for number, step in enumerate(recipe.instructions, start=1):
        print(f"{number}. {step}")
    print(f"\nSource: {recipe.source_url} ({recipe.extraction_method}, {recipe.fetched_at})")


def _llm_rank(question: str, recipes: list[Recipe], api_key: str, model: str) -> list[Recipe] | None:
    """Ask the LLM to rank the collection for a natural-language question."""
    from openai import OpenAI

    from recipe.llm_fallback import OPENROUTER_BASE_URL

    catalog = []
    for idx, recipe in enumerate(recipes):
        catalog.append(
            {
                "id": idx,
                "name": recipe.name,
                "description": (recipe.description or "")[:160],
                "keywords": recipe.keywords[:6],
                "total_minutes": _total_minutes(recipe),
                "ingredients": [ing[:60] for ing in recipe.ingredients[:8]],
            }
        )
    system = (
        "You rank recipes from a local collection for a user's request. "
        "Reply with ONLY a JSON object {\"ranked_ids\": [..ids..]} listing "
        "the ids of the best-matching recipes in order, best first. "
        "Include only recipes that genuinely match; empty list if none do."
    )
    user = (
        f"User request: {question}\n\nRecipes:\n"
        + json.dumps(catalog, ensure_ascii=False, indent=1)
    )
    try:
        from recipe.llm_fallback import log_verbose_request, log_verbose_response

        client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        log_verbose_request("collection ranking", model, messages, 1)
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
        )
        log_verbose_response("collection ranking", response)
        data = _parse_json_object(response.choices[0].message.content or "")
        ids = data.get("ranked_ids")
        if not isinstance(ids, list):
            return None
        ranked = [
            recipes[i] for i in ids if isinstance(i, int) and 0 <= i < len(recipes)
        ]
        return ranked or None
    except Exception as exc:  # noqa: BLE001 - fall back to keyword search
        print(f"(LLM ranking failed: {exc} — falling back to keyword search)", file=sys.stderr)
        return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recipe_query.py",
        description="Search the locally saved recipe collection (recipes/*.json).",
    )
    parser.add_argument("question", nargs="?", default=None, help="natural-language request, e.g. 'vegetarian soups under 30 minutes'")
    parser.add_argument("-k", "--keyword", default=None, help="keyword present in name/keywords/ingredients")
    parser.add_argument("-i", "--ingredient", default=None, help="ingredient substring")
    parser.add_argument("--max-minutes", type=int, default=None, help="only recipes with total time <= N minutes")
    parser.add_argument("--list", action="store_true", help="list all recipes")
    parser.add_argument("--show", default=None, metavar="NAME_OR_FILE", help="print one recipe in full (name substring or file name)")
    parser.add_argument("-o", "--dir", default="recipes", help="collection folder (default: recipes)")
    parser.add_argument("--model", default=None, help="OpenRouter model for natural-language ranking")
    parser.add_argument("--no-llm", action="store_true", help="never call the LLM (keyword search only)")
    parser.add_argument("--verbose", action="store_true", help="print every AI request (URL, model, messages) and token usage; at startup also prints the AI connection URL and model")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}", help="print the project version and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from recipe.llm_fallback import (
        TOKEN_USAGE,
        log_token_totals,
        set_verbose,
    )

    set_verbose(args.verbose)
    # Startup line (verbose only): where AI requests go and which model.
    startup_model: str | None = None
    if args.verbose:
        if args.no_llm:
            print("AI: disabled (--no-llm)")
        else:
            startup_model = resolve_model(args.model)
            present = bool(load_env_files())
            if present:
                print(f"AI: POST {OPENROUTER_BASE_URL}/chat/completions (model: {startup_model})")
            else:
                print("AI: no API key configured — keyword search only")
    recipes = load_collection(args.dir)
    if not recipes:
        print(f"No recipes found in '{args.dir}'. Run recipe_search.py first.")
        return 1

    def obtained_line(recipe: Recipe) -> str:
        filename = pathlib_name(recipe)
        return f"{recipe.name}  ->  {filename}" if filename else recipe.name

    if args.show:
        needle = _fold(args.show)
        exact = [r for r in recipes if needle in _fold(r.name) or needle in _fold(pathlib_name(r))]
        if not exact:
            print(f"No recipe matches '{args.show}'.")
            print("\nObtained recipes (0):\n  (none)")
            return 1
        _print_full(exact[0])
        if args.verbose and TOKEN_USAGE["calls"]:
            log_token_totals()
        print(f"\nObtained recipes (1):\n  1. {obtained_line(exact[0])}")
        return 0

    if args.list and not (args.keyword or args.ingredient or args.max_minutes or args.question):
        ordered = sorted(recipes, key=_sort_key)
        print(f"{len(recipes)} recipe(s) in {args.dir}:\n")
        for rank, recipe in enumerate(ordered, start=1):
            _print_summary(recipe, rank)
        print(f"\nObtained recipes ({len(ordered)}):")
        for rank, recipe in enumerate(ordered, start=1):
            print(f"  {rank}. {obtained_line(recipe)}")
        return 0

    # Natural-language ranking via LLM (needs a key and no --no-llm).
    if args.question and not args.no_llm:
        api_key = load_env_files()
        if api_key:
            model = startup_model or resolve_model(args.model)
            ranked = _llm_rank(args.question, recipes, api_key, model)
            if ranked is not None:
                print(f'Results for "{args.question}" (LLM-ranked, model: {model}):\n')
                for rank, recipe in enumerate(ranked, start=1):
                    _print_summary(recipe, rank)
                if args.verbose and TOKEN_USAGE["calls"]:
                    log_token_totals()
                print(f"\nObtained recipes ({len(ranked)}):")
                for rank, recipe in enumerate(ranked, start=1):
                    print(f"  {rank}. {obtained_line(recipe)}")
                return 0
            print("(falling back to keyword search)\n", file=sys.stderr)

    keyword = _fold(args.keyword or args.question or "")
    ingredient = _fold(args.ingredient or "")
    results = [r for r in recipes if _matches(r, keyword, ingredient)]
    if args.max_minutes is not None:
        results = [
            r for r in results
            if (_total_minutes(r) is not None and _total_minutes(r) <= args.max_minutes)
        ]
    results.sort(key=_sort_key)
    if args.verbose and TOKEN_USAGE["calls"]:
        log_token_totals()
    if not results:
        print("No matching recipes.")
        print("\nObtained recipes (0):\n  (none)")
        return 1
    print(f"{len(results)} matching recipe(s):\n")
    for rank, recipe in enumerate(results, start=1):
        _print_summary(recipe, rank)
    print(f"\nObtained recipes ({len(results)}):")
    for rank, recipe in enumerate(results, start=1):
        print(f"  {rank}. {obtained_line(recipe)}")
    return 0


def pathlib_name(recipe: Recipe) -> str:
    path = getattr(recipe, "_path", None)
    return path.name if path is not None else ""


if __name__ == "__main__":
    raise SystemExit(main())
