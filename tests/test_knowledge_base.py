"""
The knowledge facade: routing, merging and containment across both sources.

KnowledgeBase is what the agent actually talks to, so this is where the
composed behaviour is pinned down -- which provider answers, what happens
when one of them is down, and that neither can be reached past.
"""

from __future__ import annotations

import pytest

from knowledge.gateway.base import KnowledgeBase
from knowledge.gateway.config import MAX_CONTEXT_CHARS, MAX_LIMIT
from knowledge.gateway.errors import GrimoireUnavailable, InvalidDocument
from knowledge.gateway.local import LocalKnowledge


class FakeGrimoire:
    """Stands in for the Grimoire provider."""

    def __init__(self, results=None, error=None, document="# Grimoire doc\n\nBody."):
        self.results = results if results is not None else []
        self.error = error
        self.document = document
        self.searches: list[dict] = []
        self.base_url = "http://127.0.0.1:8000"

    def search(self, query, category=None, limit=5):
        if self.error is not None:
            raise self.error

        self.searches.append({"query": query, "category": category, "limit": limit})
        return [dict(item) for item in self.results[:limit]]

    def read(self, source, path):
        if self.error is not None:
            raise self.error

        return self.document

    def read_for_tool(self, source, path, max_chars=12_000):
        content = self.read(source, path)
        return {
            "source": source,
            "path": path,
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
            "content_chars": min(len(content), max_chars),
        }


def grimoire_hit(path="ssrf.md"):
    return {
        "source": "payloadsallthethings",
        "title": "SSRF",
        "category": "wikis",
        "path": path,
        "snippet": "server side request forgery",
    }


