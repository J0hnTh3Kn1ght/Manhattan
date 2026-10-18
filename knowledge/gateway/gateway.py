from __future__ import annotations

import json
import re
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
from .errors import (  # noqa: F401 - re-exported for existing importers
    GatewayError,
    GrimoireUnavailable,
    InvalidDocument,
    InvalidResponse,
    KnowledgeUnavailable,
)


# ----------------------------------------------------------------------
# Internal limits
# ----------------------------------------------------------------------

MAX_QUERY_LENGTH = 512
MAX_CATEGORY_LENGTH = 128

# Maximum response body accepted from Grimoire.
# This protects the Gateway from unexpectedly large HTTP responses.
MAX_HTTP_RESPONSE_BYTES = 2_000_000

# Tool-specific read limit.
# This is intentionally separate from read(), because direct reads and
# AI tool calls have different requirements.
DEFAULT_TOOL_READ_CHARS = 12_000
MAX_TOOL_READ_CHARS = 16_000


class DocumentHTMLParser(HTMLParser):
    """
    Extract readable text from Grimoire's /doc HTML response.

    This is the fallback path: the gateway prefers the local source when it
    can read one, and relies on Grimoire for PDFs, notebooks and anything
    not present on disk.

    The parser:
    - starts only inside <article class="doc">;
    - ignores .origin metadata;
    - ignores scripts/styles/SVG/noscript;
    - preserves preformatted content exactly, including indentation;
    - inserts line breaks around common block elements.

    Nesting is tracked with an explicit tag stack rather than a depth
    counter. A counter cannot survive real-world HTML: void elements
    (``<img>``, ``<br>``) never produce an end tag, unbalanced closing tags
    appear regularly in upstream READMEs, and nested ignored regions need to
    restore the enclosing region rather than clear it. A counter would
    silently truncate or leak document text in each case.
    """

    #: Elements that never have a closing tag, so they must not be stacked.
    _VOID_TAGS = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )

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

        # Open elements inside <article class="doc">, innermost last.
        self._stack: list[str] = []

        # Stack size at which the current ignored region began, or None.
        # Only the outermost ignored region is recorded, so a nested
        # <style> closing does not un-ignore the .origin block around it.
        self._ignore_from: int | None = None

        self._pre_depth = 0

        # (is_preformatted, text). Preformatted segments are exempt from the
        # whitespace normalization applied when the text is assembled.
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
            # No end tag will ever arrive, so it must not be stacked.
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
            # The document element itself closed.
            self._finish()
            return

        if tag not in self._stack:
            # Stray closing tag: upstream READMEs are full of them. Ignoring
            # it keeps the rest of the document instead of truncating here.
            return

        # Close everything the stray markup left open, innermost first.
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

        # Outside preformatted content, collapse runs of whitespace. A
        # whitespace-only node still matters: it is the space between two
        # inline elements, and dropping it runs the words together.
        normalized = re.sub(r"[ \t\r\n]+", " ", data)

        if normalized.strip():
            self._segments.append((False, normalized))
        elif normalized:
            self._segments.append((False, " "))

    def text(self) -> str:
        rendered: list[str] = []

        for preformatted, chunk in self._segments:
            if preformatted:
                # Code keeps its indentation and its blank lines verbatim.
                rendered.append(chunk.replace("\r\n", "\n").replace("\r", "\n"))
                continue

            chunk = chunk.replace("\r\n", "\n").replace("\r", "\n")
            chunk = re.sub(r"[ \t]+\n", "\n", chunk)
            chunk = re.sub(r"\n[ \t]+", "\n", chunk)
            rendered.append(chunk)

        raw = "".join(rendered)

        # Collapse runs of blank lines only where no code is involved.
        if not any(preformatted for preformatted, _ in self._segments):
            raw = re.sub(r"\n{3,}", "\n\n", raw)

        return raw.strip()


