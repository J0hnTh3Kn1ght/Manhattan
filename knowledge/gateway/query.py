"""Query planning for the knowledge boundary.

Both backends reduce a query to an FTS5 MATCH expression that ANDs every
token, so a question phrased as a sentence matches nothing even when the
corpus holds the answer. Grimoire builds its own expression behind HTTP and
is third-party code, so the widening happens here, in front of both.

A plan is tried from its most precise stage to its broadest and stops at the
first stage that finds anything, so a query that works as written is never
widened: recall is bought only where there was nothing to lose.
"""

from __future__ import annotations

from re import split
from unicodedata import combining, normalize

#: Dropped only once the query as written found nothing. Words that carry
#: meaning in a security corpus are deliberately absent, such as "can" for the
#: CAN bus, "no", "all" and "key".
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

#: Terms the broadest stage searches for on their own. Each costs one query
#: per backend, so the ladder stays short.
MAX_FALLBACK_TERMS = 4

#: A one-character token carries no signal and matches almost everything.
MIN_TERM_CHARS = 2



def fold(text: str) -> str:
    """Text with its accents removed, the way the index already stores them.

    Both backends tokenize with FTS5's unicode61, which strips diacritics, so
    a query has to be stripped the same way to line up with it.

    Decomposing without then dropping the combining marks is worse than not
    decomposing at all: a mark is not a word character, so the split lands
    inside the word and "configuração" goes to the index as "configurac" AND
    "a" AND "o", which matches nothing.
    """
    return "".join(character for character in normalize("NFKD", text) if not combining(character))



def terms_of(query: str) -> list[str]:
    """The alphanumeric tokens both backends would search for, in order."""
    return [token for token in split(r"\W+", fold(query)) if token]



def plan(query: str) -> list[list[str]]:
    """Queries to try, most precise stage first; the results of one stage are unioned. Empty when nothing is searchable.

    Stage 1 is the query as written, which is the only stage a working query
    ever reaches. Stage 2 drops filler words, which is what turns a question
    into the keywords an index actually holds. Stage 3 searches the most
    distinctive terms separately, giving the union neither backend can express.

    Every stage is folded. For an ASCII query that is the query itself, and it
    is the only way an accented one survives Grimoire, whose own tokenizer is
    third-party code behind HTTP and splits such a word into fragments.
    """
    tokens = terms_of(query)
    folded = fold(query)

    # A query of only combining marks folds away to nothing. Grimoire refuses
    # an empty query with a ValueError, which is not a GatewayError and would
    # reach the model as "query cannot be empty" for a query that was not.
    if not folded.strip():
        return []

    stages: list[list[str]] = [[folded]]

    if not tokens:
        return stages

    content = [token for token in tokens if token.lower() not in STOPWORDS and len(token) >= MIN_TERM_CHARS]

    # Every word was filler: the query as written is all there is to go on.
    if not content:
        return stages

    if len(content) < len(tokens):
        stages.append([" ".join(content)])

    if len(content) > 1:
        # Longest first: a rare, specific word discriminates better than a short one.
        stages.append(sorted(content, key=len, reverse=True)[:MAX_FALLBACK_TERMS])

    return stages