@pytest.fixture
def knowledge(tmp_path):
    root = tmp_path / "knowledge"
    rust = root / "rust"
    rust.mkdir(parents=True)
    (rust / "ownership.md").write_text(
        "# Rust ownership\n\nThe borrow checker enforces lifetimes.\n",
        encoding="utf-8",
    )
    (rust / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

    local = LocalKnowledge(root=root, index_path=tmp_path / "state" / "k.db")
    local.reindex()
    return local


@pytest.fixture
def base(knowledge):
    return KnowledgeBase(grimoire=FakeGrimoire(), local=knowledge)


# -- routing -------------------------------------------------------------


def test_local_sources_are_read_locally(base):
    assert "borrow checker" in base.read("rust", "ownership.md")


def test_unknown_sources_go_to_grimoire(base):
    assert "Grimoire doc" in base.read("payloadsallthethings", "ssrf.md")


def test_local_sources_win_a_name_clash(tmp_path, knowledge):
    """The operator's own folder is deliberate; silently preferring a
    Grimoire source of the same name would lose their notes."""
    grimoire = FakeGrimoire(document="# Grimoire rust\n\nNot yours.")
    facade = KnowledgeBase(grimoire=grimoire, local=knowledge)

    assert "borrow checker" in facade.read("rust", "ownership.md")


def test_read_for_tool_echoes_validated_values(base):
    result = base.read_for_tool(source="  rust  ", path="./ownership.md")

    # The model cites these back, so they must match what was served.
    assert result["source"] == "rust"
    assert result["path"] == "ownership.md"
    assert result["origin"] == "local"


def test_read_for_tool_truncates_local_documents(base):
    result = base.read_for_tool(source="rust", path="ownership.md", max_chars=1000)

    assert result["truncated"] is False
    assert result["content_chars"] == len(result["content"])


# -- containment ---------------------------------------------------------


@pytest.mark.parametrize("path", [".env", "../../etc/passwd", "notes/../../x.md"])
def test_the_facade_adds_no_way_past_the_providers(base, path):
    with pytest.raises((InvalidDocument, ValueError)):
        base.read("rust", path)


def test_limit_is_capped(base):
    """A model emitting limit=1000000 must not reach SQLite verbatim."""
    with pytest.raises(ValueError):
        base.search("borrow", limit=0)

    base.search("borrow", limit=10_000)
    # The Grimoire provider is asked for no more than the ceiling allows.
    assert all(call["limit"] <= MAX_LIMIT for call in base.grimoire.searches)


def test_invalid_queries_surface(base):
    with pytest.raises(ValueError):
        base.search("   ")


# -- merging -------------------------------------------------------------


def test_results_from_both_sources_are_merged(knowledge):
    grimoire = FakeGrimoire(results=[grimoire_hit()])
    facade = KnowledgeBase(grimoire=grimoire, local=knowledge)

    origins = [hit["origin"] for hit in facade.search("borrow checker")]

    assert "local" in origins
    assert "grimoire" in origins


def test_local_results_come_first(knowledge):
    grimoire = FakeGrimoire(results=[grimoire_hit(), grimoire_hit("other.md")])
    facade = KnowledgeBase(grimoire=grimoire, local=knowledge)

    results = facade.search("borrow checker", limit=3)

    assert results[0]["origin"] == "local"


def test_the_limit_covers_both_sources(knowledge):
    grimoire = FakeGrimoire(results=[grimoire_hit(f"d{i}.md") for i in range(8)])
    facade = KnowledgeBase(grimoire=grimoire, local=knowledge)

    assert len(facade.search("borrow checker", limit=3)) == 3


def test_local_knowledge_answers_when_grimoire_is_down(knowledge):
    facade = KnowledgeBase(
        grimoire=FakeGrimoire(error=GrimoireUnavailable("refused")),
        local=knowledge,
    )

    results = facade.search("borrow checker")

    assert len(results) == 1
    assert results[0]["origin"] == "local"


def test_a_dead_grimoire_surfaces_when_nothing_local_matches(knowledge):
    facade = KnowledgeBase(
        grimoire=FakeGrimoire(error=GrimoireUnavailable("refused")),
        local=knowledge,
    )

    # An empty list here would read as "no such knowledge", which is a lie.
    with pytest.raises(GrimoireUnavailable):
        facade.search("kerberoasting")


def test_search_for_tool_echoes_the_normalized_query(base):
    assert base.search_for_tool(query="  borrow  ")["query"] == "borrow"


# -- context assembly ----------------------------------------------------


def test_retrieve_text_never_emits_an_unterminated_block(base, monkeypatch):
    documents = [
        {
            "source": "rust",
            "title": "t",
            "category": "c",
            "path": f"p{index}.md",
            "content": "X" * 9000,
        }
        for index in range(5)
    ]
    monkeypatch.setattr(
        KnowledgeBase,
        "retrieve",
        lambda self, query, category=None, limit=5: documents,
    )

    text = base.retrieve_text(query="q")

    assert len(text) <= MAX_CONTEXT_CHARS
    assert text.count("KNOWLEDGE DOCUMENT") == text.count("END DOCUMENT")
    assert text.rstrip().endswith("=====")


def test_retrieve_stops_reading_once_the_budget_is_spent(base, monkeypatch):
    results = [
        {"source": "rust", "title": None, "category": None, "path": f"d{i}.md",
         "snippet": None, "origin": "local"}
        for i in range(6)
    ]
    monkeypatch.setattr(
        KnowledgeBase,
        "search",
        lambda self, query, category=None, limit=5: results,
    )

    reads: list[str] = []

    def counted_read(self, source, path):
        reads.append(path)
        return "Y" * 8000

    monkeypatch.setattr(KnowledgeBase, "read", counted_read)

    base.retrieve(query="q", limit=6)

    # 24000 char budget / 8000 per document: no read after it is full.
    assert len(reads) == 3


# -- status --------------------------------------------------------------


def test_describe_reports_both_sources(base):
    state = base.describe()

    assert state["local"]["indexed"] is True
    assert state["local"]["documents"] == 1
    assert state["grimoire"]["available"] is True


def test_describe_never_raises_on_a_dead_grimoire(knowledge):
    facade = KnowledgeBase(
        grimoire=FakeGrimoire(error=GrimoireUnavailable("refused")),
        local=knowledge,
    )

    state = facade.describe()

    assert state["grimoire"]["available"] is False
    assert "refused" in state["grimoire"]["detail"]
    assert state["local"]["indexed"] is True


def test_multiple_terms_are_combined_with_and(knowledge):
    """
    Every term must match, the same rule Grimoire's own index applies.

    Worth pinning: it makes a broad query return nothing rather than
    everything, which is the opposite of what a reader might assume.
    """
    assert knowledge.search("borrow checker")
    assert knowledge.search("borrow kerberoasting") == []
