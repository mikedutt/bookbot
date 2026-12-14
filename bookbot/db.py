"""SQLite storage. Swap for Postgres when you outgrow one machine; the SQL is plain."""
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    flagged INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY,
    work_key TEXT UNIQUE,                -- Open Library work id, NULL for user books not on OL
    isbn TEXT,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    norm_key TEXT NOT NULL,              -- normalized title|author, for duplicate detection
    description TEXT NOT NULL DEFAULT '',
    subjects TEXT NOT NULL DEFAULT '[]', -- JSON list
    first_year INTEGER,
    popularity INTEGER NOT NULL DEFAULT 0,
    ext_rating_avg REAL,
    ext_rating_count INTEGER NOT NULL DEFAULT 0,
    primary_genre TEXT,
    genre_confidence REAL,
    source TEXT NOT NULL DEFAULT 'catalog',   -- catalog | user
    status TEXT NOT NULL DEFAULT 'approved',  -- approved | pending | rejected
    excluded_from_top INTEGER NOT NULL DEFAULT 0,
    exclusion_reason TEXT,
    submitted_by TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS books_norm ON books(norm_key);
CREATE INDEX IF NOT EXISTS books_isbn ON books(isbn);
CREATE INDEX IF NOT EXISTS books_unclassified ON books(primary_genre) WHERE primary_genre IS NULL;

CREATE TABLE IF NOT EXISTS book_genres (
    book_id INTEGER NOT NULL REFERENCES books(id),
    genre TEXT NOT NULL,
    kind TEXT NOT NULL,                  -- primary | secondary | nominated
    PRIMARY KEY (book_id, genre)
);
CREATE INDEX IF NOT EXISTS book_genres_genre ON book_genres(genre);

CREATE TABLE IF NOT EXISTS user_books (
    user_id TEXT NOT NULL REFERENCES users(id),
    book_id INTEGER NOT NULL REFERENCES books(id),
    status TEXT NOT NULL DEFAULT 'read', -- read | abandoned | want
    rating INTEGER,                      -- 1..5, NULL if unrated
    rated_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, book_id)
);
CREATE INDEX IF NOT EXISTS user_books_book ON user_books(book_id);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL,
    book_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL,                -- approved | spoiler | rejected | pending
    moderation TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_book ON reviews(book_id, status);

CREATE TABLE IF NOT EXISTS nominations (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL,
    book_id INTEGER NOT NULL,
    genre TEXT NOT NULL,
    status TEXT NOT NULL,                -- approved | rejected | pending
    created_at TEXT NOT NULL,
    UNIQUE (user_id, book_id, genre)
);

