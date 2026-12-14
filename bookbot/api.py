"""HTTP API + a small web page. Run: uvicorn bookbot.api:app --reload

Auth here is a placeholder: the X-User-Id header names the user. Put real sign-in (OAuth, sessions)
in front of this before going public. Admin routes need `Authorization: Bearer $BOOKBOT_ADMIN_TOKEN`.
"""
import hmac
from contextlib import asynccontextmanager
import json
import re
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import bot, config, db, llm, rank, submissions



@asynccontextmanager
async def lifespan(_app):
    db.connect().close()  # create tables
    yield


app = FastAPI(title="Bookbot", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"
_USER_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
DESKTOP_PORT: int | None = None  # set by desktop.py when running as the local Windows app


@app.middleware("http")
async def local_only(request: Request, call_next):
    """In the desktop app, only this computer's browser on our own address may talk to the server:
    blocks other websites (cross-site requests) and DNS-rebinding tricks."""
    if DESKTOP_PORT is not None:
        allowed = {f"127.0.0.1:{DESKTOP_PORT}", f"localhost:{DESKTOP_PORT}"}
        origin = request.headers.get("origin")
        if request.headers.get("host") not in allowed or (
            origin is not None and origin.removeprefix("http://") not in allowed
        ):
            return JSONResponse({"detail": "forbidden"}, status_code=403)
    return await call_next(request)


def get_conn():
    conn = db.connect(init=False)
    try:
        yield conn
    finally:
        conn.close()


def current_user(x_user_id: str = Header(...)) -> str:
    if not _USER_ID.match(x_user_id):
        raise HTTPException(400, "bad user id")
    return x_user_id


def require_admin(authorization: str = Header("")) -> None:
    token = authorization.removeprefix("Bearer ").strip()
    if not config.ADMIN_TOKEN or not hmac.compare_digest(token, config.ADMIN_TOKEN):
        raise HTTPException(403, "admin only")


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except submissions.SubmissionError as e:
        raise HTTPException(400, str(e)) from e
    except (llm.LLMError, llm.CredentialsMissing) as e:
        raise HTTPException(503, f"AI service problem: {e}") from e


# ---------- browse ----------

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/genres")
def genres(conn=Depends(get_conn)):
    have = {r[0] for r in conn.execute("SELECT DISTINCT genre FROM top_books")}
    return [g for g in config.GENRES if g in have]


@app.get("/api/top/{genre}")
def top(genre: str, conn=Depends(get_conn)):
    if genre not in config.GENRES:
        raise HTTPException(404, "unknown genre")
    return rank.top_books(conn, genre)


@app.get("/api/search")
def search(q: str, genre: str | None = None, conn=Depends(get_conn)):
    return bot.BotTools(conn, "anonymous").search_books(q, genre)


@app.get("/api/books/{book_id}")
def book(book_id: int, conn=Depends(get_conn)):
    out = bot.BotTools(conn, "anonymous").get_book(book_id)
    if isinstance(out, str):
        raise HTTPException(404, out)
    return out


# ---------- chat ----------

class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None


@app.post("/api/chat")
def chat(body: ChatIn, user=Depends(current_user), conn=Depends(get_conn)):
    return _guard(bot.chat, conn, user, body.message, body.session_id)


# ---------- submissions ----------

class BookIn(BaseModel):
    title: str = ""
    author: str = ""
    isbn: str | None = None


class ReadingIn(BaseModel):
    status: str = "read"
    rating: int | None = None


class ReviewIn(BaseModel):
    text: str


class NominationIn(BaseModel):
    genre: str


@app.post("/api/books")
def add_book(body: BookIn, user=Depends(current_user), conn=Depends(get_conn)):
    return _guard(submissions.submit_book, conn, user, body.title, body.author, body.isbn)


@app.post("/api/books/{book_id}/reading")
def reading(book_id: int, body: ReadingIn, user=Depends(current_user), conn=Depends(get_conn)):
    return _guard(submissions.record_reading, conn, user, book_id, body.status, body.rating)


@app.post("/api/books/{book_id}/reviews")
def review(book_id: int, body: ReviewIn, user=Depends(current_user), conn=Depends(get_conn)):
    return _guard(submissions.add_review, conn, user, book_id, body.text)


@app.post("/api/books/{book_id}/nominations")
def nominate(book_id: int, body: NominationIn, user=Depends(current_user), conn=Depends(get_conn)):
    return _guard(submissions.nominate, conn, user, book_id, body.genre)


@app.get("/api/me/history")
def history(user=Depends(current_user), conn=Depends(get_conn)):
    return bot.BotTools(conn, user).get_reading_history()


# ---------- admin ----------

class ResolveIn(BaseModel):
    approve: bool
    note: str = ""


@app.get("/api/admin/queue", dependencies=[Depends(require_admin)])
def queue(conn=Depends(get_conn)):
    rows = conn.execute("SELECT * FROM moderation_queue WHERE status='open' ORDER BY created_at").fetchall()
    return [{**dict(r), "details": json.loads(r["details"])} for r in rows]


@app.post("/api/admin/queue/{item_id}", dependencies=[Depends(require_admin)])
def resolve(item_id: int, body: ResolveIn, conn=Depends(get_conn)):
    return _guard(submissions.resolve, conn, item_id, body.approve, body.note)


# ---------- desktop setup (local app only) ----------

class KeyIn(BaseModel):
    api_key: str = Field(min_length=20, max_length=300)


def require_desktop() -> None:
    if DESKTOP_PORT is None:
        raise HTTPException(404, "not available")


@app.get("/api/setup", dependencies=[Depends(require_desktop)])
def setup_status(conn=Depends(get_conn)):
    from . import desktop
    return {
        "has_api_key": desktop.has_credentials(),
        "mode": "ai" if llm.available() else "free",
        "configured": desktop.has_credentials() or desktop.load_settings().get("mode") == "free",
        "books": conn.execute("SELECT COUNT(*) FROM books WHERE status='approved'").fetchone()[0],
        "genres_with_lists": conn.execute("SELECT COUNT(DISTINCT genre) FROM top_books").fetchone()[0],
        "data_dir": str(desktop.data_dir()),
    }


@app.post("/api/setup/key", dependencies=[Depends(require_desktop)])
def setup_key(body: KeyIn):
    from . import desktop
    key = body.api_key.strip()
    if not key.startswith("sk-ant-"):
        raise HTTPException(400, "That doesn't look like an Anthropic API key (they start with sk-ant-).")
    desktop.store_api_key(key)
    return {"ok": True}


@app.post("/api/setup/free", dependencies=[Depends(require_desktop)])
def setup_free():
    from . import desktop
    desktop.choose_free_mode()
    return {"ok": True}


@app.post("/api/setup/sample", dependencies=[Depends(require_desktop)])
def setup_sample(conn=Depends(get_conn)):
    """Load 13 sample books (invented rating numbers), sort them into genres, and rank.
    Genres come from Claude Haiku with an API key, or from keyword rules in free mode."""
    from . import classify, desktop, free, sample
    from .ingest import openlibrary
    paths = sample.main(str(desktop.data_dir() / "sample_dumps"))
    openlibrary.build_catalog(conn, paths["works"], paths["authors"], paths["ratings"], paths["reading-log"], size=13)
    n = _guard(classify.classify_now, conn) if llm.available() else free.classify_all(conn)
    rank.rank_all(conn)
    return {"books_classified": n}
