"""Check that a submitted book really exists (Google Books API, no key needed for low volume).

Set GOOGLE_BOOKS_API_KEY for higher quotas. Returns None when nothing matches.
"""
import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

API = "https://www.googleapis.com/books/v1/volumes"


@dataclass
class FoundBook:
    title: str
    author: str
    isbn: str | None
    description: str = ""
    categories: list[str] = field(default_factory=list)
    year: int | None = None
    rating_avg: float | None = None
    rating_count: int = 0


def _query(isbn: str | None, title: str | None, author: str | None) -> str:
    if isbn:
        return f"isbn:{isbn.replace('-', '').strip()}"
    q = f'intitle:"{title}"'
    if author:
        q += f' inauthor:"{author}"'
    return q


def google_books_lookup(isbn: str | None = None, title: str | None = None, author: str | None = None,
                        timeout: float = 10.0) -> FoundBook | None:
    if not isbn and not title:
        return None
    params = {"q": _query(isbn, title, author), "maxResults": "1", "printType": "books"}
    if os.environ.get("GOOGLE_BOOKS_API_KEY"):
        params["key"] = os.environ["GOOGLE_BOOKS_API_KEY"]
    url = f"{API}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        data = json.load(resp)
    items = data.get("items") or []
    if not items:
        return None
    v = items[0].get("volumeInfo", {})
    ids = {i.get("type"): i.get("identifier") for i in v.get("industryIdentifiers", [])}
    year = v.get("publishedDate", "")[:4]
    return FoundBook(
        title=v.get("title", title or ""),
        author=", ".join(v.get("authors", [])) or (author or ""),
        isbn=ids.get("ISBN_13") or ids.get("ISBN_10") or isbn,
        description=v.get("description", "")[:3000],
        categories=v.get("categories", []),
        year=int(year) if year.isdigit() else None,
        rating_avg=v.get("averageRating"),
        rating_count=v.get("ratingsCount", 0),
    )
