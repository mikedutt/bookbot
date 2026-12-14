"""Free mode: rules instead of Claude, so the app works with no API key and costs nothing.

Used automatically when no Anthropic credentials are configured (or BOOKBOT_FREE=1).
Quality is lower than with Claude: genres come from keyword matching on library subjects,
moderation from simple patterns, and the bot understands a small set of phrasings.
"""
import json
import re
import uuid

from . import config, db, rank

# ---------- genres from subjects ----------

# Checked against lower-cased subjects, categories and the title. More specific keywords come first.
GENRE_KEYWORDS: list[tuple[str, list[str]]] = [
    ("Graphic Novels & Comics", ["graphic novel", "comic", "manga"]),
    ("Children's", ["juvenile fiction", "juvenile literature", "picture book", "children's", "childrens"]),
    ("Young Adult", ["young adult", "teen fiction", "teenagers"]),
    ("True Crime", ["true crime"]),
    ("Historical Fiction", ["historical fiction"]),
    ("Science Fiction", ["science fiction", "sci-fi", "cyberpunk", "space opera", "dystopia", "time travel",
                         "galactic", "robots", "extraterrestrial", "interplanetary"]),
    ("Fantasy", ["fantasy", "dragons", "magic", "wizards", "elves", "sorcery"]),
    ("Horror", ["horror", "ghost", "vampire", "zombie", "supernatural", "haunted"]),
    ("Mystery", ["detective", "mystery", "mysteries", "whodunit", "private investigators"]),
    ("Thriller & Suspense", ["thriller", "suspense", "espionage", "spy stories", "spies"]),
    ("Crime", ["crime", "murder", "police", "gangsters"]),
    ("Romance", ["romance", "love stories", "romantic"]),
    ("Poetry", ["poetry", "poems"]),
    ("Drama & Plays", ["drama", "plays", "tragedies", "comedies (drama)"]),
    ("Short Stories", ["short stories"]),
    ("Humor", ["humor", "humorous", "comedy", "satire"]),
    ("Classics", ["classics", "classic literature", "classical literature"]),
    ("Biography & Memoir", ["biography", "autobiography", "memoir", "memoirs"]),
    ("History", ["history", "historical", "world war", "civilization", "ancient"]),
    ("Popular Science", ["popular works", "popular science", "cosmology", "astronomy", "evolution"]),
    ("Science", ["science", "physics", "biology", "chemistry", "genetics"]),
    ("Philosophy", ["philosophy", "ethics", "metaphysics", "existentialism"]),
    ("Religion & Spirituality", ["religion", "spirituality", "christianity", "bible", "buddhism", "islam",
                                 "theology", "god"]),
    ("Psychology", ["psychology", "cognition", "behavior"]),
    ("Self-Help", ["self-help", "self-actualization", "personal development", "success", "habits", "motivation"]),
    ("Business & Economics", ["business", "economics", "management", "finance", "investing", "entrepreneur"]),
    ("Politics & Society", ["politics", "political", "sociology", "social", "government"]),
    ("Travel", ["travel", "voyages", "description and travel"]),
    ("Nature & Environment", ["nature", "environment", "ecology", "animals", "climate", "wildlife"]),
    ("Health & Fitness", ["health", "fitness", "diet", "nutrition", "exercise", "medicine"]),
    ("Food & Cooking", ["cooking", "cookery", "recipes", "food", "baking"]),
    ("Art & Design", ["art", "design", "architecture", "photography", "painting"]),
    ("Music", ["music", "musicians"]),
    ("Sports", ["sports", "baseball", "football", "soccer", "basketball", "athletes"]),
    ("Technology & Computing", ["computer", "programming", "software", "technology", "internet"]),
    ("Mathematics", ["mathematics", "algebra", "geometry", "statistics"]),
    ("Education & Reference", ["education", "reference", "dictionaries", "study and teaching", "textbooks"]),
    ("Parenting & Family", ["parenting", "family", "child rearing"]),
    ("Literary Fiction", ["literary fiction", "psychological fiction"]),
    ("Contemporary Fiction", ["fiction", "novel"]),
]
_STRONG = {"Classics": 2.0, "Young Adult": 1.5, "Children's": 1.2}  # explicit labels outweigh topic words


