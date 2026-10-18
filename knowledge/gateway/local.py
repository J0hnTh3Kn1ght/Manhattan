"""Local knowledge: the operator's own documents.

Each subdirectory of ``knowledge/`` is a source. Reads are confined to the
tree, refuse symlinks, serve document types only and are size-bounded. The
index is built only by the operator running ``knowledge-index``.
"""

from __future__ import annotations

from re import split, sub, UNICODE
from sqlite3 import connect, Connection, Error, Row
from unicodedata import normalize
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

MAX_INDEXED_FILES = 20_000

#: Enough for snippets without copying the whole corpus into the index.
MAX_INDEXED_CHARS = 200_000





@dataclass(frozen=True)
class IndexStats:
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
    """A short window around the first query term found."""
    flat = sub(r"\s+", " ", text).strip()
    terms = [t for t in split(r"\W+", query) if len(t) > 1]
    # Lowercased once; the body can be 200k characters.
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
    """Build an FTS5 MATCH expression with every token quoted, so input is never operator syntax."""
    folded = normalize("NFKD", raw)
    tokens = [t for t in split(r"\W+", folded, flags=UNICODE) if t]

    if not tokens:
        raise ValueError("query has no searchable terms.")

    return " ".join(f'"{token}"*' for token in tokens)





class LocalKnowledge:
    def __init__(self, root: Path | None = None, index_path: Path | None = None) -> None:
        self.root = (root or KNOWLEDGE_DIR).resolve()
        self.index_path = index_path or KNOWLEDGE_INDEX_PATH

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------

    def sources(self) -> tuple[str, ...]:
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
            raise InvalidDocument("Source directory escapes the knowledge root.") from exc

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
                    # A link inside knowledge/ could pull in arbitrary files.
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
    def _connect(self, create: bool = False) -> Iterator[Connection]:
        """Open the index, committing and closing on the way out.

        sqlite3's own context manager leaves the handle open, leaking a descriptor.
        """
        if create:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.index_path.exists():
            raise KnowledgeUnavailable("The local knowledge index has not been built yet. Run knowledge-index.")

        connection = connect(self.index_path)
        connection.row_factory = Row

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def reindex(self) -> IndexStats:
        """Rebuild the index from scratch, so deleted files leave no stale rows."""
        sources = self.sources()
        documents = 0
        skipped = 0

        with self._connect(create=True) as connection:
            connection.execute("drop table if exists docs")
            connection.execute("create virtual table docs using fts5(source, title, path, body, tokenize='unicode61')")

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
                        "insert into docs (source, title, path, body) values (?, ?, ?, ?)", (source, _title_of(file, text), relative, text[:MAX_INDEXED_CHARS])
                    )
                    documents += 1

        return IndexStats(sources=len(sources), documents=documents, skipped=skipped)

    @property
    def indexed(self) -> bool:
        return self.index_path.exists()

    def index_summary(self) -> dict[str, int]:
        if not self.indexed:
            return {}

        try:
            with self._connect() as connection:
                rows = connection.execute("select source, count(*) as n from docs group by source order by source").fetchall()
        except (Error, KnowledgeUnavailable):
            return {}

        return {row["source"]: row["n"] for row in rows}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(self, query: str, category: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
        """Full-text search; ``category`` selects one source. ``[]`` when nothing is indexed."""
        if not self.indexed:
            return []

        try:
            match = _fts_query(query)
        except ValueError:
            return []

        sql = "select source, title, path, body from docs where docs match ? "
        params: list[Any] = [match]

        if category:
            sql += "and source = ? "
            params.append(category)

        sql += "order by rank limit ?"
        params.append(max(1, limit))

        try:
            with self._connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except Error:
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
        candidate = resolve_document(self._source_root(source), path, allowed_extensions=DOCUMENT_EXTENSIONS)

        if not candidate.is_file():
            raise InvalidDocument(f"Document not found: {source}:{path}")

        try:
            size = candidate.stat().st_size
        except OSError as exc:
            raise InvalidDocument(f"Unable to read document: {source}:{path}") from exc

        if size > MAX_LOCAL_DOCUMENT_BYTES:
            raise InvalidDocument(f"Document exceeds the maximum readable size ({MAX_LOCAL_DOCUMENT_BYTES} bytes): {source}:{path}")

        try:
            return candidate.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidDocument(f"Document is not valid UTF-8: {source}:{path}") from exc
        except OSError as exc:
            raise InvalidDocument(f"Unable to read document: {source}:{path}") from exc
