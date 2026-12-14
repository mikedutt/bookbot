"""Catalog building, genre classification and ranking."""
import json
from types import SimpleNamespace

from conftest import Block, book_id, json_response

from bookbot import classify, config, db, rank, review_lists
from bookbot.ingest import openlibrary


def test_ingest_keeps_most_popular_and_merges_duplicates(conn, sample_dumps):
    n = openlibrary.build_catalog(conn, sample_dumps["works"], sample_dumps["authors"], sample_dumps["ratings"],
                                  sample_dumps["reading-log"], size=13)
    titles = {r["title"] for r in conn.execute("SELECT title FROM books")}
    assert n == 13
    assert "Obscure Pamphlet" not in titles            # not popular enough
    assert "Dune: Deluxe Edition" not in titles        # merged into Dune
    dune = conn.execute("SELECT * FROM books WHERE title='Dune'").fetchone()
    assert dune["popularity"] == 440                   # 400 + 40 from the merged duplicate
    assert dune["author"] == "Frank Herbert"
    assert 3.5 < dune["ext_rating_avg"] < 5
    assert json.loads(dune["subjects"])[0] == "Science fiction"


def test_normalization():
    assert db.norm_key("The Hobbit: or There and Back Again", "J. R. R. Tolkien") == db.norm_key("Hobbit", "J.R.R. Tolkien")


def test_classify_now_ignores_invented_ids(conn, sample_dumps, fake):
    openlibrary.build_catalog(conn, sample_dumps["works"], sample_dumps["authors"], sample_dumps["ratings"],
                              sample_dumps["reading-log"], size=3)
    ids = [r[0] for r in conn.execute("SELECT id FROM books ORDER BY popularity DESC")]
    fake.then(json_response({"books": [
        {"id": ids[0], "primary": "Fantasy", "secondary": ["Children's", "Fantasy"], "confidence": 0.9},
        {"id": ids[1], "primary": "Classics", "secondary": [], "confidence": 0.95},
        {"id": ids[2], "primary": "Science Fiction", "secondary": [], "confidence": 0.4},
        {"id": 99999, "primary": "Horror", "secondary": [], "confidence": 1.0},
    ]}))
    assert classify.classify_now(conn) == 3
    call = fake.calls[0]
    assert call["model"] == config.CLASSIFIER_MODEL and not call["beta"]
    assert call["output_config"]["format"]["type"] == "json_schema"
    genres = {r["book_id"]: r["genre"] for r in conn.execute("SELECT * FROM book_genres WHERE kind='secondary'")}
    assert genres == {ids[0]: "Children's"}  # primary isn't repeated as secondary
    # Low-confidence book is picked up by the recheck pass, on Sonnet 5.5 with the refusal fallback.
    fake.then(json_response({"books": [{"id": ids[2], "primary": "Science Fiction", "secondary": [], "confidence": 0.9}]}))
    assert classify.classify_now(conn, recheck=True) == 1
    assert fake.calls[1]["model"] == config.RECHECK_MODEL and fake.calls[1]["fallbacks"] == "default"


def test_batch_submit_and_collect(conn, sample_dumps, fake, monkeypatch):
    monkeypatch.setattr(config, "CLASSIFY_BOOKS_PER_REQUEST", 5)
    openlibrary.build_catalog(conn, sample_dumps["works"], sample_dumps["authors"], sample_dumps["ratings"],
                              sample_dumps["reading-log"], size=13)
    sent = {}

    def create(requests):
        for r in requests:
            sent[r["custom_id"]] = json.loads(r["params"]["messages"][0]["content"])
        return SimpleNamespace(id="msgbatch_1")

    def results(batch_id):
        for cid, books in sent.items():
            payload = {"books": [{"id": b["id"], "primary": "Fantasy", "secondary": [], "confidence": 0.9} for b in books]}
            msg = SimpleNamespace(stop_reason="end_turn", content=[Block(type="text", text=json.dumps(payload))])
            yield SimpleNamespace(custom_id=cid, result=SimpleNamespace(type="succeeded", message=msg))

    fake.messages.batches = SimpleNamespace(
        create=create, retrieve=lambda bid: SimpleNamespace(processing_status="ended"), results=results)
    assert classify.submit_batches(conn) == ["msgbatch_1"]
    assert len(sent) == 3  # 13 books / 5 per request
    assert classify.collect_batches(conn) == 13
    assert conn.execute("SELECT COUNT(*) FROM books WHERE primary_genre IS NULL").fetchone()[0] == 0
    assert classify.collect_batches(conn) == 0  # already applied


