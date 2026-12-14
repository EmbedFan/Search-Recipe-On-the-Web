"""Recipe search package: schema, JSON-LD parsing, DDGS search, LLM fallback, storage."""

from pathlib import Path


def _load_version() -> str:
    """Read the project version from the repository-root VERSION file."""
    try:
        return (Path(__file__).resolve().parent.parent / "VERSION").read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return "0.0.0"


__version__ = _load_version()