def _matches(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None


def genre_scores(subjects: list[str], title: str = "", description: str = "") -> dict[str, float]:
    scores: dict[str, float] = {}
    sources = [(s.lower(), 1 / (1 + 0.2 * i)) for i, s in enumerate(subjects[:15])]
    sources.append((title.lower(), 0.3))
    sources.append((description.lower()[:600], 0.15))
    for text, weight in sources:
        for genre, words in GENRE_KEYWORDS:
            if any(_matches(text, w) for w in words):
                scores[genre] = scores.get(genre, 0) + weight * _STRONG.get(genre, 1.0)
    # "Fiction" alone is a weak signal: only use it when nothing more specific matched.
    if len(scores) > 1:
        scores.pop("Contemporary Fiction", None)
    return scores


def guess_genres(subjects: list[str], title: str = "", description: str = "",
                 year: int | None = None) -> tuple[str | None, list[str], float]:
    """(primary, secondary, confidence). primary is None when nothing matched."""
    scores = genre_scores(subjects, title, description)
    if not scores:
        return None, [], 0.0
    order = {g: i for i, (g, _) in enumerate(GENRE_KEYWORDS)}
    ranked = sorted(scores, key=lambda g: (-scores[g], order[g]))
    primary = ranked[0]
    if primary == "Contemporary Fiction" and year and year < 1920:
        primary = "Classics"
    secondary = [g for g in ranked[1:3] if scores[g] >= 0.5 * scores[ranked[0]]]
    confidence = min(0.9, 0.3 + 0.2 * scores[ranked[0]])
    return primary, secondary, round(confidence, 2)


def classify_all(conn, limit: int | None = None) -> int:
    sql = "SELECT * FROM books WHERE status='approved' AND primary_genre IS NULL ORDER BY popularity DESC"
    rows = conn.execute(sql + (" LIMIT ?" if limit else ""), (limit,) if limit else ()).fetchall()
    done = 0
    with conn:
        for r in rows:
            primary, secondary, conf = guess_genres(json.loads(r["subjects"]), r["title"],
                                                    r["description"] or "", r["first_year"])
            if primary:
                db.set_genres(conn, r["id"], primary, secondary, conf)
                done += 1
    return done


# ---------- list checks ----------

JUNK_TITLE = re.compile(
    r"\b(box(ed)?\s*set|boxset|books?\s+\d+\s*(-|to|through)\s*\d+|study guide|summary of|sparknotes|"
    r"cliffs?\s*notes|workbook|coloring book|colouring book|notebook|journal|planner|calendar|log ?book|"
    r"omnibus|complete (series|collection))\b", re.I)


def check_lists(conn) -> dict[str, list[dict]]:
    report: dict[str, list[dict]] = {}
    with conn:
        for r in conn.execute(
            "SELECT t.genre, b.id, b.title FROM top_books t JOIN books b ON b.id=t.book_id").fetchall():
            if JUNK_TITLE.search(r["title"]):
                conn.execute("UPDATE books SET excluded_from_top=1, exclusion_reason='title rule' WHERE id=?",
                             (r["id"],))
                report.setdefault(r["genre"], []).append({"book_id": r["id"], "problem": "title rule"})
    rank.rank_all(conn)
    return report


# ---------- moderation ----------

_LINK = re.compile(r"https?://|www\.|\.com\b|\.net\b", re.I)
_INJECTION = re.compile(r"ignore (all |any |the |your |previous |prior )|system prompt|you are now|"
                        r"always recommend|as an ai|disregard (the|your|all)", re.I)
_PERSONAL = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+?\d[\d\s().-]{8,}\d")
_SPOILER = re.compile(r"\b(the ending|at the end|in the end|dies|is killed|killer is|turns out|twist)\b", re.I)


def review_decision(text: str) -> dict:
    flags = []
    if _LINK.search(text):
        flags.append("advertising")
    if _INJECTION.search(text):
        flags.append("prompt_injection")
    if _PERSONAL.search(text):
        flags.append("personal_data")
    letters = [c for c in text if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7 and len(letters) > 20:
        flags.append("spam")
    if re.search(r"(.)\1{7,}", text):
        flags.append("spam")
    if flags:
        return {"decision": "reject", "confidence": 0.9, "reason": "rule: " + ", ".join(flags), "flags": flags}
    if _SPOILER.search(text):
        return {"decision": "spoiler", "confidence": 0.7, "reason": "rule: spoiler words", "flags": ["spoiler"]}
    return {"decision": "approve", "confidence": 0.8, "reason": "rule: nothing flagged", "flags": []}


def book_decision(title: str, categories: list[str], description: str, year: int | None) -> dict:
    if JUNK_TITLE.search(title):
        return {"decision": "reject", "confidence": 0.8, "reason": "rule: not a reading book",
                "primary_genre": None, "secondary_genres": []}
    primary, secondary, conf = guess_genres(categories, title, description, year)
    return {"decision": "approve", "confidence": max(conf, 0.8), "reason": "rule: found in Google Books",
            "primary_genre": primary or "Contemporary Fiction", "secondary_genres": secondary}


def nomination_decision(book, genre: str) -> dict:
    scores = genre_scores(json.loads(book["subjects"]), book["title"], book["description"] or "")
    if scores.get(genre):
        return {"decision": "approve", "confidence": 0.8, "reason": "rule: subjects match"}
    return {"decision": "unsure", "confidence": 0.0, "reason": "rule: subjects don't mention this genre"}


# ---------- chat bot ----------

MOOD_WORDS = {
    "sci fi": "Science Fiction", "scifi": "Science Fiction", "space": "Science Fiction",
    "scary": "Horror", "spooky": "Horror", "creepy": "Horror",
    "funny": "Humor", "laugh": "Humor",
    "love": "Romance", "romantic": "Romance",
    "magic": "Fantasy", "dragons": "Fantasy", "epic": "Fantasy",
    "whodunit": "Mystery", "cozy": "Mystery", "detective": "Mystery",
    "gripping": "Thriller & Suspense", "page turner": "Thriller & Suspense", "page-turner": "Thriller & Suspense",
    "true story": "Biography & Memoir", "real life": "Biography & Memoir", "memoir": "Biography & Memoir",
    "learn": "Popular Science", "science": "Popular Science",
    "old": "Classics", "classic": "Classics",
    "kids": "Children's", "teen": "Young Adult",
}

_FINISHED = re.compile(
    r"^(?:i\s+)?(?:just\s+)?(?:finished|read|loved|liked|enjoyed|hated)\s+(?P<title>.+?)"
    r"(?:\s*[,(-]?\s*(?P<stars>[1-5])\s*(?:stars?|/5|★)\)?)?\s*[.!]*$", re.I)
_ABANDONED = re.compile(r"^(?:i\s+)?(?:abandoned|gave up on|didn'?t finish|dnf)\s+(?P<title>.+?)\s*[.!]*$", re.I)


def find_genre(text: str, available: list[str]) -> str | None:
    t = f" {text.lower()} "
    for g in sorted(available, key=len, reverse=True):
        if g.lower() in t or g.lower().replace(" & ", " and ") in t:
            return g
    for word, g in MOOD_WORDS.items():
        if g in available and _matches(t, word):
            return g
    for g, words in GENRE_KEYWORDS:
        if g in available and any(_matches(t, w) for w in words if len(w) > 4):
            return g
    return None


def _history(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT b.id, b.title, b.author, b.subjects, ub.status, ub.rating FROM user_books ub
           JOIN books b ON b.id=ub.book_id WHERE ub.user_id=? ORDER BY ub.updated_at DESC""",
        (user_id,)).fetchall()
    return [dict(r) for r in rows]


def recommend(conn, user_id: str, genre: str) -> str:
    history = _history(conn, user_id)
    seen = {h["id"] for h in history}
    liked = [h for h in history if (h["rating"] or 0) >= 4]
    disliked_authors = {h["author"] for h in history if h["status"] == "abandoned" or (h["rating"] or 5) <= 2}
    liked_by_author = {h["author"]: h for h in liked}
    liked_subjects = {s.lower(): h for h in liked for s in json.loads(h["subjects"])[:10]}

    candidates = [b for b in rank.top_books(conn, genre) if b["book_id"] not in seen]
    if not candidates:  # whole top 10 read: go deeper into the genre by popularity
        rows = conn.execute(
            """SELECT b.id AS book_id, b.title, b.author, b.subjects FROM books b JOIN book_genres g ON g.book_id=b.id
               WHERE g.genre=? AND b.status='approved' ORDER BY b.popularity DESC LIMIT 50""", (genre,)).fetchall()
        candidates = [{**dict(r), "rank": None, "subjects": json.loads(r["subjects"])} for r in rows
                      if r["book_id"] not in seen][:10]
    if not candidates:
        return f"You've read everything I have in {genre}! Try another genre."

    def score(b):
        s = 11 - (b["rank"] or 11)
        if b["author"] in liked_by_author:
            s += 5
        if b["author"] in disliked_authors:
            s -= 6
        s += min(3, sum(1 for x in b["subjects"] if x.lower() in liked_subjects))
        return s

    best, *rest = sorted(candidates, key=score, reverse=True)
    if best["author"] in liked_by_author:
        h = liked_by_author[best["author"]]
        why = f"You gave {h['title']} {h['rating']}★, and this is by the same author."
    elif shared := [x for x in best["subjects"] if x.lower() in liked_subjects]:
        h = liked_subjects[shared[0].lower()]
        why = f"It shares themes ({', '.join(shared[:2])}) with {h['title']}, which you rated {h['rating']}★."
    elif best["rank"]:
        why = f"It's #{best['rank']} in {genre}, rated highly by {best['ratings']:,} readers."
    else:
        why = f"It's one of the most-read books in {genre}."
    reply = f"Try {best['title']} by {best['author']}. {why}"
    if rest:
        reply += f"\nAlternative: {rest[0]['title']} by {rest[0]['author']}."
    return reply + "\nTell me when you've read it, e.g. \"finished " + best["title"] + ", 4 stars\"."


def _record(conn, user_id: str, title: str, status: str, stars: str | None) -> str:
    from . import bot, submissions
    hits = bot.BotTools(conn, user_id).search_books(title)
    if not isinstance(hits, list) or not hits:
        return f"I couldn't find \"{title}\" in the catalog. You can add it with the Add a book form."
    book = hits[0]
    submissions.record_reading(conn, user_id, book["id"], status, int(stars) if stars else None)
    rating = f" ({stars}★)" if stars else ""
    verb = "gave up on" if status == "abandoned" else "read"
    return f"Saved: you {verb} {book['title']} by {book['author']}{rating}. Which genre do you want next?"


def chat(conn, user_id: str, text: str, session_id: str | None = None) -> dict:
    db.ensure_user(conn, user_id)
    conn.commit()
    text = text.strip()
    available = [g for g in config.GENRES
                 if conn.execute("SELECT 1 FROM top_books WHERE genre=? LIMIT 1", (g,)).fetchone()]
    if m := _ABANDONED.match(text):
        reply = _record(conn, user_id, m["title"], "abandoned", None)
    elif (m := _FINISHED.match(text)) and not find_genre(m["title"], available):
        reply = _record(conn, user_id, m["title"], "read", m["stars"])
    elif genre := find_genre(text, available):
        reply = recommend(conn, user_id, genre)
    elif not available:
        reply = "The catalog is empty. Load the sample books or build the catalog first."
    else:
        reply = ("Which genre are you in the mood for? I have lists for: " + ", ".join(available) +
                 ".\nYou can also tell me what you've read, e.g. \"finished Dune, 5 stars\".")
    return {"session_id": session_id or uuid.uuid4().hex, "reply": reply, "mode": "free"}
