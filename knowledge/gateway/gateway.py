from __future__ import annotations

from json import JSONDecodeError, loads
from re import IGNORECASE, sub
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import (
    ALLOWED_HOST,
    ALLOWED_PORT,
    DEFAULT_LIMIT,
    DOCUMENT_EXTENSIONS,
    GRIMOIRE_BASE_URL,
    GRIMOIRE_SOURCES_DIR,
    HTTP_TIMEOUT,
    MAX_LIMIT,
    MAX_LOCAL_DOCUMENT_BYTES,
    MAX_SNIPPET_CHARS,
    RENDERED_EXTENSIONS,
)
from pathguard import validate_relative_path, validate_segment_name

from .paths import resolve_document
from .errors import GrimoireUnavailable, InvalidDocument, InvalidResponse


# ----------------------------------------------------------------------
# Internal limits
# ----------------------------------------------------------------------

MAX_QUERY_LENGTH = 512
MAX_CATEGORY_LENGTH = 128

MAX_HTTP_RESPONSE_BYTES = 2_000_000

# Tool reads are bounded separately from read(), which stays lossless.
DEFAULT_TOOL_READ_CHARS = 12_000
MAX_TOOL_READ_CHARS = 16_000





class DocumentHTMLParser(HTMLParser):
    """Extract readable text from Grimoire's /doc HTML.

    Used for PDFs, notebooks and anything not on disk. Reads only inside
    ``<article class="doc">``, skips ``.origin``, scripts and styles, and keeps
    preformatted text verbatim. Nesting is tracked with a tag stack because
    real READMEs have void and unbalanced tags a depth counter cannot survive.
    """

    #: Never closed, so never stacked.
    _VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})

    _BLOCK_TAGS = {
        "address",
        "article",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }

    _IGNORED_TAGS = {"script", "style", "svg", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)

        self.in_document = False

        self._stack: list[str] = []

        # Stack size where the outermost ignored region began, or None.
        self._ignore_from: int | None = None

        self._pre_depth = 0

        # (is_preformatted, text); preformatted text skips whitespace normalization.
        self._segments: list[tuple[bool, str]] = []

    @staticmethod
    def _class_names(attrs: list[tuple[str, str | None]]) -> set[str]:
        for name, value in attrs:
            if name.lower() == "class" and value:
                return set(value.split())

        return set()

    @property
    def _ignoring(self) -> bool:
        return self._ignore_from is not None

    def _append_newline(self) -> None:
        if not self._segments:
            return

        if not self._segments[-1][1].endswith("\n"):
            self._segments.append((False, "\n"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        classes = self._class_names(attrs)

        if not self.in_document:
            if tag == "article" and "doc" in classes:
                self.in_document = True
                self._stack = []
            return

        if tag in self._VOID_TAGS:
            if not self._ignoring and tag in self._BLOCK_TAGS:
                self._append_newline()
            return

        self._stack.append(tag)

        if not self._ignoring and ("origin" in classes or tag in self._IGNORED_TAGS):
            self._ignore_from = len(self._stack) - 1
            return

        if self._ignoring:
            return

        if tag == "pre":
            self._pre_depth += 1

        if tag in self._BLOCK_TAGS:
            self._append_newline()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.in_document or self._ignoring:
            return

        if tag.lower() in self._BLOCK_TAGS:
            self._append_newline()

    def handle_endtag(self, tag: str) -> None:
        if not self.in_document:
            return

        tag = tag.lower()

        if tag in self._VOID_TAGS:
            return

        if tag == "article" and not self._stack:
            self._finish()
            return

        if tag not in self._stack:
            # A stray closing tag is ignored instead of truncating the document.
            return

        while self._stack:
            open_tag = self._stack.pop()

            if not self._ignoring:
                if open_tag == "pre" and self._pre_depth > 0:
                    self._pre_depth -= 1

                if open_tag in self._BLOCK_TAGS:
                    self._append_newline()

            if self._ignore_from is not None and len(self._stack) <= self._ignore_from:
                self._ignore_from = None

            if open_tag == tag:
                break

    def _finish(self) -> None:
        self.in_document = False
        self._stack = []
        self._ignore_from = None
        self._pre_depth = 0

    def handle_data(self, data: str) -> None:
        if not self.in_document or self._ignoring or not data:
            return

        if self._pre_depth > 0:
            self._segments.append((True, data))
            return

        # Collapse whitespace, but keep a whitespace-only node as the space
        # between two inline elements.
        normalized = sub(r"[ \t\r\n]+", " ", data)

        if normalized.strip():
            self._segments.append((False, normalized))
        elif normalized:
            self._segments.append((False, " "))

    def text(self) -> str:
        rendered: list[str] = []

        for preformatted, chunk in self._segments:
            if preformatted:
                rendered.append(chunk.replace("\r\n", "\n").replace("\r", "\n"))
                continue

            chunk = chunk.replace("\r\n", "\n").replace("\r", "\n")
            chunk = sub(r"[ \t]+\n", "\n", chunk)
            chunk = sub(r"\n[ \t]+", "\n", chunk)
            rendered.append(chunk)

        raw = "".join(rendered)

        if not any(preformatted for preformatted, _ in self._segments):
            raw = sub(r"\n{3,}", "\n\n", raw)

        return raw.strip()





class KnowledgeGateway:
    """Read-only gateway to the loopback Grimoire: GET only, validated paths, no symlinks."""

    def __init__(self, base_url: str = GRIMOIRE_BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self._validate_base_url()

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_base_url(self) -> None:
        expected = f"http://{ALLOWED_HOST}:{ALLOWED_PORT}"

        if self.base_url != expected:
            raise ValueError(f"Grimoire base URL must be exactly {expected}.")

    @staticmethod
    def _validate_text(value: str, name: str, *, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string.")

        if "\x00" in value:
            raise ValueError(f"{name} contains a NUL byte.")

        value = value.strip()

        if not value:
            raise ValueError(f"{name} cannot be empty.")

        if len(value) > max_length:
            raise ValueError(f"{name} exceeds the maximum length of {max_length} characters.")

        return value

    @classmethod
    def _validate_query(cls, query: str) -> str:
        return cls._validate_text(query, "query", max_length=MAX_QUERY_LENGTH)

    @classmethod
    def _validate_source(cls, source: str) -> str:
        return validate_segment_name(source, label="source")

    @classmethod
    def _validate_category(cls, category: str | None) -> str | None:
        if category is None:
            return None

        return cls._validate_text(category, "category", max_length=MAX_CATEGORY_LENGTH)

    @staticmethod
    def _validate_document_path(path: str) -> str:
        return str(validate_relative_path(path))

    @staticmethod
    def _validate_limit(limit: int) -> int:
        # bool subclasses int: limit=True must not mean one result.
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer.")

        if limit < 1:
            raise ValueError("limit must be greater than zero.")

        return min(limit, MAX_LIMIT)

    @staticmethod
    def _validate_max_chars(max_chars: int | None) -> int:
        if max_chars is None:
            return DEFAULT_TOOL_READ_CHARS

        if isinstance(max_chars, bool) or not isinstance(max_chars, int):
            raise ValueError("max_chars must be an integer.")

        if max_chars < 1:
            raise ValueError("max_chars must be greater than zero.")

        return min(max_chars, MAX_TOOL_READ_CHARS)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _request(self, endpoint: str, *, params: dict[str, str] | None = None) -> str:
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint

        url = self.base_url + endpoint

        if params:
            url += "?" + urlencode(params)

        request = Request(url, method="GET", headers={"Accept": "application/json, text/html;q=0.9, */*;q=0.8"})

        try:
            with urlopen(request, timeout=HTTP_TIMEOUT) as response:
                data = response.read(MAX_HTTP_RESPONSE_BYTES + 1)

        except HTTPError as exc:
            raise GrimoireUnavailable(f"Grimoire HTTP error {exc.code}: {exc.reason}") from exc

        except URLError as exc:
            raise GrimoireUnavailable(f"Unable to reach Grimoire: {exc.reason}") from exc

        except TimeoutError as exc:
            raise GrimoireUnavailable("Connection to Grimoire timed out.") from exc

        except (OSError, HTTPException) as exc:
            # Failures after the request was sent are not wrapped in URLError.
            raise GrimoireUnavailable(f"Connection to Grimoire failed: {exc}") from exc

        if len(data) > MAX_HTTP_RESPONSE_BYTES:
            raise InvalidResponse("Grimoire response exceeds the allowed size.")

        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidResponse("Grimoire response is not valid UTF-8.") from exc

    # ------------------------------------------------------------------
    # Local source access
    # ------------------------------------------------------------------

    def _source_root(self, source: str) -> Path:
        source = self._validate_source(source)

        sources_root = GRIMOIRE_SOURCES_DIR.resolve()
        source_root = (sources_root / source).resolve()

        try:
            source_root.relative_to(sources_root)
        except ValueError as exc:
            raise InvalidDocument("Source directory escapes the Grimoire sources root.") from exc

        return source_root

    def _local_document_path(self, source: str, path: str) -> Path:
        """Resolve a document inside a Grimoire source with the shared allowlist and no symlinks."""
        return resolve_document(self._source_root(source), path, allowed_extensions=DOCUMENT_EXTENSIONS)

    @staticmethod
    def _require_document_type(path: str) -> str:
        """Enforce the document allowlist on the local fast path; returns the suffix."""
        suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()

        if suffix not in DOCUMENT_EXTENSIONS:
            raise InvalidDocument(f"Not a readable document type. Knowledge documents are limited to: {', '.join(sorted(DOCUMENT_EXTENSIONS))}.")

        return suffix

    def _read_local(self, source: str, path: str) -> str | None:
        """Read the on-disk document, or ``None`` to defer to Grimoire (PDFs, notebooks)."""
        suffix = self._require_document_type(path)

        if suffix in RENDERED_EXTENSIONS:
            return None

        candidate = self._local_document_path(source, path)

        if not candidate.is_file():
            return None

        try:
            size = candidate.stat().st_size
        except OSError as exc:
            raise InvalidDocument(f"Unable to read local document: {source}:{path}") from exc

        if size > MAX_LOCAL_DOCUMENT_BYTES:
            raise InvalidDocument(f"Document exceeds the maximum readable size ({MAX_LOCAL_DOCUMENT_BYTES} bytes): {source}:{path}")

        try:
            return candidate.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidDocument(f"Document is not valid UTF-8: {source}:{path}") from exc
        except OSError as exc:
            raise InvalidDocument(f"Unable to read local document: {source}:{path}") from exc

    # ------------------------------------------------------------------
    # Search result normalization
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_snippet(snippet: Any) -> str | None:
        if not isinstance(snippet, str):
            return None

        # Strip <mark> before unescaping: unescaping first would turn a document's
        # own "&lt;script&gt;" into a tag and delete the payload.
        snippet = sub(r"</?mark\b[^>]*>", "", snippet, flags=IGNORECASE)

        snippet = unescape(snippet)

        snippet = sub(r"\s+", " ", snippet).strip()

        if len(snippet) > MAX_SNIPPET_CHARS:
            snippet = snippet[: MAX_SNIPPET_CHARS - 1] + "…"

        return snippet or None

    @classmethod
    def _normalize_search_result(cls, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None

        source = item.get("source")
        path = item.get("path")

        if not isinstance(source, str):
            return None

        if not isinstance(path, str):
            return None

        try:
            source = cls._validate_source(source)
            path = cls._validate_document_path(path)
        except ValueError:
            return None

        title = item.get("title")
        category = item.get("category")

        if not isinstance(title, str):
            title = None

        if not isinstance(category, str):
            category = None

        return {"source": source, "title": title, "category": category, "path": path, "snippet": cls._clean_snippet(item.get("snippet"))}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        query = self._validate_query(query)
        category = self._validate_category(category)
        limit = self._validate_limit(limit)

        params: dict[str, str] = {"q": query}

        if category is not None:
            params["cat"] = category

        raw = self._request("/api/search", params=params)

        try:
            data = loads(raw)
        except JSONDecodeError as exc:
            raise InvalidResponse("Grimoire /api/search returned invalid JSON.") from exc

        if not isinstance(data, list):
            raise InvalidResponse("Grimoire search response is not a list.")

        results: list[dict[str, Any]] = []

        for item in data:
            normalized = self._normalize_search_result(item)

            if normalized is None:
                continue

            results.append(normalized)

            if len(results) >= limit:
                break

        return results

    # ------------------------------------------------------------------
    # Tool-facing search
    # ------------------------------------------------------------------

    def search_for_tool(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        """Tool-call result, echoing the validated query and category that were searched."""
        query = self._validate_query(query)
        category = self._validate_category(category)

        results = self.search(query=query, category=category, limit=limit)

        return {"query": query, "category": category, "results": results}

    # ------------------------------------------------------------------
    # Document reading
    # ------------------------------------------------------------------

    def read(self, source: str, path: str) -> str:
        """Read a document from the local source when possible, else through Grimoire."""
        source = self._validate_source(source)
        path = self._validate_document_path(path)

        local = self._read_local(source, path)

        if local is not None:
            return local

        raw = self._request("/doc", params={"src": source, "path": path})

        parser = DocumentHTMLParser()
        parser.feed(raw)

        content = parser.text()

        if not content:
            raise InvalidResponse(f"Grimoire returned an empty document: {source}:{path}")

        return content

    # ------------------------------------------------------------------
    # Tool-facing document reading
    # ------------------------------------------------------------------

    def read_for_tool(self, source: str, path: str, max_chars: int = DEFAULT_TOOL_READ_CHARS) -> dict[str, Any]:
        """Bounded read for a tool call, echoing the validated source and path."""
        max_chars = self._validate_max_chars(max_chars)

        source = self._validate_source(source)
        path = self._validate_document_path(path)

        content = self.read(source=source, path=path)

        truncated = len(content) > max_chars

        if truncated:
            content = content[:max_chars]

        return {"source": source, "path": path, "content": content, "truncated": truncated, "content_chars": len(content)}
