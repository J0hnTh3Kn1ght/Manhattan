"""Query planning for the knowledge boundary.

Both backends AND every token of a query, so a question phrased as a sentence
rarely matches. Stages run most precise first and stop at the first that finds
anything.
"""

from __future__ import annotations

from re import split
from unicodedata import combining, normalize

# Dropped when the query as written finds nothing.
# Words with meaning in a security corpus are left out, such as "can" for the CAN bus.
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



def fold(text: str) -> str:
    """Text with its accents removed, the way both indexes store it."""
    return "".join(character for character in normalize("NFKD", text) if not combining(character))



def terms_of(query: str) -> list[str]:
    """The alphanumeric tokens both backends would search for, in order."""
    return [token for token in split(r"\W+", fold(query)) if token]



def plan(query: str) -> list[list[str]]:
    """Queries to try, most precise stage first. Empty when nothing is searchable.

    Stage 1 is the query as written, stage 2 drops filler words, and stage 3
    searches the most distinctive terms separately, joining their results.
    """
    tokens = terms_of(query)
    folded = fold(query)

    # Grimoire refuses an empty query.
    if not folded.strip():
        return []

    stages: list[list[str]] = [[folded]]
    # A one-character token matches almost everything.
    content = [token for token in tokens if token.lower() not in STOPWORDS and len(token) >= 2]

    if not content:
        return stages

    if len(content) < len(tokens):
        stages.append([" ".join(content)])

    if len(content) > 1:
        # Longest first, as the most distinctive. Four at most, since each costs one query per backend.
        stages.append(sorted(content, key=len, reverse=True)[:4])

    return stages