def test_bayesian_rank(ranked_catalog):
    conn = ranked_catalog
    sf = rank.top_books(conn, "Science Fiction")
    assert [b["title"] for b in sf][0] == "Dune"
    assert all(sf[i]["score"] >= sf[i + 1]["score"] for i in range(len(sf) - 1))
    assert {r[0] for r in conn.execute("SELECT DISTINCT genre FROM top_books")} >= {"Fantasy", "Classics", "Mystery"}


def _make_users(conn, n, prefix, days_old=30, ratings_each=6, varied=True):
    with conn:
        for i in range(n):
            uid = f"{prefix}{i}"
            conn.execute("INSERT INTO users (id, created_at) VALUES (?,?)", (uid, db.ago(days=days_old)))
            ids = [r[0] for r in conn.execute("SELECT id FROM books LIMIT ?", (ratings_each,))]
            for j, b in enumerate(ids):
                rating = (j % 5) + 1 if varied else 5
                conn.execute("INSERT INTO user_books (user_id, book_id, status, rating, rated_at, updated_at) "
                             "VALUES (?,?,'read',?,?,?)", (uid, b, rating, db.ago(days=10), db.now()))


def test_user_weights(ranked_catalog):
    conn = ranked_catalog
    _make_users(conn, 1, "trusted")
    _make_users(conn, 1, "new", days_old=1)
    _make_users(conn, 1, "flat", varied=False)
    _make_users(conn, 1, "few", ratings_each=2)
    w = rank.user_weights(conn)
    assert w["trusted0"] == 1.0 and w["new0"] == 0.0 and w["few0"] == 0.0
    assert w["flat0"] == config.FLAT_RATER_WEIGHT


def test_rating_burst_is_held_back_and_queued(ranked_catalog, monkeypatch):
    conn = ranked_catalog
    monkeypatch.setattr(config, "BURST_MIN_RATINGS", 5)
    target = book_id(conn, "Neuromancer")
    before = rank.book_stats(conn)[target]
    _make_users(conn, 8, "bot")
    with conn:  # all 8 trusted accounts suddenly give Neuromancer 5 stars
        conn.execute("UPDATE user_books SET rating=5, rated_at=? WHERE book_id=?", (db.now(), target))
        conn.execute("INSERT OR IGNORE INTO user_books (user_id, book_id, status, rating, rated_at, updated_at) "
                     "SELECT id, ?, 'read', 5, ?, ? FROM users WHERE id LIKE 'bot%'", (target, db.now(), db.now()))
    after = rank.book_stats(conn)[target]
    assert after == before  # burst ignored
    q = conn.execute("SELECT * FROM moderation_queue WHERE kind='rating_burst'").fetchall()
    assert len(q) == 1 and q[0]["ref_id"] == target
    rank.book_stats(conn)
    assert conn.execute("SELECT COUNT(*) FROM moderation_queue").fetchone()[0] == 1  # not queued twice


def test_user_weight_zero_means_personal_only(ranked_catalog, monkeypatch):
    conn = ranked_catalog
    _make_users(conn, 3, "u")
    monkeypatch.setattr(config, "USER_RATING_WEIGHT", 0.0)
    plain = rank.book_stats(conn)
    monkeypatch.setattr(config, "USER_RATING_WEIGHT", 1.0)
    mixed = rank.book_stats(conn)
    assert plain != mixed


def test_list_check_moves_and_excludes(ranked_catalog, fake):
    conn = ranked_catalog
    hobbit, wind = book_id(conn, "The Hobbit"), book_id(conn, "The Name of the Wind")

    def respond(kw):
        genre = kw["messages"][0]["content"].split("\n")[0]
        if genre == "Genre: Fantasy":
            return json_response({"flags": [
                {"book_id": hobbit, "problem": "wrong_genre", "suggested_genre": "Children's", "note": "kids"},
                {"book_id": wind, "problem": "box_set_or_omnibus", "suggested_genre": "", "note": "set"},
            ]})
        return json_response({"flags": []})

    n_genres = conn.execute("SELECT COUNT(DISTINCT genre) FROM top_books").fetchone()[0]
    fake.then(*[respond] * (n_genres * 2 + 2))
    report = review_lists.check_all(conn)
    assert len(report["Fantasy"]) == 2
    assert fake.calls[0]["model"] == config.REVIEWER_MODEL and fake.calls[0]["fallbacks"] == "default"
    fantasy = [b["title"] for b in rank.top_books(conn, "Fantasy")]
    assert fantasy == ["A Wizard of Earthsea"]
    assert [b["title"] for b in rank.top_books(conn, "Children's")] == ["The Hobbit"]
