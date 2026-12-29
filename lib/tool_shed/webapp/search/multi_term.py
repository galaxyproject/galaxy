"""Evaluate Whoosh wildcard queries in memory proportional to the number of matching documents."""

import re
from array import array
from typing import Any

from whoosh.matching import (
    ListMatcher,
    NullMatcher,
)
from whoosh.query import (
    MultiTerm,
    Query,
    Term,
)
from whoosh.query.wrappers import WrappingQuery

from galaxy.exceptions import RequestParameterInvalidException

TWO_LETTERS_OR_DIGITS = re.compile(r"[^\W_]{2}")


class _MatchedTermListMatcher(ListMatcher):  # type: ignore[misc]  # whoosh is untyped
    """A list of scored documents that knows one matching term for each document."""

    def __init__(self, ids: list[int], scores: "array[float]", terms: list[tuple[str, bytes]]):
        super().__init__(ids, weights=scores)
        self._terms = terms

    def max_quality(self) -> float:
        # Whoosh drops the remaining documents once this is below the lowest score of the current top hits.
        # That comparison is wrong for weightings with a final() step, and the drop makes hit counts too low.
        return float("inf")

    def id(self) -> int:
        # Whoosh's matcher for ANDNOT queries can read the id of a matcher that is at its end.
        docnum: int = self._ids[min(self._i, len(self._ids) - 1)]
        return docnum

    def term(self) -> tuple[str, bytes] | None:
        return self._terms[self._i] if self.is_active() else None

    def copy(self) -> "_MatchedTermListMatcher":
        copy = self.__class__(self._ids, self._weights, self._terms)
        copy._i = self._i
        return copy


class StreamedMultiTerm(WrappingQuery):  # type: ignore[misc]  # whoosh is untyped
    """
    Match the same documents as the wrapped query, reading one term at a time.

    Whoosh expands a wildcard to all matching terms of the index and keeps the postings and scorer of
    each of them in memory for the whole search. ``*a*`` matches most of the vocabulary, which takes
    gigabytes on an index the size of the Main Tool Shed's. Adding up the scores term by term needs only
    one number per document.

    The score of a document is the sum of the scores of its matching terms. Whoosh does the same for up to
    1023 matching terms, and from there on gives all documents that match in a field the same score.

    Of the terms that match a document only the last one is available from ``Hit.matched_terms()``.
    """

    def matcher(self, searcher: Any, context: Any = None) -> Any:
        multi_term = self.child
        fieldname = multi_term.field()
        scores: dict[int, float] = {}
        last_terms: dict[int, tuple[str, bytes]] = {}
        for text in multi_term._btexts(searcher.reader()):
            if not text:
                continue
            term = (fieldname, text)
            postings = Term(fieldname, text).matcher(searcher, context)
            while postings.is_active():
                docnum = postings.id()
                scores[docnum] = scores.get(docnum, 0.0) + postings.score() * multi_term.boost
                last_terms[docnum] = term
                postings.next()
        if not scores:
            return NullMatcher()
        ids = sorted(scores)
        return _MatchedTermListMatcher(ids, array("d", (scores[i] for i in ids)), [last_terms[i] for i in ids])


def validate_search_term(search_term: str) -> None:
    """Reject terms like ``a`` or ``*`` that match nearly everything when they are searched with wildcards."""
    if not TWO_LETTERS_OR_DIGITS.search(search_term):
        raise RequestParameterInvalidException(
            "The search term has to contain at least two consecutive letters or digits."
        )


def stream_multi_terms(query: Query) -> Query:
    """Return query with all its wildcard, prefix and range queries replaced by StreamedMultiTerm."""

    def wrap(q: Query) -> Query:
        return StreamedMultiTerm(q) if isinstance(q, MultiTerm) else q

    return query.accept(wrap)
