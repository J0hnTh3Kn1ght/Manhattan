"""HTML reduced to the text a reader and an index can use.

Indexed raw, a page makes "div" match the whole folder. Read raw, it spends
the context window on attributes. Indexing and reading both come through here,
so a search matches the text a read returns.

Not gateway.DocumentHTMLParser: that one scopes to Grimoire's
``<article class="doc">``, which a saved page does not have.
"""

from __future__ import annotations

from html.parser import HTMLParser
from re import IGNORECASE, search, sub

from .config import MAX_TITLE_CHARS

# HTMLParser hands each to handle_data as one raw blob.
# Not "head": nothing in it reaches handle_data uncovered, and real pages leave it unclosed, which swallowed everything after it.
DISCARDED_ELEMENTS: frozenset[str] = frozenset({"script", "style", "noscript", "template", "svg"})

# End a line of prose, or "<li>one</li><li>two</li>" indexes as "onetwo".
BLOCK_ELEMENTS: frozenset[str] = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
        "main", "nav", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul",
    }
)

# A page declares its encoding in <head>; past this the bytes are body.
CHARSET_SCAN_BYTES = 2048

# <meta charset="..."> and the Content-Type form. Anchored to the tag, since [^>]* cannot cross one.
# A charset in a comment or a URL must not decide the page: latin-1 rejects no byte, so a wrong guess is silent mojibake.
# Not precompiled: binding the name "compile" is what test_boundary refuses.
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
        # Anything open above the body was head furniture, or never closed.
        if tag == "body":
            self._discarding = 0

        if tag in DISCARDED_ELEMENTS:
            self._discarding += 1
            return

        # The page's own title only: an icon carries <svg><title>, and some pages repeat the element.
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

    Latin-1 last: no byte sequence is invalid in it, so a page may come out
    with wrong accents but is never lost.
    """
    candidates: list[str] = []
    declared = search(CHARSET_PATTERN, data[:CHARSET_SCAN_BYTES], IGNORECASE)

    if declared is not None:
        candidates.append(declared.group(1).decode("ascii", "ignore"))

    # cp1252 is what the web usually means by "latin-1", and the only one of the two that can still reject a byte.
    candidates += ["utf-8-sig", "cp1252"]

    for codec in candidates:
        try:
            # A declared charset wins above, and only utf-8-sig drops the BOM.
            return data.decode(codec).lstrip("\ufeff")
        except (LookupError, UnicodeDecodeError):
            continue

    return data.decode("latin-1")



def text_of(markup: str) -> tuple[str, str]:
    """A page's ``<title>`` and its visible text. Either may be empty.

    Malformed markup is not an error: whatever text HTMLParser recovered is
    still worth indexing.
    """
    extractor = _TextExtractor()
    extractor.feed(markup)
    extractor.close()

    return extractor.title, extractor.text
