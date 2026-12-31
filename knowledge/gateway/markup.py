"""HTML reduced to the text a reader and an index can use.

Indexing and reading both come through here, so a search matches the text a
read returns. Grimoire's own pages go through gateway.DocumentHTMLParser.
"""

from __future__ import annotations

from html.parser import HTMLParser
from re import IGNORECASE, search, sub

from .config import HTML_BLOCK_ELEMENTS, HTML_DISCARDED_ELEMENTS, MAX_TITLE_CHARS





class _TextExtractor(HTMLParser):
    """Collects the title and the visible text, dropping everything else."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)

        self._title: list[str] = []
        self._text: list[str] = []
        self._discarding = 0
        self._titling = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Nothing opened in the head reaches the body.
        if tag == "body":
            self._discarding = 0

        if tag in HTML_DISCARDED_ELEMENTS:
            self._discarding += 1
            return

        # The page's own title only. An icon carries <svg><title>.
        if tag == "title" and not self._discarding and not self._title:
            self._titling = True
            return

        if tag in HTML_BLOCK_ELEMENTS:
            self._text.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in HTML_BLOCK_ELEMENTS:
            self._text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in HTML_DISCARDED_ELEMENTS:
            # A stray closing tag does not count.
            self._discarding = max(0, self._discarding - 1)
            return

        if tag == "title":
            self._titling = False
            return

        if tag in HTML_BLOCK_ELEMENTS:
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
    """Decode a saved page, honouring the charset it declares. Latin-1 is last because it accepts any byte."""
    candidates: list[str] = []

    # <meta charset="..."> or its Content-Type form, declared in the first bytes of a page.
    declared = search(rb"""<meta[^>]*?charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", data[:2048], IGNORECASE)

    if declared is not None:
        candidates.append(declared.group(1).decode("ascii", "ignore"))

    # cp1252 is what the web usually means by "latin-1".
    candidates += ["utf-8-sig", "cp1252"]

    for codec in candidates:
        try:
            # Only utf-8-sig drops the BOM itself.
            return data.decode(codec).lstrip("\ufeff")
        except (LookupError, UnicodeDecodeError):
            continue

    return data.decode("latin-1")



def text_of(markup: str) -> tuple[str, str]:
    """A page's ``<title>`` and its visible text. Either may be empty."""
    extractor = _TextExtractor()
    extractor.feed(markup)
    extractor.close()

    return extractor.title, extractor.text