CREATE TABLE IF NOT EXISTS submissions (   -- audit log + rate limiting
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,                  -- book | review | rating | nomination
    payload TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS submissions_rate ON submissions(user_id, kind, created_at);

CREATE TABLE IF NOT EXISTS moderation_queue (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                  -- book | review | nomination | rating_burst
    ref_id INTEGER,
    reason TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open', -- open | resolved
    resolution TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS top_books (
    genre TEXT NOT NULL,
    rank INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    score REAL NOT NULL,
    votes REAL NOT NULL,
    PRIMARY KEY (genre, rank)
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    messages TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS classify_batches (
    batch_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'submitted' -- submitted | applied
);

CREATE TABLE IF NOT EXISTS classify_requests (  -- which book ids went into which batch request
    batch_id TEXT NOT NULL,
    custom_id TEXT NOT NULL,
    book_ids TEXT NOT NULL,
    PRIMARY KEY (batch_id, custom_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(title, author, subjects, description);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ago(**delta) -> str:
    """Timestamp in the same format as now(), shifted back, e.g. ago(hours=24)."""
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat(timespec="seconds")


def connect(path: str | None = None, init: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    if init:
        conn.executescript(SCHEMA)
    return conn


_ARTICLES = re.compile(r"^(the|a|an)\s+")
_SUBTITLE = re.compile(r"\s*[:(\[].*$")
_NONWORD = re.compile(r"[^a-z0-9 ]+")


def normalize_title(title: str) -> str:
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    t = _SUBTITLE.sub("", t)          # "Dune: Deluxe Edition" -> "dune"
    t = _NONWORD.sub(" ", t)
    t = _ARTICLES.sub("", " ".join(t.split()))
    return t


def normalize_author(author: str) -> str:
    a = unicodedata.normalize("NFKD", author).encode("ascii", "ignore").decode().lower()
    parts = _NONWORD.sub(" ", a).split()
    return parts[-1] if parts else ""  # surname is the stable part ("J.R.R. Tolkien" vs "J. R. R. Tolkien")


def norm_key(title: str, author: str) -> str:
    return f"{normalize_title(title)}|{normalize_author(author)}"


def ensure_user(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute("INSERT OR IGNORE INTO users (id, created_at) VALUES (?, ?)", (user_id, now()))


def insert_book(conn: sqlite3.Connection, **f) -> int:
    subjects = f.get("subjects") or []
    cur = conn.execute(
        """INSERT INTO books (work_key, isbn, title, author, norm_key, description, subjects,
               first_year, popularity, ext_rating_avg, ext_rating_count, source, status,
               submitted_by, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            f.get("work_key"), f.get("isbn"), f["title"], f.get("author", ""),
            norm_key(f["title"], f.get("author", "")), f.get("description", ""),
            json.dumps(subjects), f.get("first_year"), f.get("popularity", 0),
            f.get("ext_rating_avg"), f.get("ext_rating_count", 0),
            f.get("source", "catalog"), f.get("status", "approved"),
            f.get("submitted_by"), now(),
        ),
    )
    book_id = cur.lastrowid
    index_book(conn, book_id)
    return book_id


def index_book(conn: sqlite3.Connection, book_id: int) -> None:
    row = conn.execute(
        "SELECT title, author, subjects, description FROM books WHERE id=?", (book_id,)
    ).fetchone()
    conn.execute("DELETE FROM books_fts WHERE rowid=?", (book_id,))
    conn.execute(
        "INSERT INTO books_fts (rowid, title, author, subjects, description) VALUES (?,?,?,?,?)",
        (book_id, row["title"], row["author"], " ".join(json.loads(row["subjects"])), row["description"][:2000]),
    )


def set_genres(conn: sqlite3.Connection, book_id: int, primary: str, secondary: list[str],
               confidence: float | None = None) -> None:
    conn.execute("DELETE FROM book_genres WHERE book_id=? AND kind IN ('primary','secondary')", (book_id,))
    conn.execute("UPDATE books SET primary_genre=?, genre_confidence=? WHERE id=?", (primary, confidence, book_id))
    conn.execute(
        "INSERT OR REPLACE INTO book_genres (book_id, genre, kind) VALUES (?,?, 'primary')", (book_id, primary)
    )
    for g in secondary:
        if g != primary:
            conn.execute(
                "INSERT OR IGNORE INTO book_genres (book_id, genre, kind) VALUES (?,?, 'secondary')", (book_id, g)
            )


def find_duplicate(conn: sqlite3.Connection, title: str, author: str, isbn: str | None = None):
    if isbn:
        row = conn.execute("SELECT * FROM books WHERE isbn=? AND status!='rejected'", (isbn,)).fetchone()
        if row:
            return row
    return conn.execute(
        "SELECT * FROM books WHERE norm_key=? AND status!='rejected' ORDER BY popularity DESC LIMIT 1",
        (norm_key(title, author),),
    ).fetchone()


def queue_for_review(conn, kind: str, ref_id: int | None, reason: str, details: dict | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO moderation_queue (kind, ref_id, reason, details, created_at) VALUES (?,?,?,?,?)",
        (kind, ref_id, reason, json.dumps(details or {}), now()),
    )
    return cur.lastrowid
