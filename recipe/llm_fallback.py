"""OpenRouter LLM fallback for pages without usable JSON-LD.

Used only when the page has no complete schema.org Recipe. The model is
asked to return JSON matching the CoreRecipe schema; the answer is parsed
and Pydantic-validated, with one corrective retry on failure. Enabled only
when the TESTWSAPIKEY environment variable is set (OPENROUTER_API_KEY is
accepted as a fallback).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from openai import OpenAI

from .schema import CoreRecipe, StructuredIngredient

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-4o-mini"
_MAX_MARKDOWN_CHARS = 12_000

VERBOSE = False
# Cumulative token counters (prompt/completion/total) for this process.
TOKEN_USAGE: dict[str, int] = {"prompt": 0, "completion": 0, "total": 0, "calls": 0}


def set_verbose(enabled: bool) -> None:
    """Enable/disable --verbose output for AI requests and token usage."""
    global VERBOSE
    VERBOSE = bool(enabled)


def log_verbose_request(kind: str, model: str, messages: list, attempt: int) -> None:
    """Print one AI request (URL, model, messages) when verbose is on."""
    if not VERBOSE:
        return
    print(f"[verbose] AI request ({kind}, attempt {attempt})")
    print(f"[verbose]   POST {OPENROUTER_BASE_URL}/chat/completions")
    print(f"[verbose]   model: {model}")
    for index, message in enumerate(messages, start=1):
        content = message.get("content", "") if isinstance(message, dict) else str(message)
        role = message.get("role", "?") if isinstance(message, dict) else "?"
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        print(f"[verbose]   message {index} ({role}, {len(text)} chars):")
        for line in text.splitlines():
            print(f"[verbose]     {line}")


def log_verbose_response(kind: str, response) -> None:
    """Accumulate token usage and print it (when verbose is on)."""
    usage = getattr(response, "usage", None)
    prompt_tokens = completion_tokens = total_tokens = 0
    if usage is not None:
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", 0) or (prompt_tokens + completion_tokens))
    TOKEN_USAGE["prompt"] += prompt_tokens
    TOKEN_USAGE["completion"] += completion_tokens
    TOKEN_USAGE["total"] += total_tokens
    TOKEN_USAGE["calls"] += 1
    if VERBOSE:
        print(
            f"[verbose] AI response ({kind}): prompt={prompt_tokens} "
            f"completion={completion_tokens} total={total_tokens} tokens"
        )


def log_token_totals() -> None:
    """Print cumulative token usage (always; callers gate on --verbose
    plus whether any AI call happened)."""
    if TOKEN_USAGE["calls"]:
        print(
            f"AI tokens used: prompt={TOKEN_USAGE['prompt']} "
            f"completion={TOKEN_USAGE['completion']} total={TOKEN_USAGE['total']} "
            f"({TOKEN_USAGE['calls']} call(s))"
        )


class LLMExtractionError(Exception):
    """Raised when the LLM fallback cannot produce a valid recipe."""


def _load_dotenv_defaults() -> None:
    """Load KEY=value pairs from a .env file into os.environ as defaults.

    Looks in the current working directory first, then the project root.
    Existing environment variables always win — values from .env only fill
    in variables that are not already set.
    """
    candidates = [Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"]
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen or not candidate.is_file():
            continue
        seen.add(resolved)
        try:
            lines = candidate.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("\"'")
            if key and key not in os.environ:
                os.environ[key] = value


def load_env_files() -> str | None:
    """Load .env defaults, then return the OpenRouter API key.

    The key is expected as the TESTWSAPIKEY environment variable; the
    standard OPENROUTER_API_KEY is accepted as a fallback. A .env file may
    also provide these values — real environment variables take precedence.
    """
    _load_dotenv_defaults()
    for var in ("TESTWSAPIKEY", "OPENROUTER_API_KEY"):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return None


def resolve_model(cli_model: str | None = None) -> str:
    _load_dotenv_defaults()
    return cli_model or os.environ.get("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL


def _truncate(markdown: str) -> str:
    if len(markdown) <= _MAX_MARKDOWN_CHARS:
        return markdown
    head = markdown[:_MAX_MARKDOWN_CHARS]
    return head + "\n\n[... content truncated ...]\n"


def _parse_json_object(text: str) -> dict:
    """Extract a JSON object from an LLM reply (tolerates code fences)."""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMExtractionError(f"No JSON object found in LLM reply: {cleaned[:200]!r}")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMExtractionError(f"Invalid JSON in LLM reply: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMExtractionError("LLM reply is not a JSON object.")
    return data


_SYSTEM_PROMPT = (
    "You extract recipes from web page content. "
    "Reply with ONLY a JSON object (no markdown fences, no commentary) "
    "matching this JSON schema:\n\n"
    "{schema}\n\n"
    "Rules: keep all text values in the language of the page (Hungarian). "
    "ingredient amounts stay as written on the page. "
    "prep_time_minutes, cook_time_minutes and total_time_minutes are whole "
    "minutes (integers) or null when unknown. "
    "Use the key \"yield\" for the serving size text. "
    "If a field is not present on the page, use null or an empty list — "
    "never invent values, and never merge several recipes into one. "
    "If the page does not contain one complete recipe (for example a "
    "category or list page with only titles and links), return an empty "
    "name with empty ingredients and instructions."
)


def extract_recipe_with_llm(
    markdown: str,
    api_key: str,
    model: str | None = None,
) -> CoreRecipe:
    """Extract a CoreRecipe from page Markdown via OpenRouter."""
    resolved_model = resolve_model(model)
    schema_json = json.dumps(CoreRecipe.model_json_schema(by_alias=True), ensure_ascii=False)
    system = _SYSTEM_PROMPT.format(schema=schema_json)
    user = (
        "Extract the recipe from the following page content:\n\n"
        + _truncate(markdown or "")
    )
    client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    last_error: Exception | None = None
    # Initial attempt + one corrective retry with the validation error fed back.
    for _attempt in range(2):
        try:
            log_verbose_request("extraction", resolved_model, messages, _attempt + 1)
            response = client.chat.completions.create(
                model=resolved_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
            )
            log_verbose_response("extraction", response)
            reply = response.choices[0].message.content or ""
            data = _parse_json_object(reply)
            return CoreRecipe.model_validate(data)
        except LLMExtractionError as exc:
            last_error = exc
        except Exception as exc:  # API errors, validation errors, ...
            last_error = exc
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your previous reply could not be used: "
                    f"{last_error}. Reply again with ONLY a valid JSON "
                    "object matching the schema."
                ),
            }
        )
    raise LLMExtractionError(f"LLM extraction failed after retry: {last_error}")


_STRUCTURE_SYSTEM_PROMPT = (
    "You parse recipe ingredient lines into structured fields. "
    "Reply with ONLY a JSON object (no markdown fences, no commentary) of "
    "the form {{\"ingredients\": [...]}} where each item matches this JSON "
    "schema:\n\n{schema}\n\n"
    "Rules: return exactly one item per input line, in the same order. "
    "Keep the original line verbatim in \"raw\". \"name\" is the ingredient "
    "itself without amount/unit/note (Hungarian, as written). \"amount\" is "
    "a number (decimal separator may be a comma: \"1,5\" -> 1.5) or null "
    "when no amount is present or vague (\"ízlés szerint\", \"csipetnyi\"). "
    "\"unit\" is the unit as written (dkg, g, ml, l, ek, tk, db, gerezd, fej, "
    "csipet, ...) or null. \"note\" holds preparation/extra info (\"finomra "
    "aprítva\", \"ízlés szerint\") or null. Never invent amounts."
)


def structure_ingredients_with_llm(
    lines: list[str],
    api_key: str,
    model: str | None = None,
) -> list[StructuredIngredient]:
    """Parse raw ingredient lines into structured fields via OpenRouter."""
    cleaned = [line.strip() for line in (lines or []) if line and line.strip()]
    if not cleaned:
        return []
    resolved_model = resolve_model(model)
    schema_json = json.dumps(
        StructuredIngredient.model_json_schema(by_alias=True), ensure_ascii=False
    )
    system = _STRUCTURE_SYSTEM_PROMPT.format(schema=schema_json)
    user = "Parse these ingredient lines:\n\n" + "\n".join(
        f"{i + 1}. {line}" for i, line in enumerate(cleaned)
    )
    client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    last_error: Exception | None = None
    for _attempt in range(2):
        try:
            log_verbose_request("ingredient structuring", resolved_model, messages, _attempt + 1)
            response = client.chat.completions.create(
                model=resolved_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
            )
            log_verbose_response("ingredient structuring", response)
            reply = response.choices[0].message.content or ""
            data = _parse_json_object(reply)
            items = data.get("ingredients")
            if not isinstance(items, list):
                raise LLMExtractionError("Reply has no 'ingredients' list.")
            parsed = [StructuredIngredient.model_validate(item) for item in items]
            parsed = [item for item in parsed if item.name.strip() or item.raw.strip()]
            if len(parsed) != len(cleaned):
                raise LLMExtractionError(
                    f"Expected {len(cleaned)} ingredients, got {len(parsed)}."
                )
            # The raw line is authoritative — never trust the model copy.
            for item, raw_line in zip(parsed, cleaned, strict=True):
                item.raw = raw_line
            return parsed
        except LLMExtractionError as exc:
            last_error = exc
        except Exception as exc:
            last_error = exc
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your previous reply could not be used: "
                    f"{last_error}. Reply again with ONLY a valid JSON "
                    "object of the form {\"ingredients\": [...]}."
                ),
            }
        )
    raise LLMExtractionError(f"Ingredient structuring failed after retry: {last_error}")
