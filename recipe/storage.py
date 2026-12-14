"""Save recipes as JSON files and maintain the index.json manifest."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .schema import Recipe

_MAX_SLUG_LENGTH = 60


def slugify(text: str) -> str:
    """Turn a recipe name into a file-name-safe, accent-stripped slug."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    slug = slug[:_MAX_SLUG_LENGTH].strip("-")
    return slug or "recipe"


def _unique_path(out_dir: Path, slug: str) -> Path:
    path = out_dir / f"{slug}.json"
    counter = 2
    while path.exists():
        path = out_dir / f"{slug}-{counter}.json"
        counter += 1
    return path


def save_recipe(recipe: Recipe, out_dir: str | Path) -> Path:
    """Write one recipe as UTF-8 JSON and return the file path."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = _unique_path(directory, slugify(recipe.name))
    text = json.dumps(
        recipe.model_dump(by_alias=True),
        ensure_ascii=False,
        indent=2,
    )
    path.write_text(text + "\n", encoding="utf-8")
    return path


def save_index(entries: list[dict], out_dir: str | Path) -> Path:
    """Write the manifest of a run (saved, skipped and failed hits)."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "index.json"
    text = json.dumps(entries, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path
