"""Fake Anthropic client: tests script what each Claude call returns and inspect what was sent."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from bookbot import config, db, llm  # noqa: E402


class Block(SimpleNamespace):
    def to_dict(self):
        return {k: v for k, v in vars(self).items()}


def text_response(text, stop="end_turn"):
    return SimpleNamespace(content=[Block(type="text", text=text)], stop_reason=stop, stop_details=None)


def json_response(obj):
    return text_response(json.dumps(obj))


def tool_response(*calls, text=None):
    content = [Block(type="thinking", thinking="", signature="sig")]
    if text:
        content.append(Block(type="text", text=text))
    for i, (name, args) in enumerate(calls):
        content.append(Block(type="tool_use", id=f"toolu_{name}_{i}", name=name, input=args))
    return SimpleNamespace(content=content, stop_reason="tool_use", stop_details=None)


class FakeMessages:
    def __init__(self, owner, beta):
        self.owner, self.beta = owner, beta

    def create(self, **kw):
        kw = json.loads(json.dumps(kw, default=lambda o: o.to_dict() if hasattr(o, "to_dict") else str(o)))
        self.owner.calls.append({"beta": self.beta, **kw})
        if not self.owner.script:
            raise AssertionError(f"unexpected Claude call: model={kw.get('model')}")
        nxt = self.owner.script.pop(0)
        return nxt(kw) if callable(nxt) else nxt


class FakeClient:
    def __init__(self):
        self.calls, self.script = [], []
        self.messages = FakeMessages(self, beta=False)
        self.beta = SimpleNamespace(messages=FakeMessages(self, beta=True))

    def then(self, *responses):
        self.script.extend(responses)
        return self


@pytest.fixture
def fake():
    client = FakeClient()
    llm.set_client(client)
    yield client
    llm.set_client(None)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "test.db"))
    yield c
    c.close()


@pytest.fixture
def sample_dumps(tmp_path):
    import make_sample_dumps
    out = tmp_path / "dumps"
    make_sample_dumps.main(str(out))
    return {k: str(out / f"{k}.txt.gz") for k in ("works", "authors", "ratings", "reading-log")}


@pytest.fixture
def ranked_catalog(conn, sample_dumps, monkeypatch):
    """Sample catalog with genres assigned by hand and top lists built."""
    from bookbot import rank
    from bookbot.ingest import openlibrary
    monkeypatch.setattr(config, "MIN_VOTES_FOR_TOP", 5)
    monkeypatch.setattr(config, "MIN_M", 5)
    openlibrary.build_catalog(conn, sample_dumps["works"], sample_dumps["authors"], sample_dumps["ratings"],
                              sample_dumps["reading-log"], size=13)
    genre_by_title = {
        "Dune": "Science Fiction", "The Left Hand of Darkness": "Science Fiction", "Foundation": "Science Fiction",
        "Neuromancer": "Science Fiction", "The Hobbit": "Fantasy", "A Wizard of Earthsea": "Fantasy",
        "The Name of the Wind": "Fantasy", "Pride and Prejudice": "Classics", "Jane Eyre": "Classics",
        "The Murder of Roger Ackroyd": "Mystery", "The Hound of the Baskervilles": "Mystery",
        "Sapiens": "History", "A Brief History of Time": "Popular Science",
    }
    with conn:
        for row in conn.execute("SELECT id, title FROM books").fetchall():
            db.set_genres(conn, row["id"], genre_by_title[row["title"]], [], 0.95)
    rank.rank_all(conn)
    return conn


def book_id(conn, title):
    return conn.execute("SELECT id FROM books WHERE title=?", (title,)).fetchone()[0]
