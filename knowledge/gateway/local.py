"""
Local knowledge: the operator's own documents.

Everything under ``knowledge/`` belongs to the operator. Files are never
moved, never copied, and never registered with Grimoire -- Manhattan indexes
them itself, which is what keeps Grimoire one source among several rather
than the owner of all knowledge.

Layout::

    knowledge/
        rust/        -> source "rust"
        go/          -> source "go"
        my-notes/    -> source "my-notes"

Security properties mirror the Grimoire side exactly, because this is a
second route to the filesystem and therefore a second thing to get right:

* reads are confined to ``knowledge/`` and rejected if they escape it;
* symlinks that point outside the tree are refused;
* only document types are served, never ``.git/config``, keys or source;
* documents are size-bounded;
* nothing here writes on behalf of the model. The index is built only by
  the operator running ``knowledge-index``.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .config import (
    DOCUMENT_EXTENSIONS,
    EXCLUDED_KNOWLEDGE_DIRS,
    INDEXABLE_EXTENSIONS,
    KNOWLEDGE_DIR,
    KNOWLEDGE_INDEX_PATH,
    MAX_LOCAL_DOCUMENT_BYTES,
    MAX_SNIPPET_CHARS,
    SKIPPED_SUBDIRS,
)
from pathguard import validate_segment_name

from .errors import InvalidDocument, KnowledgeUnavailable
from .paths import resolve_document

#: Guards against indexing a runaway tree.
MAX_INDEXED_FILES = 20_000

#: Text kept per document in the index. Enough for good snippets without
#: turning the index into a second copy of the corpus.
MAX_INDEXED_CHARS = 200_000



@dataclass(frozen=True)
class IndexStats:
    """What a reindex did."""

    sources: int
    documents: int
    skipped: int


def _validate_source(source: str) -> str:
    return validate_segment_name(source, label="source")


def _title_of(path: Path, text: str) -> str:
    """First Markdown heading, else the filename."""
    for line in text.splitlines():
        stripped = line.strip()

        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()

            if title:
                return title[:200]

        if stripped:
            break

    return path.stem.replace("-", " ").replace("_", " ")


def _snippet(text: str, query: str) -> str:
    """A short window around the first query term that appears."""
    flat = re.sub(r"\s+", " ", text).strip()
    terms = [t for t in re.split(r"\W+", query) if len(t) > 1]
    # Lowercase once: the body can be 200k characters and only the term
    # varies, so doing this inside the loop scanned a fresh copy per term.
    lowered = flat.lower()
    position = -1

    for term in terms:
        position = lowered.find(term.lower())

        if position >= 0:
            break

    if position < 0:
        return flat[:MAX_SNIPPET_CHARS]

    start = max(0, position - 80)
    window = flat[start : start + MAX_SNIPPET_CHARS]

    return ("…" if start else "") + window


def _fts_query(raw: str) -> str:
    """
    Build a safe FTS5 MATCH expression.

    Every token is quoted and prefix-matched, so user text can never be read
    as FTS operator syntax.
    """
    folded = unicodedata.normalize("NFKD", raw)
    tokens = [t for t in re.split(r"\W+", folded, flags=re.UNICODE) if t]

    if not tokens:
        raise ValueError("query has no searchable terms.")

    return " ".join(f'"{token}"*' for token in tokens)


class LocalKnowledge:
    """Index, search and read the operator's own documents."""

    def __init__(
        self,
        root: Path | None = None,
        index_path: Path | None = None,
    ) -> None:
        self.root = (root or KNOWLEDGE_DIR).resolve()
        self.index_path = index_path or KNOWLEDGE_INDEX_PATH

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------

    def sources(self) -> tuple[str, ...]:
        """Immediate subdirectories that count as knowledge sources."""
        if not self.root.is_dir():
            return ()

        found: list[str] = []

        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue

            name = entry.name

            if name in EXCLUDED_KNOWLEDGE_DIRS or name.startswith((".", "_")):
                continue

            try:
                found.append(validate_segment_name(name, label="source"))
            except ValueError:
                continue

        return tuple(found)

    def has_source(self, source: str) -> bool:
        try:
            source = _validate_source(source)
        except ValueError:
            return False

        return source in self.sources()

    def _source_root(self, source: str) -> Path:
        source = _validate_source(source)

        if source in EXCLUDED_KNOWLEDGE_DIRS:
            raise InvalidDocument(f"{source} is not a knowledge source.")

        candidate = (self.root / source).resolve()

        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise InvalidDocument(
                "Source directory escapes the knowledge root."
            ) from exc

        if not candidate.is_dir():
            raise InvalidDocument(f"Unknown knowledge source: {source}")

        return candidate

    # ------------------------------------------------------------------
    # Walking
    # ------------------------------------------------------------------

    def _walk(self, source_root: Path) -> Iterator[Path]:
        stack = [source_root]

        while stack:
            directory = stack.pop()

            try:
                entries = sorted(directory.iterdir())
            except OSError:
                continue

            for entry in entries:
                if entry.is_symlink():
                    # Following symlinks would let a link inside knowledge/
                    # pull in arbitrary files; skip them at index time too.
                    continue

                if entry.is_dir():
                    if entry.name in SKIPPED_SUBDIRS or entry.name.startswith("."):
                        continue

                    stack.append(entry)
                    continue

                if entry.suffix.lower() in INDEXABLE_EXTENSIONS:
                    yield entry

    # ------------------------------------------------------------------
    # Index
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self, create: bool = False) -> Iterator[sqlite3.Connection]:
        """
        Open the index, committing and *closing* on the way out.

        sqlite3's own context manager only commits and leaves the handle
        open, which would leak a file descriptor per search.
        """
        if create:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.index_path.exists():
            raise KnowledgeUnavailable(
                "The local knowledge index has not been built yet. "
                "Run knowledge-index."
            )

        connection = sqlite3.connect(self.index_path)
        connection.row_factory = sqlite3.Row

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def reindex(self) -> IndexStats:
        """
        Rebuild the index from scratch.

        Only ever called by the operator's indexing tool. A full rebuild is
        cheap at this scale and avoids stale rows when files are deleted.
        """
        sources = self.sources()
        documents = 0
        skipped = 0

        with self._connect(create=True) as connection:
            connection.execute("drop table if exists docs")
            connection.execute(
                "create virtual table docs using fts5("
                "source, title, path, body, tokenize='unicode61')"
            )

            for source in sources:
                source_root = self.root / source

                for file in self._walk(source_root):
                    if documents >= MAX_INDEXED_FILES:
                        skipped += 1
                        continue

                    try:
                        if file.stat().st_size > MAX_LOCAL_DOCUMENT_BYTES:
                            skipped += 1
                            continue

                        text = file.read_text(encoding="utf-8-sig")
                    except (OSError, UnicodeDecodeError):
                        skipped += 1
                        continue

                    relative = file.relative_to(source_root).as_posix()

                    connection.execute(
                        "insert into docs (source, title, path, body) "
                        "values (?, ?, ?, ?)",
                        (
                            source,
                            _title_of(file, text),
                            relative,
                            text[:MAX_INDEXED_CHARS],
                        ),
                    )
                    documents += 1

        return IndexStats(
            sources=len(sources),
            documents=documents,
            skipped=skipped,
        )

    @property
    def indexed(self) -> bool:
        return self.index_path.exists()

    def index_summary(self) -> dict[str, int]:
        """Documents per source, for status output."""
        if not self.indexed:
            return {}

        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "select source, count(*) as n from docs group by source "
                    "order by source"
                ).fetchall()
        except (sqlite3.Error, KnowledgeUnavailable):
            return {}

        return {row["source"]: row["n"] for row in rows}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        category: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """
        Full-text search over the operator's documents.

        ``category`` selects a single source, mirroring how categories scope
        Grimoire results. Returns [] when nothing is indexed yet rather than
        failing: local knowledge is optional.
        """
        if not self.indexed:
            return []

        try:
            match = _fts_query(query)
        except ValueError:
            return []

        sql = (
            "select source, title, path, body from docs where docs match ? "
        )
        params: list[Any] = [match]

        if category:
            sql += "and source = ? "
            params.append(category)

        sql += "order by rank limit ?"
        params.append(max(1, limit))

        try:
            with self._connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error:
            # A corrupt or half-written index must not break a turn.
            return []

        return [
            {
                "source": row["source"],
                "title": row["title"],
                "category": row["source"],
                "path": row["path"],
                "snippet": _snippet(row["body"], query),
                "origin": "local",
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def read(self, source: str, path: str) -> str:
        """Read one document from a local source."""
        candidate = resolve_document(
            self._source_root(source),
            path,
            allowed_extensions=DOCUMENT_EXTENSIONS,
        )

        if not candidate.is_file():
            raise InvalidDocument(f"Document not found: {source}:{path}")

        try:
            size = candidate.stat().st_size
        except OSError as exc:
            raise InvalidDocument(
                f"Unable to read document: {source}:{path}"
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
                f"Unable to read document: {source}:{path}"
            ) from exc
