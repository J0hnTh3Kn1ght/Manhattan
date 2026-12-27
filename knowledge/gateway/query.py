"""Query planning for the knowledge boundary.

Both backends AND every token of a query, so a question phrased as a sentence
matches nothing even when the corpus holds the answer. Grimoire builds its
expression behind HTTP, so the widening happens here, in front of both.

Stages run most precise first and stop at the first that finds anything: a
query that works as written is never widened.
"""

from __future__ import annotations

from re import split
from unicodedata import combining, normalize

# Dropped only once the query as written found nothing.
# Words with meaning in a security corpus are absent on purpose: "can" for the CAN bus, "no", "all", "key".
STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "an", "and", "any", "are", "as", "at", "be", "been", "being", "but", "by",
        "do", "does", "doing", "for", "from", "give", "had", "has", "have", "how", "i", "if",
        "in", "into", "is", "it", "its", "me", "my", "of", "on", "or", "our", "please", "should",
        "so", "some", "tell", "than", "that", "the", "their", "them", "then", "there", "these",
        "they", "this", "to", "upon", "us", "want", "was", "we", "were", "what", "when", "where",
        "which", "while", "who", "whom", "why", "will", "with", "would", "you", "your",
    }
)

# Terms the broadest stage searches alone. Each costs one query per backend.
MAX_FALLBACK_TERMS = 4

# A one-character token carries no signal and matches almost everything.
MIN_TERM_CHARS = 2



def fold(text: str) -> str:
    """Text with its accents removed, the way the index already stores them.

    Both backends tokenize with unicode61, which strips diacritics. Dropping
    the combining marks is the load-bearing half: decompose without it and the
    word split lands inside the word, sending "configuração" to the index as
    "configurac" AND "a" AND "o", which matches nothing.
    """
    return "".join(character for character in normalize("NFKD", text) if not combining(character))



def terms_of(query: str) -> list[str]:
    """The alphanumeric tokens both backends would search for, in order."""
    return [token for token in split(r"\W+", fold(query)) if token]



def plan(query: str) -> list[list[str]]:
    """Queries to try, most precise stage first, with one stage's results unioned. Empty when nothing is searchable.

    Stage 1 is the query as written, the only stage a working query reaches.
    Stage 2 drops filler words. Stage 3 searches the most distinctive terms
    separately, the union neither backend can express.

    Every stage is folded, which is the only way an accented query survives
    Grimoire's own tokenizer.
    """
    tokens = terms_of(query)
    folded = fold(query)

    # Only combining marks folds away to nothing, and Grimoire refuses an empty query with a ValueError that is not a GatewayError.
    if not folded.strip():
        return []

    stages: list[list[str]] = [[folded]]

    if not tokens:
        return stages

    content = [token for token in tokens if token.lower() not in STOPWORDS and len(token) >= MIN_TERM_CHARS]

    if not content:
        return stages

    if len(content) < len(tokens):
        stages.append([" ".join(content)])

    if len(content) > 1:
        # Longest first: a rare word discriminates better than a short one.
        stages.append(sorted(content, key=len, reverse=True)[:MAX_FALLBACK_TERMS])

    return stages
