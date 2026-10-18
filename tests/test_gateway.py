"""
The Knowledge Gateway: the security boundary between the model and Grimoire.

These run against a temporary source tree with Grimoire's HTTP layer stubbed,
so the whole boundary is exercised without the server or the real corpus.
"""

from __future__ import annotations

import json

import pytest

from knowledge.gateway import gateway as gw
from knowledge.gateway.config import (
    ALLOWED_HOST,
    ALLOWED_PORT,
    DOCUMENT_EXTENSIONS,
    GRIMOIRE_BASE_URL,
    MAX_CONTEXT_CHARS,
    MAX_LOCAL_DOCUMENT_BYTES,
)
from knowledge.gateway.gateway import (
    DocumentHTMLParser,
    InvalidDocument,
    KnowledgeGateway,
)


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """A miniature Grimoire source tree, including the files that must not be served."""
    root = tmp_path / "sources"
    corpus = root / "payloadsallthethings"
    (corpus / ".git").mkdir(parents=True)
    (corpus / "docs").mkdir(parents=True)

    (corpus / "docs" / "ssrf.md").write_text(
        "# SSRF\n\nBody text.\n", encoding="utf-8"
    )
    (corpus / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://token@github.com/x/y\n', encoding="utf-8"
    )
    (corpus / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (corpus / "exploit.py").write_text("import os\n", encoding="utf-8")

    monkeypatch.setattr(gw, "GRIMOIRE_SOURCES_DIR", root)
    return root


@pytest.fixture
def gateway(sources):
    return KnowledgeGateway()


def parse(html: str) -> str:
    parser = DocumentHTMLParser()
    parser.feed(html)
    return parser.text()


# -- document allowlist --------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        ".env",
        "exploit.py",
        "docs/../.git/config",
        "id_rsa",
        "Makefile",
        "run.sh",
    ],
)
def test_non_document_files_are_refused(gateway, path):
    """
    Grimoire's own /doc refuses these; the local fast path must too.

    Every source directory is a git clone and the model controls `path`, so
    without the allowlist a prompt-injected document could exfiltrate git
    remotes, .env files and keys.
    """
    with pytest.raises((InvalidDocument, ValueError)):
        gateway.read("payloadsallthethings", path)


def test_secrets_are_not_leaked_even_though_the_file_exists(gateway, sources):
    assert (sources / "payloadsallthethings" / ".git" / "config").is_file()

    with pytest.raises(InvalidDocument) as excinfo:
        gateway.read("payloadsallthethings", ".git/config")

    assert "github.com" not in str(excinfo.value)


def test_documents_are_served(gateway):
    assert "# SSRF" in gateway.read("payloadsallthethings", "docs/ssrf.md")


def test_allowlist_matches_grimoires_document_policy():
    # Mirrors grimoire_app.config.DOC_EXT.
    assert ".md" in DOCUMENT_EXTENSIONS
    assert ".pdf" in DOCUMENT_EXTENSIONS
    assert ".ipynb" in DOCUMENT_EXTENSIONS

    for denied in (".py", ".sh", ".exe", ".zip", ".pem", ""):
        assert denied not in DOCUMENT_EXTENSIONS


# -- source and path containment -----------------------------------------


@pytest.mark.parametrize("source", [".", "..", "", "   ", "a/b", "a b", "x\x00y"])
def test_invalid_sources_are_refused(gateway, source):
    with pytest.raises((ValueError, InvalidDocument)):
        gateway.read(source, "docs/ssrf.md")


def test_dot_source_cannot_read_across_sources(gateway):
    """"." resolves to the sources root, which would defeat per-source scoping."""
    with pytest.raises(ValueError):
        gateway._source_root(".")


@pytest.mark.parametrize(
    "path",
    ["../secret.md", "docs/../../escape.md", "/etc/passwd", "..\\..\\escape.md"],
)
def test_paths_cannot_escape_the_source(gateway, path):
    with pytest.raises((ValueError, InvalidDocument)):
        gateway.read("payloadsallthethings", path)


