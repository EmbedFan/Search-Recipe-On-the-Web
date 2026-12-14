r"""Offline checks for the JSON-LD parser, schema and storage (no network).

Run:  .venv\Scripts\python.exe tests\test_offline.py
Exit code 0 = all checks passed.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipe.jsonld import parse_html_to_core
from recipe.schema import CoreRecipe, Recipe, StructuredIngredient, parse_duration_to_minutes
from recipe.search import RecipeSearcher
from recipe.storage import save_index, save_recipe, slugify

FAILURES: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {label}" + (f"  ({detail})" if detail and not condition else ""))
    if not condition:
        FAILURES.append(label)


def ld_page(payload) -> str:
    return (
        "<html><head><title>x</title>"
        '<script type="application/ld+json">'
        + json.dumps(payload, ensure_ascii=False)
        + "</script></head><body>hi</body></html>"
    )


# 1) Plain Recipe object, string instructions, ISO 8601 durations.
plain = {
    "@context": "https://schema.org",
    "@type": "Recipe",
    "name": "Csirkepaprikás galuskával",
    "description": "Hagyományos magyar recept.",
    "image": {"@type": "ImageObject", "url": "https://example.com/kep.jpg"},
    "prepTime": "PT20M",
    "cookTime": "PT40M",
    "totalTime": "PT1H",
    "recipeYield": "4 adag",
    "recipeIngredient": ["50 dkg csirkemell", "2 fej vöröshagyma"],
    "recipeInstructions": "A hagymát apróra vágjuk.\nMegpároljuk a csirkét.",
    "keywords": "csirkepaprikás, magyar konyha",
    "inLanguage": "hu",
}
core = parse_html_to_core(ld_page(plain))
check("plain: parsed", core is not None)
if core:
    check("plain: name", core.name == "Csirkepaprikás galuskával", core.name)
    check("plain: times", (core.prep_time_minutes, core.cook_time_minutes, core.total_time_minutes) == (20, 40, 60),
          f"{core.prep_time_minutes}/{core.cook_time_minutes}/{core.total_time_minutes}")
    check("plain: image", core.image == "https://example.com/kep.jpg", str(core.image))
    check("plain: yield alias", core.yield_ == "4 adag", str(core.yield_))
    check("plain: instructions split", len(core.instructions) == 2, str(core.instructions))
    check("plain: keywords split", core.keywords == ["csirkepaprikás", "magyar konyha"], str(core.keywords))
    check("plain: complete", core.is_complete())

# 2) @graph form with HowToSection / HowToStep instructions.
graph = {
    "@context": "https://schema.org",
    "@graph": [
        {"@type": "WebPage", "name": "Oldal"},
        {
            "@type": "Recipe",
            "name": "Gulyásleves",
            "recipeIngredient": ["1 kg marhahús"],
            "recipeInstructions": [
                {
                    "@type": "HowToSection",
                    "name": "Előkészítés",
                    "itemListElement": [
                        {"@type": "HowToStep", "text": "A húst felkockázzuk."},
                        {"@type": "HowToStep", "text": "A hagymát aprítjuk."},
                    ],
                },
                {"@type": "HowToStep", "text": "Összefőzzük."},
            ],
        },
    ],
}
core2 = parse_html_to_core(ld_page(graph))
check("graph: parsed", core2 is not None)
if core2:
    check("graph: steps flattened", core2.instructions == ["A húst felkockázzuk.", "A hagymát aprítjuk.", "Összefőzzük."],
          str(core2.instructions))
    check("graph: complete", core2.is_complete())

# 3) List-wrapped Recipe, dict/list yield, entity+tag cleaning, incomplete.
listed = [
    {
        "@type": "Recipe",
        "name": "Palacsinta &amp; <b>lekvár</b>",
        "recipeYield": {"@type": "QuantitativeValue", "value": 4, "unitText": "adag"},
        "recipeIngredient": "fél liter tej",
        "recipeInstructions": [{"@type": "HowToStep", "text": "Keverjük össze."}],
    }
]
core3 = parse_html_to_core(ld_page(listed))
check("listed: parsed", core3 is not None)
if core3:
    check("listed: name cleaned", core3.name == "Palacsinta & lekvár", core3.name)
    check("listed: string ingredient wrapped", core3.ingredients == ["fél liter tej"], str(core3.ingredients))
    check("listed: yield dict", core3.yield_ == "4 adag", str(core3.yield_))
    check("listed: complete", core3.is_complete())

# 4) Page without Recipe JSON-LD -> None; broken JSON -> None (no crash).
check("no-recipe: None", parse_html_to_core("<html><body>nincs recept</body></html>") is None)
check("broken-json: None", parse_html_to_core('<script type="application/ld+json">{oops</script>') is None)
check("empty: None", parse_html_to_core("") is None)

# 5) Duration conversion edge cases.
for raw, expected in [
    ("PT1H30M", 90), ("PT45M", 45), ("PT2H", 120), ("P1D", 1440),
    ("PT30S", 0), ("nonsense", None), ("", None), (None, None), (25, 25),
]:
    got = parse_duration_to_minutes(raw)
    check(f"duration {raw!r} -> {expected}", got == expected, f"got {got}")

# 6) Storage: slugify, save, read-back validation, manifest.
check("slug: accents stripped", slugify("Csirkepaprikás galuskával") == "csirkepaprikas-galuskaval",
      slugify("Csirkepaprikás galuskával"))
recipe = Recipe(
    **(core.model_dump(by_alias=True) if core else {}),
    source_url="https://example.com/recept",
    source_title="Csirkepaprikás recept",
    query="csirkepaprikás",
    extraction_method="json-ld",
    fetched_at="2026-12-11T10:30:00+01:00",
)
with tempfile.TemporaryDirectory() as tmp:
    path = save_recipe(recipe, tmp)
    check("storage: file created", path.is_file() and path.suffix == ".json", str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    check("storage: yield key in JSON", data.get("yield") == "4 adag", str(data.get("yield")))
    check("storage: accents preserved", data.get("name") == "Csirkepaprikás galuskával", str(data.get("name")))
    reread = Recipe.model_validate(data)
    check("storage: read-back validates", reread.source_url == "https://example.com/recept")
    index_path = save_index([{"status": "saved", "file": path.name}], tmp)
    manifest = json.loads(index_path.read_text(encoding="utf-8"))
    check("storage: manifest written", isinstance(manifest, list) and len(manifest) == 1)

# 7) Listing-page link following (same-host /recept(s)/<slug> only).
listing_html = """
<html><body>
  <a href="/recept/frankfurti-leves">Frankfurti leves</a>
  <a href="/recept/frankfurti-leves">dup, same target</a>
  <a href="https://www.mindmegette.hu/recept/tarkonyos-csirkeraguleves?x=1">Tárkonyos</a>
  <a href="/receptek/kategoria/levesek">category, not a recipe</a>
  <a href="https://other.example/recept/hamis">other host</a>
  <a href="/hu/receptek/12345">numeric id</a>
  <a href="mailto:x@example.com">mail</a>
