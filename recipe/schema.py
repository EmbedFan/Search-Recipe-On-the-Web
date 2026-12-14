"""Recipe data model.

The schema is the single contract for every saved recipe JSON file: both the
deterministic JSON-LD parser and the LLM fallback produce a ``CoreRecipe``,
and the CLI enriches it with source metadata to build the final ``Recipe``.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_DURATION_RE = re.compile(
    r"^P(?:(?P<d>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def parse_duration_to_minutes(value: Any) -> int | None:
    """Convert a schema.org duration to whole minutes.

    Accepts ISO 8601 strings such as ``PT1H30M``, plain numbers / digit
    strings (interpreted as minutes), or ``None``. Returns ``None`` when the
    value cannot be interpreted.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(float(value)))
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    match = _DURATION_RE.match(text)
    if not match or not any(match[g] for g in ("d", "h", "m", "s")):
        return None
    days = float(match["d"] or 0)
    hours = float(match["h"] or 0)
    minutes = float(match["m"] or 0)
    seconds = float(match["s"] or 0)
    return int(round(days * 1440 + hours * 60 + minutes + seconds / 60))


class StructuredIngredient(BaseModel):
    """One ingredient parsed into amount/unit/name/note (raw line kept)."""

    name: str = ""
    amount: float | None = None
    unit: str | None = None
    note: str | None = None
    raw: str = ""


class CoreRecipe(BaseModel):
    """Recipe content extracted from a page, without source metadata."""

    model_config = ConfigDict(populate_by_name=True)

    name: str = ""
    description: str | None = None
    image: str | None = None
    prep_time_minutes: int | None = None
    cook_time_minutes: int | None = None
    total_time_minutes: int | None = None
    yield_: str | None = Field(default=None, alias="yield")
    ingredients: list[str] = Field(default_factory=list)
    structured_ingredients: list[StructuredIngredient] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    language: str = "hu"

    def is_complete(self) -> bool:
        """A recipe is complete when name, ingredients and instructions exist."""
        return bool(
            self.name.strip()
            and any(item.strip() for item in self.ingredients)
            and any(step.strip() for step in self.instructions)
        )

    def is_usable_partial(self) -> bool:
        """A partial recipe is worth saving when it has a name plus content.

        Category/search pages (e.g. Cookpad search results) carry a Recipe
        JSON-LD block with only a name/description/image — those must not be
        saved. A named recipe with at least ingredients OR instructions
        (from either extraction path) is a usable partial.
        """
        return bool(
            self.name.strip()
            and (
                any(item.strip() for item in self.ingredients)
                or any(step.strip() for step in self.instructions)
            )
        )


class Recipe(CoreRecipe):
    """Final saved recipe: core content plus provenance metadata."""

    source_url: str
    source_title: str = ""
    query: str = ""
    extraction_method: str  # "json-ld" or "llm"
    fetched_at: str  # ISO 8601 timestamp with timezone offset