def test_symlink_escape_is_rejected(gateway, sources, tmp_path):
    secret = tmp_path / "outside.md"
    secret.write_text("classified", encoding="utf-8")
    (sources / "payloadsallthethings" / "link.md").symlink_to(secret)

    with pytest.raises(InvalidDocument):
        gateway.read("payloadsallthethings", "link.md")


# -- resource bounds -----------------------------------------------------


def test_oversized_local_documents_are_refused(gateway, sources):
    big = sources / "payloadsallthethings" / "huge.md"
    big.write_text("x" * (MAX_LOCAL_DOCUMENT_BYTES + 1), encoding="utf-8")

    with pytest.raises(InvalidDocument) as excinfo:
        gateway.read("payloadsallthethings", "huge.md")

    assert "maximum readable size" in str(excinfo.value)


@pytest.mark.parametrize("value", [True, False])
def test_booleans_are_not_accepted_as_integers(gateway, value):
    # bool subclasses int, so limit=True would silently mean "one result".
    with pytest.raises(ValueError):
        gateway._validate_limit(value)

    with pytest.raises(ValueError):
        gateway._validate_max_chars(value)


# -- rendered formats defer to Grimoire ----------------------------------


@pytest.mark.parametrize("name", ["paper.pdf", "notebook.ipynb"])
def test_pdfs_and_notebooks_are_rendered_by_grimoire(gateway, sources, monkeypatch, name):
    """
    These exist on disk but must not be returned raw: a PDF is not UTF-8 and
    a notebook is base64-laden JSON. Grimoire extracts their text.
    """
    (sources / "payloadsallthethings" / name).write_bytes(b"%PDF-1.4 binary\x00bytes")

    monkeypatch.setattr(
        KnowledgeGateway,
        "_request",
        lambda self, endpoint, params=None: (
            '<article class="doc"><p>Extracted text.</p></article>'
        ),
    )

    assert gateway.read("payloadsallthethings", name) == "Extracted text."


def test_a_dropped_connection_reports_grimoire_unavailable(gateway, monkeypatch):
    from http.client import RemoteDisconnected

    from knowledge.gateway import GrimoireUnavailable

    def drop(*args, **kwargs):
        raise RemoteDisconnected("Remote end closed connection without response")

    monkeypatch.setattr(gw, "urlopen", drop)

    with pytest.raises(GrimoireUnavailable):
        gateway.search("ssrf")


# -- HTML fallback parser ------------------------------------------------


def test_void_tags_do_not_swallow_the_document():
    """<img> never produces an end tag, so a depth counter never recovered."""
    html = (
        '<article class="doc"><div class="origin"><img src="x.png">meta</div>'
        "<p>REAL BODY</p></article>"
    )

    assert parse(html) == "REAL BODY"


def test_nested_ignored_regions_do_not_leak():
    html = (
        '<article class="doc"><div class="origin">LEAK1<style>.x{}</style>LEAK2'
        "</div><p>body</p></article>"
    )
    text = parse(html)

    assert text == "body"
    assert "LEAK" not in text


def test_unbalanced_markup_does_not_truncate():
    html = '<article class="doc"><p>first</p></div><p>LAST</p></article>'
    text = parse(html)

    assert "first" in text
    assert "LAST" in text


def test_inline_elements_keep_their_separating_space():
    html = (
        '<article class="doc"><p><code>foo</code> <code>bar</code> '
        "<b>baz</b></p></article>"
    )

    assert parse(html) == "foo bar baz"


def test_preformatted_indentation_is_preserved():
    html = (
        '<article class="doc"><pre><code>def f():\n    return 1\n\n\n'
        "    x = 2\n</code></pre></article>"
    )
    text = parse(html)

    assert "    return 1" in text
    assert "    x = 2" in text


