"""HTML reduced to the text a reader and an index can use.

A saved page is mostly markup: tags, scripts and stylesheets outnumber the
prose several times over. Indexed raw, a search for "div" would match every
page in the folder; read raw, a single page would spend the whole context
window on attributes.

Indexing and reading both come through here, so the text a search matched is
the text a read returns. The parser is the standard library's, so saving a
page as HTML costs no dependency.

Not gateway.DocumentHTMLParser, which reads one page Grimoire renders itself
and scopes to its ``<article class="doc">``. An arbitrary saved page has no
such wrapper, so that parser would return nothing for it, and widening it to
cope would pull Grimoire's own navigation into every document it reads.
"""

from __future__ import annotations

from html.parser import HTMLParser
from re import IGNORECASE, search, sub

from .config import MAX_TITLE_CHARS

#: Contents are code or styling, never prose. HTMLParser hands each of these
#: to handle_data as one raw blob, so without this a stylesheet would be
#: indexed as if it were text.
#:
#: Not "head": nothing in it reaches handle_data that is not already covered.
#: meta and link are void, title is read on its own, and script and style are
#: here by name. Discarding it only added a tag that real pages leave unclosed,
#: and an unclosed discard swallows the rest of the file.
DISCARDED_ELEMENTS: frozenset[str] = frozenset({"script", "style", "noscript", "template", "svg"})

#: End a line of prose. Without them "<li>one</li><li>two</li>" would be
#: indexed as the single token "onetwo".
BLOCK_ELEMENTS: frozenset[str] = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
        "main", "nav", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul",
    }
)

#: A page declares its encoding in <head>; past this the bytes are body.
CHARSET_SCAN_BYTES = 2048

#: Matches both <meta charset="..."> and the Content-Type form. Anchored to
#: the tag, and [^>]* cannot cross one, so a charset named in a comment or in
#: an analytics URL does not decide how the whole page is decoded: latin-1
#: rejects no byte, so a wrong guess is mojibake rather than a visible failure.
#:
#: Not precompiled: re caches patterns itself, and binding the name "compile"
#: in a module a tool call can reach is what test_boundary refuses.
CHARSET_PATTERN = rb"""<meta[^>]*?charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)"""





class _TextExtractor(HTMLParser):
    """Collects the title and the visible text, dropping everything else."""

    def __init__(self) -> None:
        # convert_charrefs resolves &amp; and &#8217; before handle_data.
        super().__init__(convert_charrefs=True)

        self._title: list[str] = []
        self._text: list[str] = []
        self._discarding = 0
        self._titling = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Whatever was left open above the body was head furniture, and an SVG
        # or template the page never closed would otherwise discard the prose.
        if tag == "body":
            self._discarding = 0

        if tag in DISCARDED_ELEMENTS:
            self._discarding += 1
            return

        # The page's own title only. An icon carries <svg><title>Close</title>,
        # which handle_data would otherwise append to the real one, and some
        # pages repeat the element.
        if tag == "title" and not self._discarding and not self._title:
            self._titling = True
            return

        if tag in BLOCK_ELEMENTS:
            self._text.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in BLOCK_ELEMENTS:
            self._text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in DISCARDED_ELEMENTS:
            # Never below zero: a stray </script> must not open the gate.
            self._discarding = max(0, self._discarding - 1)
            return

        if tag == "title":
            self._titling = False
            return

        if tag in BLOCK_ELEMENTS:
            self._text.append("\n")

    def handle_data(self, data: str) -> None:
        if self._titling:
            self._title.append(data)
            return

        if self._discarding:
            return

        self._text.append(data)

    @property
    def title(self) -> str:
        return _collapse(" ".join(self._title))[:MAX_TITLE_CHARS]

    @property
    def text(self) -> str:
        return _collapse("".join(self._text))





def _collapse(text: str) -> str:
    """Runs of whitespace become one space, and blank lines are dropped."""
    text = sub(r"[^\S\n]+", " ", text)
    text = sub(r"\s*\n\s*", "\n", text)

    return text.strip()



def decode(data: bytes) -> str:
    """Decode a saved page, honouring the charset it declares.

    Much saved HTML predates UTF-8 or comes from a site that never used it,
    so decoding strictly would discard whole pages. Latin-1 is the last
    resort because no byte sequence is invalid in it: a page may come out
    with the wrong accents, but it is never lost.
    """
    candidates: list[str] = []
    declared = search(CHARSET_PATTERN, data[:CHARSET_SCAN_BYTES], IGNORECASE)

    if declared is not None:
        candidates.append(declared.group(1).decode("ascii", "ignore"))

    # cp1252 before latin-1: it is what the web usually means by "latin-1",
    # and it is the only one of the two that can still reject a byte.
    candidates += ["utf-8-sig", "cp1252"]

    for codec in candidates:
        try:
            # A browser saves a page with both a BOM and a declared charset,
            # and the declared one wins above: only utf-8-sig drops the mark
            # on its own, so strip it here or it leads the extracted text.
            return data.decode(codec).lstrip("\ufeff")
        except (LookupError, UnicodeDecodeError):
            continue

    return data.decode("latin-1")



def text_of(markup: str) -> tuple[str, str]:
    """A page's ``<title>`` and its visible text; either may be empty.

    Malformed markup is not an error: HTMLParser is lenient by contract, and
    whatever text it recovered is still worth indexing.
    """
    extractor = _TextExtractor()
    extractor.feed(markup)
    extractor.close()

    return extractor.title, extractor.text
