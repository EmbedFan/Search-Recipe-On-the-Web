"""CLI entry point: search recipes on the web and save them as JSON files.

Examples:
    .venv\\Scripts\\python.exe recipe_search.py "csirkepaprikás" --count 5
    .venv\\Scripts\\python.exe recipe_search.py "gulyásleves" --count 3 --no-llm
    .venv\\Scripts\\python.exe recipe_search.py '("keverős" & "egyszerű") & "sütemény"' --count 5
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import deque
from datetime import datetime

from recipe import __version__
from recipe.boolean_query import (
    BooleanQueryError,
    has_operators,
    hit_matches,
    matches_recipe,
    parse as parse_boolean_query,
    relevance_score,
    to_ddgs_queries,
)
from recipe.jsonld import parse_html_to_core
from recipe.llm_fallback import (
    OPENROUTER_BASE_URL,
    TOKEN_USAGE,
    extract_recipe_with_llm,
    load_env_files,
    log_token_totals,
    resolve_model,
    set_verbose,
    structure_ingredients_with_llm,
)
from recipe.schema import Recipe
from recipe.search import RecipeSearcher
from recipe.storage import save_index, save_recipe


def _merge_round_robin(clause_results: list[list[dict]]) -> list[dict]:
    """Interleave per-clause hit lists, deduplicating by URL.

    Round-robin keeps every DNF branch represented early in the merged
    list, so one broad clause cannot crowd out the others.
    """
    merged: list[dict] = []
    seen: set[str] = set()
    positions = [0] * len(clause_results)
    remaining = sum(len(results) for results in clause_results)
    while remaining:
        for clause_index, results in enumerate(clause_results):
            while positions[clause_index] < len(results):
                hit = results[positions[clause_index]]
                positions[clause_index] += 1
                remaining -= 1
                url = hit.get("href") or hit.get("url") or ""
                if url and url not in seen:
                    seen.add(url)
                    merged.append(hit)
                    break
    return merged


def _rank_hits(hits: list[dict], boolean_node) -> list[dict]:
    """Order hits by boolean relevance (title match first), stably."""
    def score(hit: dict) -> int:
        return relevance_score(
            boolean_node,
            str(hit.get("title") or ""),
            str(hit.get("body") or ""),
            str(hit.get("href") or hit.get("url") or ""),
        )

    return sorted(hits, key=score, reverse=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recipe_search.py",
        description="Search meal recipes on the web (DDGS) and save them as JSON files.",
    )
    parser.add_argument("query", nargs="+", help='dish name or boolean expression, e.g. csirkepaprikás or \'("keverős" & "egyszerű") & "sütemény"\' (& AND, | OR, ! NOT, quotes = phrase)')
    parser.add_argument("-n", "--count", type=int, default=5, help="number of recipes to save; listing pages are followed to individual recipes (default: 5)")
    parser.add_argument("-r", "--region", default="hu-hu", help="search region, e.g. hu-hu, us-en (default: hu-hu)")
    parser.add_argument("-o", "--out", default="recipes", help="output directory for JSON files (default: recipes)")
    parser.add_argument("--model", default=None, help="OpenRouter model for the LLM fallback (default: OPENROUTER_MODEL env/.env or openai/gpt-4o-mini)")
    parser.add_argument("--no-llm", action="store_true", help="disable the LLM fallback (JSON-LD only)")
    parser.add_argument("--no-structure", action="store_true", help="skip LLM ingredient structuring even when the LLM is enabled")
    parser.add_argument("--no-recept-suffix", action="store_true", help="do not append ' recept' to the search query")
    parser.add_argument("--backend", default="auto", help="DDGS backend(s), comma-delimited (default: auto)")
    parser.add_argument("--timeout", type=int, default=15, help="HTTP timeout in seconds (default: 15)")
    parser.add_argument("--proxy", default=None, help="proxy URL for DDGS, e.g. socks5h://127.0.0.1:9150")
    parser.add_argument("--verbose", action="store_true", help="print every AI request (URL, model, messages) and token usage; at startup also prints the AI connection URL and model")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}", help="print the project version and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    query = " ".join(args.query).strip()
    if not query:
        print("Error: empty query.", file=sys.stderr)
        return 2

    # Boolean expressions (& | ! ( ) and quoted phrases) are expanded to
    # one AND-only engine query per DNF clause for recall and enforced
    # exactly on each fetched recipe before saving. Plain queries keep
    # the previous behaviour.
    boolean_node = None
    engine_queries: list[str] = []
    if has_operators(query):
        try:
            boolean_node = parse_boolean_query(query)
        except BooleanQueryError as exc:
            print(f"Error: invalid boolean query: {exc}", file=sys.stderr)
            return 2
        engine_queries = to_ddgs_queries(boolean_node)
        print(f'Boolean query: {query}')
        if len(engine_queries) == 1:
            print(f'Engine query:  {engine_queries[0]}')
        else:
            print(f"Engine queries ({len(engine_queries)} DNF clauses):")
            for clause_query in engine_queries:
                print(f"  - {clause_query}")

    set_verbose(args.verbose)
    api_key = load_env_files() if not args.no_llm else None
    llm_enabled = bool(api_key)
    model = resolve_model(args.model) if llm_enabled else None
    if args.verbose:
        if llm_enabled:
            print(f"AI: POST {OPENROUTER_BASE_URL}/chat/completions (model: {model})")
        elif args.no_llm:
            print("AI: disabled (--no-llm)")
        else:
            print("AI: no API key configured — JSON-LD path only")
    if args.no_llm:
        print("LLM fallback disabled (--no-llm).")
    elif not llm_enabled:
        print("No OpenRouter API key (TESTWSAPIKEY) configured — JSON-LD path only.")
    else:
        print(f"LLM fallback enabled (model: {model}).")

    searcher = RecipeSearcher(region=args.region, timeout=args.timeout, proxy=args.proxy)
    print(f'Searching for "{query}" (region={args.region}, max_results={args.count}) ...')
    try:
        if boolean_node is None:
            # Plain query: previous behaviour (recept suffix, exact count).
            hits = searcher.search(
                query,
                max_results=args.count,
                backend=args.backend,
                add_recept_suffix=not args.no_recept_suffix,
            )
        else:
            # Boolean query: one AND-only engine search per DNF clause
            # (flattening OR into a single query loses the grouping and
            # returns unrelated one-term pages). Each clause gets an
            # equal share of the candidate budget; results are merged
            # round-robin so no branch starves, deduplicated by URL,
            # then ranked by AST relevance of title/snippet before any
            # page is fetched.
            total_fetch = args.count * 4
            per_clause = max(2, -(-total_fetch // max(1, len(engine_queries))))
            if not args.no_recept_suffix:
                engine_queries = [f"{q} recept" for q in engine_queries]
            clause_results: list[list[dict]] = []
            search_failures = 0
            for clause_query in engine_queries:
                try:
                    clause_hits = searcher.search(
                        query,
                        max_results=per_clause,
                        backend=args.backend,
                        add_recept_suffix=False,
                        search_query=clause_query,
                    )
                except Exception as exc:
                    search_failures += 1
                    print(f"  ! clause search failed ({clause_query!r}): {exc}")
                    clause_hits = []
                clause_results.append(clause_hits)
            if search_failures == len(engine_queries):
                raise RuntimeError("All boolean clause searches failed.")
            hits = _merge_round_robin(clause_results)
    except Exception as exc:
        print(f"Search failed: {exc}", file=sys.stderr)
        save_index([{"query": query, "status": "failed", "error": str(exc)}], args.out)
        return 1

    if not hits:
        print("No search results found.")
        save_index([{"query": query, "status": "failed", "error": "No search results found."}], args.out)
        return 1

    if boolean_node is not None:
        hits = _rank_hits(hits, boolean_node)

    print(f"Found {len(hits)} hit(s). Processing (target: {args.count} saved recipe(s)) ...\n")
    entries: list[dict] = []
    saved = 0
    saved_recipes: list[tuple[str, str]] = []  # (recipe name, filename)
    # Work queue: listing/category hits are expanded into the individual
    # recipe pages they link to, so --count is the number of saved recipes
    # rather than the number of raw search hits. Implemented as a deque
    # so boolean-relevant listing links can be processed next instead of
    # waiting behind unrelated top-level search hits.
    queue: deque = deque(hits)
    seen_urls: set[str] = {
        (hit.get("href") or hit.get("url") or "") for hit in hits
    }
    # Boolean queries are enforced exactly after fetching, so many hits
    # from the engine's approximate translation may be discarded — allow
    # more attempts to still reach the --count target.
    max_attempts = max(args.count * (10 if boolean_node is not None else 6), 12 if boolean_node is None else 20)
    attempts = 0

    def _fold(text: str) -> str:
        """Lowercase + accent-strip for relevance matching."""
        folded = unicodedata.normalize("NFKD", text or "")
        folded = folded.encode("ascii", "ignore").decode("ascii").lower()
        return re.sub(r"[^a-z0-9]+", " ", folded).strip()

    query_terms = [term for term in _fold(query).split() if term not in ("recept",)]

    def enqueue_links(links: list[dict], via_url: str, via_title: str) -> int:
        # Relevance gate for listings: keep links whose anchor text (or URL
        # slug) mentions a query term. This drops global header/nav recipes
        # (pizza dough, muffins, ...) that happen to sit on soup pages.
        # If nothing matches (e.g. numeric-id hosts like Cookpad links with
        # dish names only in the anchor), fall back to the raw link list.
        # For boolean queries the full AST decides relevance instead of
        # "any word matches", and matching links jump to the front of the
        # queue so they are fetched before unrelated remaining hits.
        gate_terms = query_terms
        if boolean_node is not None:
            matching = [
                link
                for link in links
                if hit_matches(boolean_node, link)
                or hit_matches(boolean_node, {**link, "title": f"{link.get('title', '')} {via_title}"})
            ]
        else:
            matching = []
            if gate_terms:
                for link in links:
                    haystack = _fold(f"{link.get('title', '')} {link.get('href', '')}")
                    if any(term in haystack for term in gate_terms):
                        matching.append(link)
        chosen = matching if matching else links
        added_hits: list[dict] = []
        for link in chosen:
            link_url = link.get("href") or ""
            if link_url and link_url not in seen_urls:
                seen_urls.add(link_url)
                added_hits.append({**link, "_via_url": via_url, "_via_title": via_title})
        if boolean_node is not None and matching:
            # Relevant links first (reversed so deque order is preserved).
            for added_hit in reversed(added_hits):
                queue.appendleft(added_hit)
        else:
            queue.extend(added_hits)
        return len(added_hits)

    while queue and saved < args.count and attempts < max_attempts:
        hit = queue.popleft()
        attempts += 1
        url = hit.get("href") or hit.get("url") or ""
        title = hit.get("title") or ""
        entry: dict = {
            "query": query,
            "source_url": url,
            "source_title": title,
            "status": "failed",
        }
        print(f"[{attempts}] {title or url}")
        if not url:
            entry["error"] = "Hit without URL."
            entries.append(entry)
            print("  -> skipped: no URL\n")
            continue
        if not url.lower().startswith(("http://", "https://")):
            # Some DDGS engines intermittently return redirect/relative hrefs;
            # they cannot be fetched directly, so skip with a clear reason.
            entry["error"] = f"Non-absolute URL from search engine: {url!r}"
            entries.append(entry)
            print(f"  -> skipped: non-absolute URL {url!r}\n")
            continue
        try:
            html_text = searcher.fetch_html(url)
            core = parse_html_to_core(html_text)
            method = "json-ld"
            if core is None or not core.is_complete():
                if llm_enabled:
                    try:
                        markdown = searcher.fetch_markdown(url)
                        llm_core = extract_recipe_with_llm(markdown, api_key, model)

                        def _score(candidate) -> int:
                            return (
                                (3 if candidate.is_complete() else 0)
                                + (1 if candidate.name.strip() else 0)
                                + (1 if any(i.strip() for i in candidate.ingredients) else 0)
                                + (1 if any(s.strip() for s in candidate.instructions) else 0)
                            )

                        # Prefer the better-scoring candidate; a nameless
                        # JSON-LD core (e.g. a listing page's stub Recipe
                        # block) must not block a usable LLM result, and an
                        # empty LLM reply must never override a named core.
                        if core is None or _score(llm_core) > _score(core):
                            core = llm_core
                            method = "llm"
                    except Exception as llm_exc:
                        print(f"  ! LLM fallback failed: {llm_exc}")
            # A listing/category page holds no single recipe: follow the
            # individual recipe pages it links to instead of saving its
            # name-only stub (the Cookpad-search-page failure mode) — and
            # keep going until --count usable recipes are saved.
            if core is None or not core.is_usable_partial():
                links = searcher.find_recipe_links(url, html_text)
                if links:
                    added = enqueue_links(links, url, title)
                    entry["status"] = "followed"
                    entry["linked_recipes"] = added
                    entry["error"] = (
                        "Listing/category page (no single recipe); "
                        f"queued {added} linked recipe page(s)."
                    )
                    entries.append(entry)
                    print(f"  -> followed: queued {added} linked recipe page(s)\n")
                    continue
                entry["error"] = "No recipe found on this page (no JSON-LD, no LLM)."
                entries.append(entry)
                print("  -> failed: no recipe extracted\n")
                continue

            # Boolean expressions are enforced exactly on the fetched
            # recipe (the engine translation is only approximate). This
            # runs before enrichment/saving so discarded recipes cost no
            # LLM calls.
            via_context = " ".join(
                part
                for part in (hit.get("_via_title", ""), hit.get("_via_url", ""))
                if part
            )
            if boolean_node is not None and not matches_recipe(boolean_node, core, via_context):
                entry["status"] = "filtered"
                entry["error"] = (
                    f"Recipe does not match boolean query {query!r}; skipped."
                )
                entries.append(entry)
                print(f"  -> filtered: does not match boolean query {query!r}\n")
                continue

            # Optional enrichment: parse the raw ingredient lines into
            # amount/unit/name/note. Failure leaves the list empty — the
            # recipe itself stays valid.
            if llm_enabled and not args.no_structure and core.ingredients:
                try:
                    core.structured_ingredients = structure_ingredients_with_llm(
                        core.ingredients, api_key, model
                    )
                except Exception as struct_exc:
                    print(f"  ! Ingredient structuring failed: {struct_exc}")

            recipe = Recipe(
                **core.model_dump(by_alias=True),
                source_url=url,
                source_title=title,
                query=query,
                extraction_method=method,
                fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            )
            path = save_recipe(recipe, args.out)
            saved += 1
            saved_recipes.append((core.name, path.name))
            entry["status"] = "saved" if core.is_complete() else "saved_partial"
            entry["file"] = path.name
            entry["name"] = core.name
            entry["extraction_method"] = method
            if hit.get("_via_url"):
                entry["via_url"] = hit["_via_url"]
                entry["via_title"] = hit.get("_via_title", "")
            entries.append(entry)
            print(f"  -> saved: {path} ({method})\n")
        except Exception as exc:
            entry["error"] = str(exc)
            entries.append(entry)
            print(f"  -> failed: {exc}\n")

    index_path = save_index(entries, args.out)
    print(
        f"Done. Saved {saved} recipe(s) (target {args.count}) "
        f"from {attempts} page(s) tried; manifest: {index_path}"
    )
    if args.verbose and TOKEN_USAGE["calls"]:
        log_token_totals()
    # Always list every obtained recipe (name + filename) at the end.
    print(f"\nObtained recipes ({len(saved_recipes)}):")
    if saved_recipes:
        for rank, (recipe_name, filename) in enumerate(saved_recipes, start=1):
            print(f"  {rank}. {recipe_name}  ->  {filename}")
    else:
        print("  (none)")
    return 0 if saved else 1


if __name__ == "__main__":
    raise SystemExit(main())
