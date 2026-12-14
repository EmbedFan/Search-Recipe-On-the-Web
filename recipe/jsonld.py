"""Extract a recipe from the schema.org JSON-LD embedded in page HTML."""

from __future__ import annotations

import html
import json
import re
from typing import Any

from .schema import CoreRecipe, parse_duration_to_minutes

_LD_JSON_RE = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(value: Any) -> str:
    """Strip HTML tags/entities and collapse whitespace in a text fragment."""
    if value is None:
        return ""
    text = _TAG_RE.sub(" ", str(value))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _find_recipe_objects(node: Any, found: list[dict[str, Any]]) -> None:
    """Recursively collect every object whose @type includes Recipe."""
    if isinstance(node, list):
        for item in node:
            _find_recipe_objects(item, found)
    elif isinstance(node, dict):
        node_type = node.get("@type")
        types = node_type if isinstance(node_type, list) else [node_type]
        if "Recipe" in types:
            found.append(node)
        graph = node.get("@graph")
        if isinstance(graph, list):
            _find_recipe_objects(graph, found)


def _extract_image(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        for item in value:
            image = _extract_image(item)
            if image:
                return image
    if isinstance(value, dict):
        for key in ("url", "contentUrl", "@id"):
            url = value.get(key)
            if isinstance(url, str) and url.strip():
                return url.strip()
    return None


def _extract_yield(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        for item in value:
            result = _extract_yield(item)
            if result:
                return result
    if isinstance(value, dict):
        amount = value.get("value")
        unit = value.get("unitText") or value.get("unitCode") or ""
        if amount is not None:
            return f"{amount} {unit}".strip()
    return None


def _flatten_steps(value: Any) -> list[str]:
    """Normalize the many schema.org instruction shapes into ``list[str]``."""
    if value is None:
        return []
    if isinstance(value, str):
        lines = [_clean_text(line) for line in value.splitlines()]
        lines = [line for line in lines if line]
        return lines or ([_clean_text(value)] if _clean_text(value) else [])
    if isinstance(value, list):
        steps: list[str] = []
        for item in value:
            steps.extend(_flatten_steps(item))
        return steps
    if isinstance(value, dict):
        # HowToSection: recurse into its steps, ignoring the section name.
        if isinstance(value.get("itemListElement"), list):
            return _flatten_steps(value["itemListElement"])
        for key in ("text", "name", "description"):
            text = _clean_text(value.get(key))
            if text:
                return [text]
    return []


def _extract_keywords(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[,;]", value)
        return [part.strip() for part in parts if part.strip()]
    if isinstance(value, list):
        keywords: list[str] = []
        for item in value:
            keywords.extend(_extract_keywords(item))
        return keywords
    return []


def _extract_language(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        for item in value:
            language = _extract_language(item)
            if language:
                return language
    if isinstance(value, dict):
        return _extract_language(value.get("@value") or value.get("name"))
    return "hu"


def map_recipe_object(data: dict[str, Any]) -> CoreRecipe:
    """Map a schema.org Recipe object onto :class:`CoreRecipe`."""
    raw_ingredients = data.get("recipeIngredient") or data.get("ingredients") or []
    if isinstance(raw_ingredients, str):
        raw_ingredients = [raw_ingredients]
    ingredients = [
        text
        for text in (_clean_text(item) for item in raw_ingredients)
        if text
    ]
    return CoreRecipe(
        name=_clean_text(data.get("name")),
        description=_clean_text(data.get("description")) or None,
        image=_extract_image(data.get("image")),
        prep_time_minutes=parse_duration_to_minutes(data.get("prepTime")),
        cook_time_minutes=parse_duration_to_minutes(data.get("cookTime")),
        total_time_minutes=parse_duration_to_minutes(data.get("totalTime")),
        yield_=_extract_yield(data.get("recipeYield")),
        ingredients=ingredients,
        instructions=_flatten_steps(data.get("recipeInstructions")),
        keywords=_extract_keywords(data.get("keywords")),
        language=_extract_language(data.get("inLanguage")),
    )


def parse_html_to_core(html_text: str) -> CoreRecipe | None:
    """Return the first usable Recipe from the page's JSON-LD blocks.

    Prefers a complete recipe; otherwise returns the best partial one (with a
    name) so the caller can decide whether to try the LLM fallback. Returns
    ``None`` when the page contains no Recipe JSON-LD at all.
    """
    candidates: list[dict[str, Any]] = []
    for block in _LD_JSON_RE.findall(html_text or ""):
        try:
            parsed = json.loads(block)
        except (json.JSONDecodeError, ValueError):
            continue
        _find_recipe_objects(parsed, candidates)

    best_partial: CoreRecipe | None = None
    for candidate in candidates:
        core = map_recipe_object(candidate)
        if core.is_complete():
            return core
        if best_partial is None and core.name.strip():
            best_partial = core
    return best_partial
