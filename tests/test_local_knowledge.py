"""
Local knowledge: the operator's own documents under knowledge/.

This is a second route to the filesystem, so it is a second thing to get
right. Containment is tested as carefully as the Grimoire side.
"""

from __future__ import annotations

import pytest

from knowledge.gateway.errors import InvalidDocument
from knowledge.gateway.local import LocalKnowledge


@pytest.fixture
def knowledge(tmp_path):
    """A knowledge tree with documents, code folders and things to refuse."""
    root = tmp_path / "knowledge"

    rust = root / "rust"
    rust.mkdir(parents=True)
    (rust / "ownership.md").write_text(
        "# Rust ownership\n\nThe borrow checker enforces lifetimes.\n",
        encoding="utf-8",
    )
    (rust / "notes").mkdir()
    (rust / "notes" / "async.md").write_text(
        "# Async Rust\n\nFutures are lazy; tokio drives them.\n", encoding="utf-8"
    )

    go = root / "go"
    go.mkdir()
    (go / "goroutines.md").write_text(
        "# Goroutines\n\nChannels communicate between goroutines.\n",
        encoding="utf-8",
    )

    # Things that must never be served or indexed.
    (rust / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (rust / "build.py").write_text("import os\n", encoding="utf-8")
    (rust / ".git").mkdir()
    (rust / ".git" / "config").write_text("[remote]\n", encoding="utf-8")

    # Code directories that are not knowledge.
    (root / "gateway").mkdir()
    (root / "gateway" / "config.py").write_text("X = 1\n", encoding="utf-8")
    (root / "offensive-security").mkdir()
    (root / "offensive-security" / "readme.md").write_text("code\n", encoding="utf-8")

    return LocalKnowledge(root=root, index_path=tmp_path / "state" / "knowledge.db")


# -- sources -------------------------------------------------------------


def test_each_folder_is_a_source(knowledge):
    assert knowledge.sources() == ("go", "rust")


def test_code_directories_are_not_sources(knowledge):
    sources = knowledge.sources()

    assert "gateway" not in sources
    assert "offensive-security" not in sources


def test_missing_root_is_not_an_error(tmp_path):
    local = LocalKnowledge(root=tmp_path / "absent", index_path=tmp_path / "i.db")

    assert local.sources() == ()
    assert local.search("anything") == []


# -- indexing ------------------------------------------------------------


def test_reindex_counts_documents(knowledge):
    stats = knowledge.reindex()

    assert stats.sources == 2
    assert stats.documents == 3  # two rust, one go
    assert knowledge.index_summary() == {"go": 1, "rust": 2}


def test_indexing_ignores_code_and_secrets(knowledge):
    knowledge.reindex()

    # .env, .py and .git/config are not indexable extensions.
    assert knowledge.search("API_KEY") == []
    assert knowledge.search("import os") == []


def test_reindex_is_idempotent_and_drops_deleted_files(knowledge):
    knowledge.reindex()
    (knowledge.root / "go" / "goroutines.md").unlink()
    knowledge.reindex()

    assert knowledge.index_summary() == {"rust": 2}
    assert knowledge.search("channels") == []


def test_oversized_files_are_skipped(knowledge, monkeypatch):
    from knowledge.gateway import local as local_module

    monkeypatch.setattr(local_module, "MAX_LOCAL_DOCUMENT_BYTES", 32)
    stats = knowledge.reindex()

    assert stats.skipped >= 1


# -- search --------------------------------------------------------------


def test_search_finds_documents(knowledge):
    knowledge.reindex()
    hits = knowledge.search("borrow checker")

    assert len(hits) == 1
    assert hits[0]["source"] == "rust"
    assert hits[0]["path"] == "ownership.md"
    assert hits[0]["title"] == "Rust ownership"
    assert hits[0]["origin"] == "local"
    assert "borrow checker" in hits[0]["snippet"]


def test_search_in_a_subdirectory(knowledge):
    knowledge.reindex()
    hits = knowledge.search("tokio")

    assert hits[0]["path"] == "notes/async.md"


def test_category_scopes_to_one_source(knowledge):
    knowledge.reindex()

    hits = knowledge.search("channels", category="go")

    assert hits and all(h["source"] == "go" for h in hits)
    # A term that only exists in another source must not leak through.
    assert knowledge.search("borrow", category="go") == []


def test_search_before_indexing_returns_nothing(knowledge):
    # Local knowledge is optional; an unbuilt index must not raise.
    assert knowledge.search("borrow checker") == []


@pytest.mark.parametrize("query", ["", "   ", "!!!", '"', "AND OR NOT"])
def test_hostile_queries_do_not_break_fts(knowledge, query):
    knowledge.reindex()

    # FTS operator syntax must be treated as text, never as an expression.
    assert isinstance(knowledge.search(query), list)


def test_limit_is_respected(knowledge):
    knowledge.reindex()

    assert len(knowledge.search("rust OR goroutines OR borrow", limit=1)) <= 1


# -- reading and containment ---------------------------------------------


def test_documents_are_readable(knowledge):
    assert "borrow checker" in knowledge.read("rust", "ownership.md")
    assert "tokio" in knowledge.read("rust", "notes/async.md")


@pytest.mark.parametrize("path", [".env", "build.py", ".git/config", "id_rsa"])
def test_non_document_files_are_refused(knowledge, path):
    with pytest.raises(InvalidDocument):
        knowledge.read("rust", path)


def test_secrets_are_not_echoed_in_the_error(knowledge):
    with pytest.raises(InvalidDocument) as excinfo:
        knowledge.read("rust", ".env")

    assert "API_KEY" not in str(excinfo.value)


@pytest.mark.parametrize(
    "path", ["../go/goroutines.md", "notes/../../go/goroutines.md", "/etc/passwd"]
)
def test_paths_cannot_escape_the_source(knowledge, path):
    with pytest.raises((InvalidDocument, ValueError)):
        knowledge.read("rust", path)


@pytest.mark.parametrize("source", [".", "..", "", "gateway", "a/b", "nope"])
def test_invalid_sources_are_refused(knowledge, source):
    with pytest.raises((InvalidDocument, ValueError)):
        knowledge.read(source, "ownership.md")


def test_symlinks_out_of_the_tree_are_refused(knowledge, tmp_path):
    secret = tmp_path / "outside.md"
    secret.write_text("classified", encoding="utf-8")
    (knowledge.root / "rust" / "link.md").symlink_to(secret)

    with pytest.raises(InvalidDocument):
        knowledge.read("rust", "link.md")


def test_symlinks_are_not_indexed(knowledge, tmp_path):
    secret = tmp_path / "outside.md"
    secret.write_text("classified material\n", encoding="utf-8")
    (knowledge.root / "rust" / "link.md").symlink_to(secret)

    knowledge.reindex()

    assert knowledge.search("classified") == []


def test_oversized_documents_are_refused(knowledge, monkeypatch):
    from knowledge.gateway import local as local_module

    monkeypatch.setattr(local_module, "MAX_LOCAL_DOCUMENT_BYTES", 8)

    with pytest.raises(InvalidDocument) as excinfo:
        knowledge.read("rust", "ownership.md")

    assert "maximum readable size" in str(excinfo.value)


def test_missing_documents_report_clearly(knowledge):
    with pytest.raises(InvalidDocument) as excinfo:
        knowledge.read("rust", "absent.md")

    assert "not found" in str(excinfo.value)


def test_in_tree_symlinks_cannot_launder_a_forbidden_file(knowledge):
    """An allowed extension pointing at a forbidden file must not pass."""
    rust = knowledge.root / "rust"
    (rust / "innocent.md").symlink_to(rust / ".git" / "config")

    with pytest.raises(InvalidDocument):
        knowledge.read("rust", "innocent.md")


def test_symlinked_directories_are_refused(knowledge):
    rust = knowledge.root / "rust"
    (rust / "alias").symlink_to(rust / "notes")

    with pytest.raises(InvalidDocument):
        knowledge.read("rust", "alias/async.md")
