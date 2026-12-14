"""DDGS wrapper: Hungarian-region text search and page fetching."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from ddgs import DDGS


class RecipeSearcher:
    def __init__(
        self,
        region: str = "hu-hu",
        timeout: int = 15,
        proxy: str | None = None,
    ) -> None:
        self.region = region
        # timeout=15: the DDGS default of 5s is too short for page downloads.
        self._ddgs = DDGS(proxy=proxy, timeout=timeout)

    def search(
        self,
        query: str,
        max_results: int = 5,
        backend: str = "auto",
        safesearch: str = "moderate",
        add_recept_suffix: bool = True,
        search_query: str | None = None,
    ) -> list[dict]:
        """Search the web for recipes matching ``query``.

        Returns ``{"title", "href", "body"}`` hits, deduplicated by URL in
        relevance order (DDGS already ranks its results).

        ``search_query`` overrides the query sent to the engines verbatim
        (used for boolean expressions already translated to engine
        syntax); the ``recept`` suffix is not appended in that case.
        """
        if search_query is not None:
            effective_query = search_query
        elif add_recept_suffix and "recept" not in query.lower():
            effective_query = f"{query} recept"
        else:
            effective_query = query
        search_query = effective_query
        # DDGS workers can individually fail (rate limit/timeout/search-page
        # change). Some backends also return redirect/interstitial hrefs such
        # as Brave's "/go/v1/..." links; DDGS does not resolve them to the
        # destination URL. Keep only fetchable absolute HTTP(S) URLs and,
        # for the default auto backend, page deeper when filtering leaves
        # fewer usable hits than requested.
        # DDGS's auto selection can return Brave's unresolved /go/v1/
        # interstitial hrefs. Use other established backends by default;
        # an explicit --backend value is still respected.
        is_auto = backend.strip().lower() == "auto"
        effective_backend = "bing,duckduckgo,mojeek,yahoo" if is_auto else backend
        seen: set[str] = set()
        unique: list[dict] = []
        page = 1
        last_error: Exception | None = None
        while len(unique) < max_results and page <= 3:
            try:
                results = self._ddgs.text(
                    search_query,
                    region=self.region,
                    safesearch=safesearch,
                    max_results=max_results * 3,
                    page=page,
                    backend=effective_backend,
                )
            except Exception as exc:
                last_error = exc
                if page == 1 and not unique:
                    raise
                break
            if not results:
                break
            new_hits = 0
            for hit in results:
                url = hit.get("href") or hit.get("url") or ""
                if not url.lower().startswith(("http://", "https://")):
                    continue
                if url not in seen:
                    seen.add(url)
                    unique.append(hit)
                    new_hits += 1
                if len(unique) >= max_results:
                    break
            if not is_auto or len(unique) >= max_results or new_hits == 0:
                break
            page += 1
        if not unique and last_error is not None:
            raise last_error
        return unique

    _ANCHOR_RE = re.compile(
        r"<a\s[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL
    )
    _TAG_RE = re.compile(r"<[^>]+>")
    # Individual recipe pages on Hungarian sites:
    #   Nosalty / Mindmegette:  /recept/<slug>
    #   Street Kitchen:         /receptek/<slug>
    #   Cookpad:                /hu/receptek/<id>
    # The segment before the final path segment must be recept/receptek —
    # nested paths such as /receptek/kategoria/levesek are categories,
    # while /recept/<slug>, /receptek/<slug> and /hu/receptek/<id> are recipes.
    _RECIPE_PATH_RE = re.compile(r"/recept(?:ek)?/[^/?#\s/]+$", re.IGNORECASE)

    def find_recipe_links(self, page_url: str, html_text: str) -> list[dict]:
        """Extract same-host links to individual recipe pages from a listing.

        Category and search pages (e.g. Nosalty/Mindmegette/Cookpad soup
        categories) contain no single recipe, but link to many individual
        ones. Returns ``{"title", "href", "body"}`` hits in page order,
        deduplicated, excluding the page itself.
        """
        host = urlparse(page_url).netloc
        seen: set[str] = {page_url}
        hits: list[dict] = []
        for href, text in self._ANCHOR_RE.findall(html_text or ""):
            href = href.strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            absolute = urljoin(page_url, href)
            parsed = urlparse(absolute)
            if parsed.netloc != host:
                continue
            if not self._RECIPE_PATH_RE.search(parsed.path):
                continue
            # Canonicalize: drop query/fragment so ?page=2 variants of the
            # same recipe do not produce duplicates.
            clean = parsed._replace(query="", fragment="").geturl()
            if clean in seen:
                continue
            seen.add(clean)
            label = " ".join(self._TAG_RE.sub(" ", text).split())
            hits.append({"title": label, "href": clean, "body": ""})
        return hits

    def fetch_html(self, url: str) -> str:
        """Download a page as raw HTML (for JSON-LD extraction)."""
        content = self._ddgs.extract(url, fmt="text")["content"]
        return content if isinstance(content, str) else ""

    def fetch_markdown(self, url: str) -> str:
        """Download a page as cleaned Markdown (for the LLM fallback)."""
        content = self._ddgs.extract(url, fmt="text_markdown")["content"]
        return content if isinstance(content, str) else ""