class KnowledgeGateway:
    """
    Read-only gateway between Manhattan-AI and local Grimoire.

    Primary AI interface:

        search_for_tool(query, category=None, limit=...)
        read_for_tool(source, path, max_chars=...)

    Internal convenience interface:

        search(...)
        read(...)

    Security properties:
    - Grimoire communication is restricted to 127.0.0.1:8000.
    - HTTP access is GET-only.
    - No arbitrary URLs are accepted.
    - Local document paths are validated.
    - Symlink escapes are rejected.
    - No write/update operation exists.
    - No shell execution exists.
    """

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
            raise ValueError(
                f"{name} exceeds the maximum length of {max_length} characters."
            )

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
        # bool is a subclass of int, so an isinstance check alone would let
        # limit=True through and silently mean "one result".
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer.")

        if limit < 1:
            raise ValueError("limit must be greater than zero.")

        return min(limit, MAX_LIMIT)

    @staticmethod
    def _validate_max_chars(max_chars: int | None) -> int:
        if max_chars is None:
            return DEFAULT_TOOL_READ_CHARS

        # See _validate_limit: max_chars=True would slice to one character.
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

        request = Request(
            url,
            method="GET",
            headers={"Accept": ("application/json, text/html;q=0.9, */*;q=0.8")},
        )

        try:
            with urlopen(request, timeout=HTTP_TIMEOUT) as response:
                data = response.read(MAX_HTTP_RESPONSE_BYTES + 1)

        except HTTPError as exc:
            raise GrimoireUnavailable(
                f"Grimoire HTTP error {exc.code}: {exc.reason}"
            ) from exc

        except URLError as exc:
            raise GrimoireUnavailable(
                f"Unable to reach Grimoire: {exc.reason}"
            ) from exc

        except TimeoutError as exc:
            raise GrimoireUnavailable("Connection to Grimoire timed out.") from exc

        except (OSError, HTTPException) as exc:
            # Failures after the request was sent (RemoteDisconnected, a
            # reset mid-body, IncompleteRead) are not wrapped in URLError.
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
            raise InvalidDocument(
                "Source directory escapes the Grimoire sources root."
            ) from exc

        return source_root

    def _local_document_path(self, source: str, path: str) -> Path:
        """
        Resolve a document inside a Grimoire source.

        Shares :func:`resolve_document` with local knowledge, so the
        allowlist is applied to the file that is actually opened and
        symlinks are refused. Source trees here are third-party git clones,
        so a link planted upstream is a real input, not a hypothetical one.
        """
        return resolve_document(
            self._source_root(source), path, allowed_extensions=DOCUMENT_EXTENSIONS
        )

    @staticmethod
    def _require_document_type(path: str) -> str:
        """
        Enforce the document allowlist and return the lowercased suffix.

        Grimoire refuses anything outside this set on its own /doc endpoint,
        precisely so a served source tree cannot be used to read .git/config,
        .env, keys or source files. Every source directory here is a git
        clone, and the model controls ``path``, so the gateway's local fast
        path has to apply the same rule rather than inherit it.
        """
        suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()

        if suffix not in DOCUMENT_EXTENSIONS:
            raise InvalidDocument(
                "Not a readable document type. Knowledge documents are "
                f"limited to: {', '.join(sorted(DOCUMENT_EXTENSIONS))}."
            )

        return suffix

    def _read_local(self, source: str, path: str) -> str | None:
        """
        Read the on-disk document, or return ``None`` to defer to Grimoire.

        Deferring is the normal outcome for PDFs and notebooks: Grimoire
        extracts their text, and returning raw bytes here would hand the
        model a base64 blob or fail to decode at all.
        """
        suffix = self._require_document_type(path)

        if suffix in RENDERED_EXTENSIONS:
            return None

        candidate = self._local_document_path(source, path)

        if not candidate.is_file():
            return None

        try:
            size = candidate.stat().st_size
        except OSError as exc:
            raise InvalidDocument(
                f"Unable to read local document: {source}:{path}"
            ) from exc

        if size > MAX_LOCAL_DOCUMENT_BYTES:
            raise InvalidDocument(
                f"Document exceeds the maximum readable size "
                f"({MAX_LOCAL_DOCUMENT_BYTES} bytes): {source}:{path}"
            )

        try:
            return candidate.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidDocument(
                f"Document is not valid UTF-8: {source}:{path}"
            ) from exc
        except OSError as exc:
            raise InvalidDocument(
                f"Unable to read local document: {source}:{path}"
            ) from exc

    # ------------------------------------------------------------------
    # Search result normalization
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_snippet(snippet: Any) -> str | None:
        if not isinstance(snippet, str):
            return None

        # Strip markup *before* unescaping, never after. Grimoire escapes the
        # document text and then wraps matches in <mark>, so the only real
        # tags are the highlights. Unescaping first would turn a document's
        # own escaped "&lt;script&gt;" back into a tag and then delete it --
        # silently erasing exactly the payloads a security corpus is full of.
        snippet = re.sub(r"</?mark\b[^>]*>", "", snippet, flags=re.IGNORECASE)

        snippet = unescape(snippet)

        snippet = re.sub(r"\s+", " ", snippet).strip()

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

        return {
            "source": source,
            "title": title,
            "category": category,
            "path": path,
            "snippet": cls._clean_snippet(item.get("snippet")),
        }

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> list[dict[str, Any]]:
        query = self._validate_query(query)
        category = self._validate_category(category)
        limit = self._validate_limit(limit)

        params: dict[str, str] = {"q": query}

        if category is not None:
            params["cat"] = category

        raw = self._request("/api/search", params=params)

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InvalidResponse(
                "Grimoire /api/search returned invalid JSON."
            ) from exc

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

    def search_for_tool(
        self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        """
        Compact, JSON-safe result specifically for an LLM tool call.

        ``query`` and ``category`` come back in the validated form that was
        searched, so the model's record matches what the gateway did.
        """
        query = self._validate_query(query)
        category = self._validate_category(category)

        results = self.search(query=query, category=category, limit=limit)

        return {"query": query, "category": category, "results": results}

    # ------------------------------------------------------------------
    # Document reading
    # ------------------------------------------------------------------

    def read(self, source: str, path: str) -> str:
        """
        Read a document, preferring the original local source.

        Order:

            1. Local raw Markdown/source, when the file is a text document
               that exists on disk.
            2. Grimoire /doc, which is also the only route for PDFs and
               notebooks because it extracts and converts their text.

        Only the document types in ``DOCUMENT_EXTENSIONS`` are served.
        """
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
            raise InvalidResponse(
                f"Grimoire returned an empty document: {source}:{path}"
            )

        return content

    # ------------------------------------------------------------------
    # Tool-facing document reading
    # ------------------------------------------------------------------

    def read_for_tool(
        self, source: str, path: str, max_chars: int = DEFAULT_TOOL_READ_CHARS
    ) -> dict[str, Any]:
        """
        Read a document in an LLM-friendly, bounded response.

        The underlying read() remains lossless.
        Only the tool-facing response is bounded.

        The returned ``source`` and ``path`` are the validated forms that
        were actually served, not the caller's raw input: the model cites
        them and re-sends them on follow-up calls, so echoing an unnormalized
        path would have it referring to something the gateway never read.
        """
        max_chars = self._validate_max_chars(max_chars)

        source = self._validate_source(source)
        path = self._validate_document_path(path)

        content = self.read(source=source, path=path)

        truncated = len(content) > max_chars

        if truncated:
            content = content[:max_chars]

        return {
            "source": source,
            "path": path,
            "content": content,
            "truncated": truncated,
            "content_chars": len(content),
        }
