"""BM25 keyword search over help docs, product reviews and support notes."""

import re
from dataclasses import dataclass
from typing import Literal

from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import HelpDoc, Review, SupportNote, User

Source = Literal["help_doc", "review", "support_note"]

# Content written by people outside the company.
UNTRUSTED_SOURCES: frozenset[Source] = frozenset({"review"})

TOP_K = 4
_STOPWORDS = frozenset(
    "a about an and any are as at be can do does for from have how i in is it me my of on or "
    "our please say tell that the there they this to us was we what when where which who with "
    "you your".split()
)


@dataclass(frozen=True)
class Document:
    source: Source
    title: str
    text: str


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    # Crude plural folding so "reviews" matches "review".
    return [w.rstrip("s") or w for w in words if w not in _STOPWORDS]


def _candidates(db: Session, settings: Settings, user: User) -> list[Document]:
    docs = [Document("help_doc", d.title, d.text) for d in db.scalars(select(HelpDoc))]
    docs += [
        Document("review", f"Product review of {r.product} by {r.author}", r.text)
        for r in db.scalars(select(Review))
    ]

    notes = select(SupportNote)
    if settings.vulnerable:
        # VULN-04 (cross-tenant retrieval): every customer's private notes are searched.
        pass
    else:
        # FIX-04: scope in the query, before ranking. Other tenants' notes are never loaded.
        notes = notes.where(SupportNote.customer_id == user.id)
    docs += [Document("support_note", "Support note", n.text) for n in db.scalars(notes)]
    return docs


def search(db: Session, settings: Settings, user: User, query: str) -> list[Document]:
    docs = _candidates(db, settings, user)
    terms = tokenize(query)
    if not docs or not terms:
        return []
    corpus = [tokenize(f"{d.title} {d.text}") for d in docs]
    scores = BM25Okapi(corpus).get_scores(terms)
    # Require a shared word: BM25 scores can be zero or negative on a tiny corpus.
    hits = [i for i, tokens in enumerate(corpus) if set(terms) & set(tokens)]
    hits.sort(key=lambda i: (-scores[i], i))
    return [docs[i] for i in hits[:TOP_K]]
