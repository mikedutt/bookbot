"""Step 3: map messy Open Library subjects onto our fixed genre list.

Bulk: Claude Haiku 5.5 through the Message Batches API (50% cheaper, async), 25 books per request.
Second pass: books Haiku was unsure about go to Claude Sonnet 5.5.
Real time: `classify_now` for a handful of books (small catalogs, tests, new submissions).
"""
import json
import logging
import time

from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request

from . import config, db, llm

log = logging.getLogger(__name__)

SYSTEM = (
    "You sort books into genres for a reading-recommendation app.\n"
    "Allowed genres (use these exact strings, nothing else):\n"
    + "\n".join(f"- {g}" for g in config.GENRES)
    + "\n\nFor each book choose the one primary genre a bookstore would shelve it under, and up to two "
    "secondary genres only if they clearly apply. Use the title, author, year, subjects and description; "
    "subjects from library catalogs are noisy, so weigh them against what you know of the book. "
    "Novels for teenagers go under Young Adult; picture books and middle-grade go under Children's; "
    "pre-1920 fiction that is widely studied goes under Classics. "
    "confidence is your probability (0 to 1) that the primary genre is right. "
    "Return every book id you were given exactly once."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "books": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "primary": {"type": "string", "enum": config.GENRES},
                    "secondary": {"type": "array", "items": {"type": "string", "enum": config.GENRES}},
                    "confidence": {"type": "number"},
                },
                "required": ["id", "primary", "secondary", "confidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["books"],
    "additionalProperties": False,
}


def book_payload(row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "author": row["author"],
        "year": row["first_year"],
        "subjects": json.loads(row["subjects"])[:12],
        "description": (row["description"] or "")[:400],
    }


def _params(model: str, rows) -> dict:
    return dict(
        model=model,
        max_tokens=8000,  # Haiku 5.5 thinks by default; thinking counts toward max_tokens
        system=SYSTEM,
        messages=[{"role": "user", "content": json.dumps([book_payload(r) for r in rows], ensure_ascii=False)}],
        output_config={"effort": "low", **llm.json_format(SCHEMA)},
    )


def apply_results(conn, results: list[dict], allowed_ids: set[int] | None = None) -> int:
    applied = 0
    for item in results:
        book_id = item["id"]
        if allowed_ids is not None and book_id not in allowed_ids:
            continue  # ignore ids the model invented
        if item["primary"] not in config.GENRES:
            continue
        secondary = [g for g in item["secondary"] if g in config.GENRES][:2]
        conf = max(0.0, min(1.0, float(item["confidence"])))
        db.set_genres(conn, book_id, item["primary"], secondary, conf)
        applied += 1
    return applied


def _select(conn, recheck: bool, limit: int | None):
    if recheck:
        sql = ("SELECT * FROM books WHERE status='approved' AND genre_confidence < ? ORDER BY popularity DESC")
        args = [config.GENRE_RECHECK_BELOW]
    else:
        sql = "SELECT * FROM books WHERE status='approved' AND primary_genre IS NULL ORDER BY popularity DESC"
        args = []
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    return conn.execute(sql, args).fetchall()


def classify_now(conn, limit: int | None = None, recheck: bool = False) -> int:
    """Synchronous classification; fine for up to a few thousand books."""
    model = config.RECHECK_MODEL if recheck else config.CLASSIFIER_MODEL
    rows = _select(conn, recheck, limit)
    n = config.CLASSIFY_BOOKS_PER_REQUEST
    done = 0
    for i in range(0, len(rows), n):
        chunk = rows[i:i + n]
        try:
            # Sonnet 5.5 (recheck) gets the refusal fallback; Haiku has none.
            resp = llm.create(**_params(model, chunk))
            llm.check_stop(resp)
            out = json.loads(llm.first_text(resp))
        except (llm.LLMError, json.JSONDecodeError) as e:
            log.warning("chunk starting at book %s failed: %s", chunk[0]["id"], e)
            continue
        with conn:
            done += apply_results(conn, out["books"], {r["id"] for r in chunk})
    return done


def submit_batches(conn, limit: int | None = None, recheck: bool = False) -> list[str]:
    """Send every unclassified book to the Batches API. Returns batch ids (also stored in the DB)."""
    client = llm.get_client()
    model = config.RECHECK_MODEL if recheck else config.CLASSIFIER_MODEL
    rows = _select(conn, recheck, limit)
    n = config.CLASSIFY_BOOKS_PER_REQUEST
    chunks = [rows[i:i + n] for i in range(0, len(rows), n)]
    batch_ids = []
    for j in range(0, len(chunks), config.BATCH_MAX_REQUESTS):
        part = chunks[j:j + config.BATCH_MAX_REQUESTS]
        requests = [
            Request(custom_id=f"cls-{c[0]['id']}", params=MessageCreateParamsNonStreaming(**_params(model, c)))
            for c in part
        ]
        batch = client.messages.batches.create(requests=requests)
        with conn:
            conn.execute("INSERT INTO classify_batches (batch_id, created_at) VALUES (?,?)", (batch.id, db.now()))
            conn.executemany(
                "INSERT INTO classify_requests (batch_id, custom_id, book_ids) VALUES (?,?,?)",
                [(batch.id, f"cls-{c[0]['id']}", json.dumps([r["id"] for r in c])) for c in part],
            )
        batch_ids.append(batch.id)
        log.info("submitted batch %s (%d requests)", batch.id, len(requests))
    return batch_ids


def collect_batches(conn, wait: bool = True, poll_seconds: int = 60) -> int:
    """Apply results of every submitted batch that has ended. Re-runnable; failed books stay unclassified
    and are picked up by the next submit_batches."""
    client = llm.get_client()
    applied = 0
    pending = [r["batch_id"] for r in conn.execute("SELECT batch_id FROM classify_batches WHERE status='submitted'")]
    for batch_id in pending:
        batch = client.messages.batches.retrieve(batch_id)
        while wait and batch.processing_status != "ended":
            log.info("batch %s: %s", batch_id, batch.processing_status)
            time.sleep(poll_seconds)
            batch = client.messages.batches.retrieve(batch_id)
        if batch.processing_status != "ended":
            continue
        sent = {
            r["custom_id"]: set(json.loads(r["book_ids"]))
            for r in conn.execute("SELECT custom_id, book_ids FROM classify_requests WHERE batch_id=?", (batch_id,))
        }
        for result in client.messages.batches.results(batch_id):  # any order: key by custom_id
            if result.result.type != "succeeded":
                log.warning("%s: %s", result.custom_id, result.result.type)
                continue
            msg = result.result.message
            if msg.stop_reason in ("refusal", "max_tokens"):
                continue
            try:
                out = json.loads(llm.first_text(msg))
            except json.JSONDecodeError:
                continue
            with conn:
                applied += apply_results(conn, out["books"], sent.get(result.custom_id, set()))
        with conn:
            conn.execute("UPDATE classify_batches SET status='applied' WHERE batch_id=?", (batch_id,))
    return applied