</body></html>
"""
# NOTE: RecipeSearcher() creates a DDGS client but performs no network I/O.
links = RecipeSearcher().find_recipe_links(
    "https://www.mindmegette.hu/receptkategoria/levesek-2", listing_html
)
check("links: count", len(links) == 3, str(links))
check(
    "links: dedup + query stripped",
    [link["href"] for link in links]
    == [
        "https://www.mindmegette.hu/recept/frankfurti-leves",
        "https://www.mindmegette.hu/recept/tarkonyos-csirkeraguleves",
        "https://www.mindmegette.hu/hu/receptek/12345",
    ],
    str([link["href"] for link in links]),
)
check("links: title from anchor", bool(links) and links[0]["title"] == "Frankfurti leves", str(links[:1]))

# 8) Usable-partial rule: name-only stubs (Cookpad search page) are not usable.
stub = CoreRecipe(name="Keresési találatok", description="csak leírás")
check("partial: name-only stub not usable", not stub.is_usable_partial())
named_steps = CoreRecipe(name="Frankfurti leves", instructions=["Főzzük meg."])
check("partial: name+instructions usable", named_steps.is_usable_partial())
named_ing = CoreRecipe(name="Frankfurti leves", ingredients=["1 db virsli"])
check("partial: name+ingredients usable", named_ing.is_usable_partial())
check("partial: empty not usable", not CoreRecipe().is_usable_partial())

# 9) Structured ingredients round-trip (old files without the field load fine).
ing = StructuredIngredient(
    name="csirkemell", amount=50.0, unit="dkg", note=None, raw="50 dkg csirkemell"
)
recipe2 = Recipe(
    name="Teszt",
    ingredients=["50 dkg csirkemell"],
    structured_ingredients=[ing],
    instructions=["Süssük meg."],
    source_url="https://example.com/x",
    extraction_method="json-ld",
    fetched_at="2026-12-11T10:30:00+01:00",
)
dumped = recipe2.model_dump(by_alias=True)
check("structured: in dump", dumped["structured_ingredients"][0]["name"] == "csirkemell", str(dumped.get("structured_ingredients")))
reread2 = Recipe.model_validate(dumped)
check("structured: read-back", reread2.structured_ingredients[0].unit == "dkg", str(reread2.structured_ingredients))
legacy = {k: v for k, v in dumped.items() if k != "structured_ingredients"}
check("structured: legacy file loads", Recipe.model_validate(legacy).structured_ingredients == [])

# 10) Collection loader + filters (recipe_query).
with tempfile.TemporaryDirectory() as tmp:
    save_recipe(recipe2, tmp)
    legacy_recipe = Recipe(
        name="Gulyásleves",
        ingredients=["1 kg marhahús"],
        instructions=["Főzzük."],
        total_time_minutes=90,
        source_url="https://example.com/g",
        extraction_method="json-ld",
        fetched_at="2026-12-11T10:30:00+01:00",
    )
    save_recipe(legacy_recipe, tmp)
    save_index([{"status": "saved"}], tmp)  # must be ignored by the loader
    import recipe_query as rq

    collection = rq.load_collection(tmp)
    check("collection: loads recipes only", len(collection) == 2, str(len(collection)))
    by_kw = [r for r in collection if rq._matches(r, rq._fold("csirke"), "")]
    check("collection: keyword filter", len(by_kw) == 1 and by_kw[0].name == "Teszt", str([r.name for r in by_kw]))
    by_time = [
        r for r in collection
        if rq._total_minutes(r) is not None and rq._total_minutes(r) <= 100
    ]
    check("collection: time filter", len(by_time) == 1 and by_time[0].name == "Gulyásleves", str([r.name for r in by_time]))

# 11) Boolean query parsing, evaluation and engine translation.
from recipe.boolean_query import (
    BooleanQueryError,
    evaluate,
    fold_text,
    has_operators,
    hit_matches,
    matches_recipe,
    parse as parse_bool,
    relevance_score,
    to_ddgs_queries,
    to_ddgs_query,
)
from recipe.schema import CoreRecipe as _Core

_expr = '("keverős" & "egyszerű") & "sütemény"'
_node = parse_bool(_expr)
check("bool: example parses + has operators", has_operators(_expr))
check(
    "bool: AND group matches",
    evaluate(_node, fold_text("Egyszerű keverős sütemény recept")),
)
check(
    "bool: AND group rejects missing term",
    not evaluate(_node, fold_text("Keverős sütemény recept")),
)
check(
    "bool: NOT excludes",
    evaluate(parse_bool("torta & !csokis"), fold_text("finom torta recept")),
)
check(
    "bool: NOT rejects",
    not evaluate(parse_bool("torta & !csokis"), fold_text("csokis torta recept")),
)
check(
    "bool: OR branch",
    evaluate(parse_bool("leves | főzelék"), fold_text("jó főzelék recept")),
    fold_text("jó főzelék recept"),
)
check(
    "bool: precedence ! > & > |",
    evaluate(parse_bool("alma | korte & !meggy"), fold_text("alma recept")),
)
check(
    "bool: precedence & binds tighter than |",
    not evaluate(parse_bool("alma | korte & meggy"), fold_text("korte recept")),
)
check(
    "bool: implicit AND",
    evaluate(parse_bool("csirke leves"), fold_text("csirkemell leves recept")),
)
check(
    "bool: quoted phrase adjacency",
    evaluate(parse_bool('"csirke leves"'), fold_text("finom CSIRKE LEVES recept")),
)
check(
    "bool: quoted phrase not adjacent",
    not evaluate(parse_bool('"csirke leves"'), fold_text("csirke finom leves")),
)
check(
    "bool: accents folded",
    evaluate(parse_bool("keveros"), fold_text("Keverős sütemény")),
)
# Malformed expressions must raise, not silently mis-parse.
for bad in ["", "  ", "(", "a &", "& a", "a |", "!", "a )", "(a", "a & | b"]:
    try:
        parse_bool(bad)
        check(f"bool: rejects {bad!r}", False, "parsed without error")
    except BooleanQueryError:
        check(f"bool: rejects {bad!r}", True)
# Engine translation examples.
check(
    "bool: ddgs translation AND",
    to_ddgs_query(parse_bool('("keverős" & "egyszerű") & "sütemény"'))
    == "+keverős +egyszerű +sütemény",
    to_ddgs_query(parse_bool('("keverős" & "egyszerű") & "sütemény"')),
)
check(
    "bool: ddgs translation NOT",
    to_ddgs_query(parse_bool("torta & !csokis")) == "+torta -csokis",
    to_ddgs_query(parse_bool("torta & !csokis")),
)
check(
    "bool: ddgs translation OR",
    to_ddgs_query(parse_bool("leves | főzelék")) == "+leves OR +főzelék",
    to_ddgs_query(parse_bool("leves | főzelék")),
)
check("bool: plain query has no operators", not has_operators("csirkepaprikás"))
check(
    "bool: hungarian suffix variant keverős/kevert",
    evaluate(parse_bool("keverős"), fold_text("Kevert epres sütemény")),
)
check(
    "bool: hungarian suffix variant still rejects unrelated",
    not evaluate(parse_bool("keverős"), fold_text("Sült csirke recept")),
)
check(
    "bool: discovery context supplies missing term",
    matches_recipe(
        _node,
        _Core(name="Kevert epres sütemény", ingredients=["liszt"], instructions=["Süssük."]),
        extra_text="Egyszerű kevert sütemények gyors",
    ),
)
# DNF expansion: one AND-only engine query per OR branch (regression:
# a single flattened query lost the grouping and returned unrelated
# one-term pages for OR queries).
check(
    "bool: dnf cross-product",
    to_ddgs_queries(parse_bool("(keverős | egyszerű) & (sütemény | desszert)"))
    == [
        "+keverős +sütemény",
        "+keverős +desszert",
        "+egyszerű +sütemény",
        "+egyszerű +desszert",
    ],
    str(to_ddgs_queries(parse_bool("(keverős | egyszerű) & (sütemény | desszert)"))),
)
check(
    "bool: dnf keeps exclusions",
    to_ddgs_queries(parse_bool("(leves | főzelék) & !csirke"))
    == ["+leves -csirke", "+főzelék -csirke"],
    str(to_ddgs_queries(parse_bool("(leves | főzelék) & !csirke"))),
)
check(
    "bool: dnf de morgan",
    to_ddgs_queries(parse_bool("!(a & b)")) == ["-a", "-b"],
    str(to_ddgs_queries(parse_bool("!(a & b)"))),
)
check(
    "bool: dnf and-only single clause",
    to_ddgs_queries(parse_bool('("keverős" & "egyszerű") & "sütemény"'))
    == ["+keverős +egyszerű +sütemény"],
    str(to_ddgs_queries(parse_bool('("keverős" & "egyszerű") & "sütemény"'))),
)
# Hit relevance ranking before fetching.
_or_node = parse_bool("(keverős | egyszerű) & (sütemény | desszert)")
check(
    "bool: hit matching title ranks first",
    relevance_score(
        _or_node, "Egyszerű kevert sütemények", "", "https://x.hu/recept/suti"
    )
    == 2,
)
check(
    "bool: hit one-term-only scores zero",
    relevance_score(_or_node, "Csokis desszert titka", "", "https://x.hu/cikk")
    == 0,
)
check(
    "bool: hit_matches needs both or-groups",
    hit_matches(_or_node, {"title": "Gyors desszert", "href": "https://x.hu/a"})
    is False
    and hit_matches(
        _or_node, {"title": "Egyszerű desszert torta", "href": "https://x.hu/b"}
    )
    is True,
)
# Round-robin merge keeps every clause represented and dedupes.
import recipe_search as _rs

_merged = _rs._merge_round_robin(
    [
        [{"href": "https://x/1"}, {"href": "https://x/2"}, {"href": "https://x/3"}],
        [{"href": "https://x/2"}, {"href": "https://x/4"}],
    ]
)
check(
    "bool: round-robin merge dedupes",
    [h["href"] for h in _merged]
    == ["https://x/1", "https://x/2", "https://x/3", "https://x/4"],
    str([h["href"] for h in _merged]),
)
_ranked = _rs._rank_hits(
    [
        {"title": "Játékok online", "body": "", "href": "https://jatek.example/"},
        {"title": "Egyszerű kevert sütemény", "body": "", "href": "https://x.hu/r"},
    ],
    _or_node,
)
check(
    "bool: rank puts matching hit first",
    _ranked[0]["title"] == "Egyszerű kevert sütemény",
    str([h["title"] for h in _ranked]),
)
# Exact filter on a fetched recipe object.
_core_ok = _Core(
    name="Keverős sütemény",
    description="egyszerű és gyors",
    ingredients=["liszt"],
    instructions=["Keverjük össze."],
)
check("bool: recipe filter accepts", matches_recipe(_node, _core_ok))
_core_bad = _Core(
    name="Bonyolult torta",
    description="nehéz",
    ingredients=["liszt"],
    instructions=["Formázzuk."],
)
check("bool: recipe filter rejects", not matches_recipe(_node, _core_bad))

# 12) Project versioning: VERSION file is the single source of truth.
from recipe import __version__ as project_version

check(
    "version: matches VERSION file",
    project_version == (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip(),
    project_version,
)
check(
    "version: semver shape",
    bool(__import__("re").fullmatch(r"\d+\.\d+\.\d+", project_version)),
    project_version,
)

print()
if FAILURES:
    print(f"{len(FAILURES)} check(s) FAILED:")
    for label in FAILURES:
        print(f"  - {label}")
    raise SystemExit(1)
print("All offline checks passed.")