def test_scripts_and_styles_are_dropped():
    html = (
        '<article class="doc"><script>alert(1)</script><p>body</p>'
        "<style>.a{}</style></article>"
    )
    text = parse(html)

    assert text == "body"


def test_content_outside_the_article_is_ignored():
    html = '<nav>menu</nav><article class="doc"><p>body</p></article><footer>foot</footer>'

    assert parse(html) == "body"


# -- snippets ------------------------------------------------------------


def test_snippet_keeps_escaped_markup_from_the_document():
    """
    Grimoire escapes document text, then wraps matches in <mark>. Unescaping
    before stripping tags turned the document's own escaped markup back into
    tags and deleted it -- erasing the payloads a security corpus is made of.
    """
    snippet = (
        "&lt;div class=&quot;x&quot;&gt;<mark>hello</mark>&lt;/div&gt; "
        "and &lt;?php echo 1; ?&gt;"
    )
    cleaned = KnowledgeGateway._clean_snippet(snippet)

    assert cleaned == '<div class="x">hello</div> and <?php echo 1; ?>'


def test_snippet_rejects_non_strings():
    assert KnowledgeGateway._clean_snippet(None) is None
    assert KnowledgeGateway._clean_snippet(42) is None


# -- tool-facing responses -----------------------------------------------


def test_read_for_tool_echoes_the_values_it_actually_used(gateway):
    result = gateway.read_for_tool(
        source="  payloadsallthethings  ",
        path="docs\\ssrf.md",
        max_chars=2000,
    )

    # The model cites and re-sends these, so they must match what was served.
    assert result["source"] == "payloadsallthethings"
    assert result["path"] == "docs/ssrf.md"
    assert json.dumps(result)


def test_read_for_tool_reports_truncation(gateway):
    result = gateway.read_for_tool(
        source="payloadsallthethings",
        path="docs/ssrf.md",
        max_chars=1000,
    )

    assert result["truncated"] is False
    assert result["content_chars"] == len(result["content"])


def test_search_for_tool_echoes_the_normalized_query(gateway, monkeypatch):
    monkeypatch.setattr(KnowledgeGateway, "_request", lambda self, e, params=None: "[]")

    result = gateway.search_for_tool(query="   wifi   ")

    assert result["query"] == "wifi"


# -- endpoint ------------------------------------------------------------


def test_base_url_is_derived_from_the_allowed_host_and_port():
    # Restating it independently used to make a port change break every
    # KnowledgeGateway() at construction.
    assert GRIMOIRE_BASE_URL == f"http://{ALLOWED_HOST}:{ALLOWED_PORT}"
    assert KnowledgeGateway().base_url == GRIMOIRE_BASE_URL


@pytest.mark.parametrize(
    "url",
    ["http://10.0.0.5:8000", "https://grimoire.example.com", "http://127.0.0.1:9999"],
)
def test_non_local_grimoire_endpoints_are_refused(url):
    with pytest.raises(ValueError):
        KnowledgeGateway(base_url=url)


# -- symlink containment -------------------------------------------------


def test_in_tree_symlinks_cannot_launder_a_forbidden_file(gateway, sources):
    """
    The allowlist must apply to the file that is opened, not the name asked
    for. Grimoire sources are third-party git clones, so a repo shipping
    `readme.md -> .git/config` is a real input, not a hypothetical one.
    """
    corpus = sources / "payloadsallthethings"
    (corpus / "readme.md").symlink_to(corpus / ".git" / "config")

    with pytest.raises(InvalidDocument):
        gateway.read("payloadsallthethings", "readme.md")


def test_symlinked_directories_are_refused(gateway, sources):
    corpus = sources / "payloadsallthethings"
    (corpus / "alias").symlink_to(corpus / "docs")

    with pytest.raises(InvalidDocument):
        gateway.read("payloadsallthethings", "alias/ssrf.md")
