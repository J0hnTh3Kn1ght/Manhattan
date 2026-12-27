"""Local knowledge: the operator's own documents and source files.

Each subdirectory of ``knowledge/`` is a source. Reads are confined to the
tree, refuse symlinks, serve allowed types only and are size-bounded. The
index is built only by the operator running ``knowledge-index``.
"""

from __future__ import annotations

from collections import Counter
from re import split, sub
from sqlite3 import connect, Connection, Error, Row
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .config import (
    EXCLUDED_KNOWLEDGE_DIRS,
    HEADING_EXTENSIONS,
    LOCAL_DOCUMENT_EXTENSIONS,
    LOCAL_MARKUP_EXTENSIONS,
    KNOWLEDGE_DIR,
    KNOWLEDGE_INDEX_PATH,
    MAX_LOCAL_DOCUMENT_BYTES,
    MAX_SNIPPET_CHARS,
    MAX_TITLE_CHARS,
    MINIFIED_MARKER,
    SKIPPED_SUBDIRS,
)
from pathguard import validate_segment_name

from .errors import InvalidDocument, KnowledgeUnavailable
from .markup import decode, text_of
from .paths import read_document, resolve_document
from .query import fold, MIN_TERM_CHARS, terms_of





@dataclass(frozen=True)
class IndexStats:
    sources: int
    documents: int
    skipped: int

    #: Extensions the walk reached and the index does not take, commonest
    #: first, so the operator is told what a folder lost instead of reading a
    #: document count that silently omits it.
    unsupported: tuple[tuple[str, int], ...] = ()

    @property
    def unsupported_files(self) -> int:
        return sum(count for _, count in self.unsupported)





def _validate_source(source: str) -> str:
    return validate_segment_name(source, label="source")



def _stem_title(path: Path) -> str:
    return path.stem.replace("-", " ").replace("_", " ")



def _title_of(path: Path, text: str) -> str:
    """First Markdown heading, else the filename.

    Only Markdown is asked for a heading. Everywhere else "#" opens a comment,
    so a shebang or a "generated, do not edit" banner would become the title.
    """
    if path.suffix.lower() in HEADING_EXTENSIONS:
        for line in text.splitlines():
            stripped = line.strip()

            if stripped.startswith("#"):
                title = stripped.lstrip("#").strip()

                if title:
                    return title[:MAX_TITLE_CHARS]

            if stripped:
                break

    return _stem_title(path)



def _indexable_text(path: Path, raw: str) -> tuple[str, str]:
    """The title and body to index for one file, markup reduced to its text."""
    if path.suffix.lower() in LOCAL_MARKUP_EXTENSIONS:
        title, body = text_of(raw)

        return title or _stem_title(path), body

    return _title_of(path, raw), raw



def _snippet(text: str, query: str) -> str:
    """A short window around the first query term found."""
    flat = sub(r"\s+", " ", text).strip()
    # Not terms_of: those are folded, and the raw spelling is what finds an
    # accented body on the first pass, before the folded fallback below.
    terms = [t for t in split(r"\W+", query) if len(t) >= MIN_TERM_CHARS]
    # Lowercased once; the body can be 200k characters.
    lowered = flat.lower()
    position = -1

    for term in terms:
        position = lowered.find(term.lower())

        if position >= 0:
            break

    # Folding a 200k body costs about 10ms, and a row matched on its title or
    # by prefix expansion reaches here routinely, so the work is skipped
    # unless an accent is what could have hidden the term.
    if position < 0 and not (lowered.isascii() and query.isascii()):
        # The index folds accents, so "configuracao" matches a body that reads
        # "Configuração" and the raw search above finds nothing to point at.
        # Folding lines them up; the slice still comes from the original text,
        # so the snippet keeps its accents.
        folded = fold(lowered)

        # Only when folding was length-preserving, as it is for any precomposed
        # letter. A ligature expands, and the offsets would no longer be the
        # body's own.
        if len(folded) == len(lowered):
            for term in terms:
                position = folded.find(fold(term.lower()))

                if position >= 0:
                    break

    if position < 0:
        return flat[:MAX_SNIPPET_CHARS]

    start = max(0, position - 80)
    window = flat[start : start + MAX_SNIPPET_CHARS]

    return ("…" if start else "") + window



def _fts_query(raw: str) -> str:
    """Build an FTS5 MATCH expression with every token quoted, so input is never operator syntax.

    Tokenized by query.terms_of, so the terms are the ones the planner widens
    with and accents are folded in exactly one place.
    """
    tokens = terms_of(raw)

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
        """Every file under a source the index may consider, indexable or not.

        The caller applies the type policy, so what the walk rejected can be
        counted and reported rather than vanishing.
        """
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

                # A dotfile is configuration, not knowledge, and .env lives among them.
                if entry.name.startswith("."):
                    continue

                yield entry

    @staticmethod
    def _indexable(file: Path) -> bool:
        return file.suffix.lower() in LOCAL_DOCUMENT_EXTENSIONS and MINIFIED_MARKER not in file.name.lower()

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
        unsupported: Counter[str] = Counter()

        with self._connect(create=True) as connection:
            connection.execute("drop table if exists docs")
            connection.execute("create virtual table docs using fts5(source, title, path, body, tokenize='unicode61')")

            for source in sources:
                source_root = self.root / source

                for file in self._walk(source_root):
                    if not self._indexable(file):
                        # Grouped by type: one line naming .ps1 is actionable, a list of paths is not.
                        unsupported[file.suffix.lower() or file.name] += 1
                        continue

                    if documents >= 20_000:
                        skipped += 1
                        continue

                    try:
                        if file.stat().st_size > MAX_LOCAL_DOCUMENT_BYTES:
                            skipped += 1
                            continue

                        if file.suffix.lower() in LOCAL_MARKUP_EXTENSIONS:
                            text = decode(file.read_bytes())
                        else:
                            text = file.read_text(encoding="utf-8-sig")
                    except (OSError, UnicodeDecodeError):
                        skipped += 1
                        continue

                    relative = file.relative_to(source_root).as_posix()
                    title, body = _indexable_text(file, text)

                    # Enough for snippets without copying the whole corpus into the index.
                    connection.execute("insert into docs (source, title, path, body) values (?, ?, ?, ?)", (source, title, relative, body[:200_000]))
                    documents += 1

        # Commonest first, then alphabetical, so two runs over one tree read the same.
        ranked = tuple(sorted(unsupported.items(), key=lambda item: (-item[1], item[0])))

        return IndexStats(sources=len(sources), documents=documents, skipped=skipped, unsupported=ranked)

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
        candidate = resolve_document(self._source_root(source), path, allowed_extensions=LOCAL_DOCUMENT_EXTENSIONS)

        if not candidate.is_file():
            raise InvalidDocument(f"Document not found: {source}:{path}")

        if candidate.suffix.lower() not in LOCAL_MARKUP_EXTENSIONS:
            return read_document(candidate, f"{source}:{path}")

        # A saved page declares its own encoding, and is served as the text
        # the index matched rather than as markup.
        return read_document(candidate, f"{source}:{path}", decoder=lambda raw: text_of(decode(raw))[1])
