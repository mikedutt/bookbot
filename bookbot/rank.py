"""Steps 4 and 9: score every book and pick each genre's top 10. Plain math, no LLM.

score = v/(v+m) * R + m/(v+m) * C        (Bayesian weighted rating)
  R = the book's average rating        v = its number of ratings
  C = average rating in the genre      m = VOTE_PERCENTILE of rating counts in the genre (>= MIN_M)

User ratings are mixed in with weight USER_RATING_WEIGHT, but only from trusted accounts, with
flat raters down-weighted and sudden bursts of ratings held back for an admin to look at.
"""
import json
import logging
import statistics
from collections import defaultdict

from . import config, db

log = logging.getLogger(__name__)


def user_weights(conn) -> dict[str, float]:
    """0 for untrusted accounts, FLAT_RATER_WEIGHT for people who rate everything the same, else 1."""
    cutoff = db.ago(days=config.TRUSTED_ACCOUNT_AGE_DAYS)
    ratings = defaultdict(list)
    for r in conn.execute("SELECT user_id, rating FROM user_books WHERE rating IS NOT NULL"):
        ratings[r["user_id"]].append(r["rating"])
    weights = {}
    for u in conn.execute("SELECT id, created_at, flagged FROM users"):
        rs = ratings.get(u["id"], [])
        if u["flagged"] or u["created_at"] > cutoff or len(rs) < config.TRUSTED_MIN_RATINGS:
            weights[u["id"]] = 0.0
        elif statistics.pstdev(rs) < 0.3:
            weights[u["id"]] = config.FLAT_RATER_WEIGHT
        else:
            weights[u["id"]] = 1.0
    return weights


def detect_bursts(conn) -> set[int]:
    """Books whose recent ratings look like a coordinated push. Their recent ratings are held back."""
    since = db.ago(hours=config.BURST_WINDOW_HOURS)
    rows = conn.execute(
        """SELECT book_id, COUNT(*) AS total, SUM(rated_at >= ?) AS recent
           FROM user_books WHERE rating IS NOT NULL GROUP BY book_id""",
        (since,),
    ).fetchall()
    burst = set()
    for r in rows:
        if r["recent"] >= config.BURST_MIN_RATINGS and r["recent"] / r["total"] >= config.BURST_SHARE:
            burst.add(r["book_id"])
            already = conn.execute(
                "SELECT 1 FROM moderation_queue WHERE kind='rating_burst' AND ref_id=? AND status='open'",
                (r["book_id"],),
            ).fetchone()
            if not already:
                db.queue_for_review(conn, "rating_burst", r["book_id"], "sudden burst of ratings",
                                    {"recent": r["recent"], "total": r["total"]})
    return burst


def book_stats(conn, weight: float | None = None) -> dict[int, tuple[float, float]]:
    """book_id -> (R, v) combining outside ratings with weighted user ratings."""
    weight = config.USER_RATING_WEIGHT if weight is None else weight
    stats = {}
    for b in conn.execute("SELECT id, ext_rating_avg, ext_rating_count FROM books WHERE status='approved'"):
        n = b["ext_rating_count"] or 0
        stats[b["id"]] = [(b["ext_rating_avg"] or 0) * n, float(n)]
    if weight > 0:
        uw = user_weights(conn)
        burst = detect_bursts(conn)
        since = db.ago(hours=config.BURST_WINDOW_HOURS)
        for r in conn.execute("SELECT user_id, book_id, rating, rated_at FROM user_books WHERE rating IS NOT NULL"):
            w = uw.get(r["user_id"], 0.0) * weight
            if w == 0 or r["book_id"] not in stats:
                continue
            if r["book_id"] in burst and (r["rated_at"] or "") >= since:
                continue
            stats[r["book_id"]][0] += w * r["rating"]
            stats[r["book_id"]][1] += w
    return {k: ((s / v) if v else 0.0, v) for k, (s, v) in stats.items()}


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def genre_pools(conn) -> dict[str, set[int]]:
    """Primary genre, plus genres the community nominated a book into."""
    pools = defaultdict(set)
    for r in conn.execute(
        """SELECT bg.genre, bg.book_id FROM book_genres bg JOIN books b ON b.id = bg.book_id
           WHERE b.status='approved' AND b.excluded_from_top=0 AND bg.kind IN ('primary','nominated')"""
    ):
        pools[r["genre"]].add(r["book_id"])
    return pools


def rank_all(conn) -> dict[str, list[dict]]:
    stats = book_stats(conn)
    tops = {}
    with conn:
        conn.execute("DELETE FROM top_books")
        for genre, ids in genre_pools(conn).items():
            rated = [(i, *stats[i]) for i in ids if i in stats and stats[i][1] > 0]
            if not rated:
                continue
            total_v = sum(v for _, _, v in rated)
            c = sum(r * v for _, r, v in rated) / total_v  # vote-weighted genre mean
            m = max(config.MIN_M, _percentile([v for _, _, v in rated], config.VOTE_PERCENTILE))
            scored = [
                {"book_id": i, "score": (v / (v + m)) * r + (m / (v + m)) * c, "votes": v}
                for i, r, v in rated if v >= config.MIN_VOTES_FOR_TOP
            ]
            scored.sort(key=lambda x: (-x["score"], -x["votes"]))
            tops[genre] = scored[: config.TOP_N]
            conn.executemany(
                "INSERT INTO top_books (genre, rank, book_id, score, votes) VALUES (?,?,?,?,?)",
                [(genre, k + 1, s["book_id"], s["score"], s["votes"]) for k, s in enumerate(tops[genre])],
            )
    log.info("ranked %d genres", len(tops))
    return tops


def top_books(conn, genre: str, limit: int = config.TOP_N) -> list[dict]:
    rows = conn.execute(
        """SELECT t.rank, t.score, t.votes, b.id, b.title, b.author, b.first_year, b.description, b.subjects
           FROM top_books t JOIN books b ON b.id = t.book_id WHERE t.genre=? ORDER BY t.rank LIMIT ?""",
        (genre, limit),
    ).fetchall()
    return [
        {
            "rank": r["rank"], "book_id": r["id"], "title": r["title"], "author": r["author"],
            "year": r["first_year"], "score": round(r["score"], 3), "ratings": round(r["votes"]),
            "about": (r["description"] or "")[:300], "subjects": json.loads(r["subjects"])[:6],
        }
        for r in rows
    ]
