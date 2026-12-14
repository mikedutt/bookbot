"""Build the catalog from Open Library's free monthly data dumps.

Download from https://openlibrary.org/developers/dumps :
  ol_dump_works_latest.txt.gz        (title, subjects, description, author keys)
  ol_dump_authors_latest.txt.gz      (author names)
  ol_dump_ratings_latest.txt.gz      (star ratings:   work, edition, rating, date)
  ol_dump_reading-log_latest.txt.gz  (shelvings:      work, edition, shelf, date)

Popularity = ratings + reading-log shelvings. We keep the CATALOG_SIZE most popular works,
merge duplicates (same normalized title + author), and load them into the database.
No LLM is used here.
"""
import gzip
import heapq
import json
import logging
import re
from collections import Counter, defaultdict
from typing import Iterator

from .. import config, db

log = logging.getLogger(__name__)
_YEAR = re.compile(r"(\d{4})")


def _open(path: str):
    return gzip.open(path, "rt", encoding="utf-8") if path.endswith(".gz") else open(path, encoding="utf-8")


def _rows(path: str) -> Iterator[list[str]]:
    with _open(path) as fh:
        for line in fh:
            yield line.rstrip("\n").split("\t")


def _short_key(key: str) -> str:
    return key.rsplit("/", 1)[-1]  # "/works/OL45804W" -> "OL45804W"


def count_signals(ratings_path: str, reading_log_path: str):
    """One pass over each signal dump -> per-work popularity and rating sums."""
    rating_sum: dict[str, int] = defaultdict(int)
    rating_n: Counter = Counter()
    shelved: Counter = Counter()
    for row in _rows(ratings_path):
        if len(row) < 3 or not row[2].strip().isdigit():
            continue
        w = _short_key(row[0])
        rating_sum[w] += int(row[2])
        rating_n[w] += 1
    for row in _rows(reading_log_path):
        if len(row) >= 3:
            shelved[_short_key(row[0])] += 1
    popularity = Counter(shelved)
    popularity.update(rating_n)
    return popularity, rating_sum, rating_n


def _description(raw) -> str:
    if isinstance(raw, dict):
        raw = raw.get("value", "")
    return (raw or "").strip()


def _year(work: dict) -> int | None:
    m = _YEAR.search(str(work.get("first_publish_date", "")))
    return int(m.group(1)) if m else None


def load_works(works_path: str, wanted: set[str]) -> dict[str, dict]:
    works = {}
    for row in _rows(works_path):
        if len(row) < 5 or row[0] != "/type/work":
            continue
        key = _short_key(row[1])
        if key not in wanted:
            continue
        try:
            w = json.loads(row[4])
        except json.JSONDecodeError:
            continue
        if not w.get("title"):
            continue
        works[key] = {
            "title": w["title"].strip(),
            "author_keys": [
                _short_key(a["author"]["key"])
                for a in w.get("authors", [])
                if isinstance(a, dict) and isinstance(a.get("author"), dict) and "key" in a["author"]
            ],
            "subjects": [s for s in w.get("subjects", []) if isinstance(s, str)][:25],
            "description": _description(w.get("description"))[:3000],
            "first_year": _year(w),
        }
    return works


def load_author_names(authors_path: str, wanted: set[str]) -> dict[str, str]:
    names = {}
    for row in _rows(authors_path):
        if len(row) < 5 or row[0] != "/type/author":
            continue
        key = _short_key(row[1])
        if key in wanted:
            try:
                names[key] = json.loads(row[4]).get("name", "").strip()
            except json.JSONDecodeError:
                pass
    return names


def build_catalog(conn, works_path, authors_path, ratings_path, reading_log_path, size=None) -> int:
    size = size or config.CATALOG_SIZE
    log.info("Counting popularity signals...")
    popularity, rating_sum, rating_n = count_signals(ratings_path, reading_log_path)
    # Take extra candidates: some keys are redirects/deleted and duplicates get merged away.
    candidates = heapq.nlargest(int(size * 1.2) + 10, popularity.items(), key=lambda kv: kv[1])
    wanted = {k for k, _ in candidates}
    log.info("Loading %d candidate works...", len(wanted))
    works = load_works(works_path, wanted)
    author_keys = {a for w in works.values() for a in w["author_keys"][:1]}
    names = load_author_names(authors_path, author_keys)

    # Merge duplicates (same work catalogued twice) before inserting.
    merged: dict[str, dict] = {}
    for key, w in works.items():
        author = names.get(w["author_keys"][0], "") if w["author_keys"] else ""
        nk = db.norm_key(w["title"], author)
        rec = {
            "work_key": key, "title": w["title"], "author": author, "subjects": w["subjects"],
            "description": w["description"], "first_year": w["first_year"],
            "popularity": popularity[key], "rsum": rating_sum.get(key, 0), "rn": rating_n.get(key, 0),
        }
        if nk in merged:
            keep, other = sorted([merged[nk], rec], key=lambda r: -r["popularity"])
            keep["popularity"] += other["popularity"]
            keep["rsum"] += other["rsum"]
            keep["rn"] += other["rn"]
            keep["subjects"] = list(dict.fromkeys(keep["subjects"] + other["subjects"]))[:25]
            keep["description"] = keep["description"] or other["description"]
            merged[nk] = keep
        else:
            merged[nk] = rec

    best = heapq.nlargest(size, merged.values(), key=lambda r: r["popularity"])
    inserted = 0
    with conn:
        for r in best:
            if conn.execute("SELECT 1 FROM books WHERE work_key=?", (r["work_key"],)).fetchone():
                continue
            db.insert_book(
                conn, work_key=r["work_key"], title=r["title"], author=r["author"],
                subjects=r["subjects"], description=r["description"], first_year=r["first_year"],
                popularity=r["popularity"],
                ext_rating_avg=(r["rsum"] / r["rn"]) if r["rn"] else None,
                ext_rating_count=r["rn"],
            )
            inserted += 1
    log.info("Inserted %d books", inserted)
    return inserted


def import_external_ratings(conn, csv_path: str) -> int:
    """Optional: blend in another ratings source (e.g. Hardcover export).

    CSV columns: work_key or isbn or (title, author), avg_rating, rating_count.
    Combined as a count-weighted average with the Open Library ratings.
    """
    import csv

    updated = 0
    with open(csv_path, newline="", encoding="utf-8") as fh, conn:
        for row in csv.DictReader(fh):
            book = None
            if row.get("work_key"):
                book = conn.execute("SELECT * FROM books WHERE work_key=?", (row["work_key"],)).fetchone()
            if not book:
                book = db.find_duplicate(conn, row.get("title", ""), row.get("author", ""), row.get("isbn") or None)
            if not book:
                continue
            n_new, avg_new = int(row["rating_count"]), float(row["avg_rating"])
            n_old, avg_old = book["ext_rating_count"], book["ext_rating_avg"] or 0
            n = n_old + n_new
            if n == 0:
                continue
            conn.execute(
                "UPDATE books SET ext_rating_avg=?, ext_rating_count=? WHERE id=?",
                ((avg_old * n_old + avg_new * n_new) / n, n, book["id"]),
            )
            updated += 1
    return updated
