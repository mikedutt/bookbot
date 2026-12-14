"""Step 4b: Claude Opus 5.5 reads each genre's top 10 and flags what the math can't catch.

Wrong genre -> the book moves to the suggested genre. Box sets, study guides, duplicate editions,
non-books -> excluded from top lists (still searchable). Then we re-rank, so the next book moves up.
About 40 small calls per run.
"""
import json
import logging

from . import config, db, llm, rank

log = logging.getLogger(__name__)

PROBLEMS = ["wrong_genre", "duplicate_edition", "box_set_or_omnibus", "study_guide_or_summary", "not_a_book"]

SYSTEM = (
    "You are the editor of a book-recommendation app. You get one genre's top-ranked list. "
    "Flag only clear problems:\n"
    "- wrong_genre: a bookstore would not shelve it in this genre (give suggested_genre from the allowed list)\n"
    "- duplicate_edition: the same work as another entry in the list (flag the lower-ranked one)\n"
    "- box_set_or_omnibus: a collection of several separately published books\n"
    "- study_guide_or_summary: SparkNotes-style guides, summaries, workbooks about another book\n"
    "- not_a_book: calendars, journals, catalog errors\n"
    "Leave good entries out of the reply. An empty list is a normal answer.\n"
    "Allowed genres: " + "; ".join(config.GENRES)
)

SCHEMA = {
    "type": "object",
    "properties": {
        "flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "book_id": {"type": "integer"},
                    "problem": {"type": "string", "enum": PROBLEMS},
                    "suggested_genre": {"type": "string", "enum": config.GENRES + [""]},
                    "note": {"type": "string"},
                },
                "required": ["book_id", "problem", "suggested_genre", "note"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["flags"],
    "additionalProperties": False,
}


def check_genre(conn, genre: str) -> list[dict]:
    books = rank.top_books(conn, genre)
    if not books:
        return []
    listing = [{k: b[k] for k in ("book_id", "rank", "title", "author", "year", "subjects", "about")} for b in books]
    out = llm.structured(
        config.REVIEWER_MODEL, SYSTEM,
        f"Genre: {genre}\nList:\n{json.dumps(listing, ensure_ascii=False)}",
        SCHEMA, effort="medium", max_tokens=16000,
    )
    ids = {b["book_id"] for b in books}
    flags = [f for f in out["flags"] if f["book_id"] in ids]
    with conn:
        for f in flags:
            if f["problem"] == "wrong_genre":
                if f["suggested_genre"] and f["suggested_genre"] != genre:
                    conn.execute(
                        "DELETE FROM book_genres WHERE book_id=? AND genre=? AND kind='nominated'",
                        (f["book_id"], genre),
                    )
                    row = conn.execute("SELECT primary_genre FROM books WHERE id=?", (f["book_id"],)).fetchone()
                    if row["primary_genre"] == genre:
                        db.set_genres(conn, f["book_id"], f["suggested_genre"], [], None)
            else:
                conn.execute(
                    "UPDATE books SET excluded_from_top=1, exclusion_reason=? WHERE id=?",
                    (f"{f['problem']}: {f['note']}"[:300], f["book_id"]),
                )
    return flags


def check_all(conn, rounds: int = 2) -> dict[str, list[dict]]:
    """Check every list, re-rank, and repeat (new entrants get checked too)."""
    if not llm.available():
        from . import free
        return free.check_lists(conn)
    report: dict[str, list[dict]] = {}
    for _ in range(rounds):
        changed = False
        genres = [r[0] for r in conn.execute("SELECT DISTINCT genre FROM top_books")]
        for genre in genres:
            try:
                flags = check_genre(conn, genre)
            except llm.LLMError as e:
                log.warning("list check for %s failed: %s", genre, e)
                continue
            if flags:
                report.setdefault(genre, []).extend(flags)
                changed = True
        rank.rank_all(conn)
        if not changed:
            break
    return report
