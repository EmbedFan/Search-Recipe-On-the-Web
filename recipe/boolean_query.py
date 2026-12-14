"""Boolean query parsing for web recipe search.

Supports a small logical syntax over words and quoted phrases::

    ("keverős" & "egyszerű") & "sütemény"
    torta | sütemény & !csokis
    csirkepaprikás recept

Operators: ``&`` AND, ``|`` OR, ``!`` NOT, ``(`` ``)`` grouping.
Adjacent terms without an operator are implicitly AND-ed. Precedence:
``!`` > ``&`` / implicit AND > ``|``. Quoted phrases are matched as a
single unit. Matching is accent-insensitive (Hungarian text is folded
the same way as elsewhere in the project).

Two uses:

- :func:`to_ddgs_queries` expands the expression to disjunctive normal
  form and translates each clause to the search-engine syntax DDGS
  backends understand (``+term``, ``"phrase"``, ``-term``). Engines
  honour AND/NOT reasonably but lose grouping when ``OR`` branches are
  flattened into a single query, so one AND-only query per DNF clause
  (``(a | b) & (c | d)`` → ``a c``, ``a d``, ``b c``, ``b d``) is what
  actually reaches the engines.
- :func:`evaluate` / :func:`matches_text` enforce the expression exactly
  against a fetched recipe's text before it is saved.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Term:
    text: str
    phrase: bool = False


@dataclass(frozen=True)
class And:
    children: tuple


@dataclass(frozen=True)
class Or:
    children: tuple


@dataclass(frozen=True)
class Not:
    child: object


Node = Term | And | Or | Not


class BooleanQueryError(ValueError):
    """Raised when a boolean query expression cannot be parsed."""


def _fold(text: str) -> str:
    """Lowercase + accent-strip for matching (project-wide convention)."""
    folded = unicodedata.normalize("NFKD", text or "")
    folded = folded.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


# ---------------------------------------------------------------------------
# Tokenizer + recursive-descent parser
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r'"([^"]+)"'          # quoted phrase
    r"|(\()"
    r"|(\))"
    r"|(&)"
    r"|(\|)"
    r"|(!)"
    r"|([^\s()&|!\"]+)"   # bare word (may contain accented letters)
)


def _tokenize(expression: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    for match in _TOKEN_RE.finditer(expression):
        if expression[pos:match.start()].strip():
            raise BooleanQueryError(
                f"unexpected character(s) {expression[pos:match.start()]!r} "
                f"in query {expression!r}"
            )
        pos = match.end()
        phrase, lparen, rparen, and_tok, or_tok, not_tok, word = match.groups()
        if phrase is not None:
            tokens.append(("PHRASE", phrase.strip()))
        elif lparen:
            tokens.append(("LPAREN", "("))
        elif rparen:
            tokens.append(("RPAREN", ")"))
        elif and_tok:
            tokens.append(("AND", "&"))
        elif or_tok:
            tokens.append(("OR", "|"))
        elif not_tok:
            tokens.append(("NOT", "!"))
        else:
            tokens.append(("TERM", word))
    if expression[pos:].strip():
        raise BooleanQueryError(
            f"unexpected trailing character(s) {expression[pos:]!r} "
            f"in query {expression!r}"
        )
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], expression: str) -> None:
        self._tokens = tokens
        self._pos = 0
        self._expression = expression

    def _peek(self) -> tuple[str, str] | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _next(self) -> tuple[str, str]:
        token = self._tokens[self._pos]
        self._pos += 1
        return token

    def parse(self) -> Node:
        node = self._parse_or()
        leftover = self._peek()
        if leftover is not None:
            raise BooleanQueryError(
                f"unexpected {leftover[1]!r} in query {self._expression!r}"
            )
        return node

    def _parse_or(self) -> Node:
        children = [self._parse_and()]
        while self._peek() and self._peek()[0] == "OR":
            self._next()
            children.append(self._parse_and())
        return children[0] if len(children) == 1 else Or(tuple(children))

    def _parse_and(self) -> Node:
        children = [self._parse_unary()]
        while True:
            token = self._peek()
            if token is None:
                break
            if token[0] == "AND":
                self._next()
                children.append(self._parse_unary())
            elif token[0] in ("TERM", "PHRASE", "LPAREN", "NOT"):
                # Adjacent term / group / negation: implicit AND.
                children.append(self._parse_unary())
            else:
                break
        return children[0] if len(children) == 1 else And(tuple(children))

    def _parse_unary(self) -> Node:
        token = self._peek()
        if token is None:
            raise BooleanQueryError(
                f"missing term after operator in query {self._expression!r}"
            )
        if token[0] == "NOT":
            self._next()
            return Not(self._parse_unary())
        if token[0] == "LPAREN":
            self._next()
            node = self._parse_or()
            closing = self._peek()
            if closing is None or closing[0] != "RPAREN":
                raise BooleanQueryError(
                    f"unbalanced '(' in query {self._expression!r}"
                )
            self._next()
            return node
        if token[0] in ("TERM", "PHRASE"):
            self._next()
            return Term(token[1], phrase=token[0] == "PHRASE")
        raise BooleanQueryError(
            f"unexpected {token[1]!r} in query {self._expression!r}"
        )


def parse(expression: str) -> Node:
    """Parse a boolean query expression into an AST.

    Raises :class:`BooleanQueryError` on malformed input (empty query,
    unbalanced parentheses, dangling operators, stray characters).
    """
    if not expression or not expression.strip():
        raise BooleanQueryError("empty query")
    tokens = _tokenize(expression)
    if not tokens:
        raise BooleanQueryError("empty query")
    return _Parser(tokens, expression).parse()


def has_operators(expression: str) -> bool:
    """True when the raw query uses any boolean syntax (``& | ! ( )``)."""
    return any(char in expression for char in '&|!()')


# ---------------------------------------------------------------------------
# Evaluation against text
# ---------------------------------------------------------------------------

_HU_SUFFIXES = (
    "okból", "okhoz", "októl", "okkal", "okért", "okról", "ok",
    "ból", "ből", "hoz", "hez", "höz", "tól", "től", "val", "vel",
    "ról", "ről", "ért", "nak", "nek", "ban", "ben", "ba", "be",
    "ról", "tól", "astól", "ként",
    "sül", "sok", "sik", "tuk", "tök", "át", "öt", "at", "et", "ot",
    "öt", "t", "s", "os", "es",
)

def _stem(word: str) -> str:
    folded = _fold(word)
    # Longest suffix first, keep at least 4 chars of stem.
    candidates = sorted(_HU_SUFFIXES, key=len, reverse=True)
    for suffix in candidates:
        folded_suffix = _fold(suffix)
        if len(folded) - len(folded_suffix) >= 4 and folded.endswith(folded_suffix):
            return folded[: -len(folded_suffix)]
    return folded


def _token_stem_matches(needle_word: str, haystack_word: str) -> bool:
    if needle_word == haystack_word:
        return True
    if needle_word in haystack_word or haystack_word in needle_word:
        return True
    return _stem(needle_word) == _stem(haystack_word)


def evaluate(node: Node, haystack_folded: str) -> bool:
    """Evaluate the AST against already-folded text.

    ``haystack_folded`` must come from :func:`fold_text`. A multi-word
    term is matched as a phrase when the words appear adjacently in the
    folded text; a single word is matched as a substring (so ``csirke``
    still finds ``csirkemell``). Hungarian suffix variants are handled
    by a light stem comparison, so ``keverős`` still finds ``kevert``.
    """
    if isinstance(node, Term):
        needle = _fold(node.text)
        if not needle:
            return True
        if " " in needle:
            haystack_words = haystack_folded.split()
            needle_words = needle.split()
            if len(needle_words) == 1:
                return any(_token_stem_matches(needle_words[0], w) for w in haystack_words)
            for start in range(len(haystack_words) - len(needle_words) + 1):
                if all(
                    _token_stem_matches(needle_words[i], haystack_words[start + i])
                    for i in range(len(needle_words))
                ):
                    return True
            return False
        return any(_token_stem_matches(needle, w) for w in haystack_folded.split()) or needle in haystack_folded
    if isinstance(node, And):
        return all(evaluate(child, haystack_folded) for child in node.children)
    if isinstance(node, Or):
        return any(evaluate(child, haystack_folded) for child in node.children)
    if isinstance(node, Not):
        return not evaluate(node.child, haystack_folded)
    raise TypeError(f"unknown node: {node!r}")


def fold_text(text: str) -> str:
    return _fold(text)


def matches_text(expression_or_node, text: str) -> bool:
    """Convenience: parse (if needed) and evaluate against raw ``text``."""
    node = parse(expression_or_node) if isinstance(expression_or_node, str) else expression_or_node
    return evaluate(node, _fold(text))


def recipe_haystack(core) -> str:
    """Folded text of a CoreRecipe used for the exact boolean filter."""
    parts = [
        core.name or "",
        core.description or "",
        " ".join(core.keywords or []),
        " ".join(core.ingredients or []),
        " ".join(core.instructions or []),
    ]
    return _fold(" ".join(parts))


def matches_recipe(node: Node, core, extra_text: str = "") -> bool:
    """True when a fetched recipe satisfies the boolean expression.

    ``extra_text`` carries discovery context (the title/URL of the
    listing page that linked here) — e.g. a category titled "Egyszerű
    kevert sütemények" supplies terms the individual recipe page itself
    may not repeat.
    """
    haystack = recipe_haystack(core)
    if extra_text:
        haystack = f"{_fold(extra_text)} {haystack}"
    return evaluate(node, haystack)


# ---------------------------------------------------------------------------
# Translation to DDGS / search-engine syntax
# ---------------------------------------------------------------------------

def _term_ddgs(term: Term) -> str:
    folded = _fold(term.text)
    if not folded:
        return ""
    if " " in folded:
        return f'"{term.text.strip()}"'
    return term.text.strip()


def _node_ddgs(node: Node, negated: bool = False) -> str:
    if isinstance(node, Term):
        text = _term_ddgs(node)
        if not text:
            return ""
        if negated:
            # Search engines exclude with a leading '-'.
            return f"-{text}"
        return f"+{text}" if " " not in _fold(node.text) else text
    if isinstance(node, Not):
        return _node_ddgs(node.child, negated=not negated)
    if isinstance(node, And):
        parts = [_node_ddgs(child, negated) for child in node.children]
        parts = [part for part in parts if part]
        separator = " " if not negated else " "
        return separator.join(parts)
    if isinstance(node, Or):
        # Engines only approximate grouping; flatten OR branches and let
        # the underscore of precedence collapse. NOT over OR negates
        # each branch approximately (best-effort recall; exactness is
        # enforced locally after fetching).
        parts = [_node_ddgs(child, negated) for child in node.children]
        parts = [part for part in parts if part]
        if not parts:
            return ""
        if negated:
            return " ".join(parts)
        return " OR ".join(parts)
    return ""


def to_ddgs_query(node: Node) -> str:
    """Translate the AST to a single search-engine query string.

    Produces e.g. ``+keverős +egyszerű +sütemény`` for
    ``("keverős" & "egyszerű") & "sütemény"``, keeps ``"phrases"``
    quoted, ``!x`` becomes ``-x`` and ``|`` becomes `` OR ``. Grouping
    parentheses are dropped (engines ignore them); the exact expression
    is still enforced locally on every fetched recipe.

    Kept for AND-only expressions and compatibility; for expressions
    containing ``OR`` prefer :func:`to_ddgs_queries`, which avoids the
    grouping loss.
    """
    return _node_ddgs(node).strip()


def _dnf(node: Node, negated: bool = False) -> list[list[Node]]:
    """Disjunctive normal form: a list of AND-clauses (each a list of
    literals). ``Not`` is pushed to the leaves (De Morgan), so clauses
    contain only :class:`Term` / :class:`Not` nodes."""
    if isinstance(node, Term):
        return [[Not(node) if negated else node]]
    if isinstance(node, Not):
        return _dnf(node.child, negated=not negated)
    if isinstance(node, And):
        if negated:
            # !(a & b) == !a | !b: union of the negated child clause sets.
            clauses: list[list[Node]] = []
            for child in node.children:
                clauses.extend(_dnf(child, negated=True))
            return clauses
        clauses = [[]]
        for child in node.children:
            child_clauses = _dnf(child, negated=False)
            clauses = [left + right for left in clauses for right in child_clauses]
        return clauses
    if isinstance(node, Or):
        if negated:
            # !(a | b) == !a & !b: cross-product of the negated children.
            clauses = [[]]
            for child in node.children:
                child_clauses = _dnf(child, negated=True)
                clauses = [left + right for left in clauses for right in child_clauses]
            return clauses
        clauses = []
        for child in node.children:
            clauses.extend(_dnf(child, negated=False))
        return clauses
    raise TypeError(f"unknown node: {node!r}")


_MAX_DNF_CLAUSES = 16


def to_ddgs_queries(node: Node, max_clauses: int = _MAX_DNF_CLAUSES) -> list[str]:
    """Expand the AST to DNF and translate each clause to an engine query.

    ``(keverős | egyszerű) & (sütemény | desszert)`` yields four AND-only
    queries (``+keverős +sütemény``, ``+keverős +desszert``,
    ``+egyszerű +sütemény``, ``+egyszerű +desszert``) instead of one
    flattened query that loses the grouping. Each clause keeps its
    ``!term`` exclusions as ``-term``. At most ``max_clauses`` queries
    are returned (the first ones); recall beyond that is best-effort
    because the exact local filter still decides what is saved.
    """
    clauses = _dnf(node)
    queries: list[str] = []
    seen: set[str] = set()
    for clause in clauses[:max_clauses]:
        parts: list[str] = []
        for literal in clause:
            if isinstance(literal, Not) and isinstance(literal.child, Term):
                text = _term_ddgs(literal.child)
                if text:
                    parts.append(f"-{text}")
            elif isinstance(literal, Term):
                text = _term_ddgs(literal)
                if text:
                    parts.append(f"+{text}" if " " not in _fold(literal.text) else text)
        query_text = " ".join(parts).strip()
        if query_text and query_text not in seen:
            seen.add(query_text)
            queries.append(query_text)
    return queries


def relevance_score(node: Node, title: str, body: str = "", url: str = "") -> int:
    """Rank a search hit by how well its title/snippet match the AST.

    Returns 0 when the text does not satisfy the expression at all
    (such hits are processed last / skipped), otherwise a positive score
    preferring title matches. Used to order fetched hits and listing
    links so promising pages are processed before unrelated ones.
    """
    combined = fold_text(f"{title} {body} {url}")
    if not evaluate(node, combined):
        return 0
    in_title = evaluate(node, fold_text(title))
    return 2 if in_title else 1


def hit_matches(node: Node, hit: dict) -> bool:
    """True when the hit's title/snippet/URL satisfy the expression."""
    text = " ".join(
        [
            str(hit.get("title") or ""),
            str(hit.get("body") or ""),
            str(hit.get("href") or hit.get("url") or ""),
        ]
    )
    return evaluate(node, fold_text(text))
