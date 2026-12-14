"""Portable desktop mode: data folder, saved settings, localhost-only guard, first-run setup."""
import json

import pytest
from conftest import json_response
from fastapi.testclient import TestClient

from bookbot import api, config, desktop

PORT = 8765


@pytest.fixture
def desk(tmp_path, monkeypatch, fake):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(config, "DB_PATH", config.DB_PATH)
    monkeypatch.setattr(config, "ADMIN_TOKEN", config.ADMIN_TOKEN)
    monkeypatch.setattr(api, "DESKTOP_PORT", PORT)
    desktop.apply_settings()
    yield TestClient(api.app, base_url=f"http://127.0.0.1:{PORT}")


def test_portable_data_folder(desk, tmp_path):
    assert config.DB_PATH == str(tmp_path / "BookbotData" / "bookbot.db")
    token = json.loads((tmp_path / "BookbotData" / "settings.json").read_text())["admin_token"]
    assert config.ADMIN_TOKEN == token and len(token) > 20
    desktop.apply_settings()
    assert config.ADMIN_TOKEN == token  # kept across restarts


def test_localhost_guard(desk):
    assert desk.get("/api/setup").status_code == 200
    other_host = TestClient(api.app, base_url="http://evil.example:8765")
    assert other_host.get("/api/setup").status_code == 403           # DNS rebinding
    r = desk.post("/api/setup/key", json={"api_key": "sk-ant-" + "x" * 30},
                  headers={"Origin": "https://evil.example"})
    assert r.status_code == 403                                      # another website posting to us
    assert not desktop.has_credentials()


def test_first_run_setup(desk, fake, tmp_path, monkeypatch):
    st = desk.get("/api/setup").json()
    assert st["has_api_key"] is False and st["configured"] is False and st["books"] == 0
    assert st["data_dir"] == str(tmp_path / "BookbotData")
    assert desk.post("/api/setup/key", json={"api_key": "not-a-real-key-at-all-xx"}).status_code == 400
    r = desk.post("/api/setup/key", json={"api_key": "sk-ant-" + "x" * 30},
                  headers={"Origin": f"http://127.0.0.1:{PORT}"})
    assert r.status_code == 200
    assert desk.get("/api/setup").json()["has_api_key"] is True
    import os
    assert os.environ["ANTHROPIC_API_KEY"].startswith("sk-ant-")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    from bookbot import llm
    llm.set_client(fake)  # saving a key resets the client; put the fake back

    # Sample books: Claude sorts them (fake reply here), then lists are built.
    def sort_books(kw):
        books = json.loads(kw["messages"][0]["content"])
        return json_response({"books": [{"id": b["id"], "primary": "Classics", "secondary": [], "confidence": 0.9}
                                        for b in books]})
    fake.then(sort_books)
    assert desk.post("/api/setup/sample").json() == {"books_classified": 13}
    st = desk.get("/api/setup").json()
    assert st["books"] == 13 and st["genres_with_lists"] == 1
    assert len(desk.get("/api/top/Classics").json()) == 10


def test_setup_hidden_outside_desktop(monkeypatch, ranked_catalog):
    monkeypatch.setattr(api, "DESKTOP_PORT", None)
    db_path = ranked_catalog.execute("PRAGMA database_list").fetchone()["file"]
    monkeypatch.setattr(config, "DB_PATH", db_path)
    assert TestClient(api.app).get("/api/setup").status_code == 404


def test_cli_commands_route_to_cli(desk, capsys):
    desktop.main(["stats"])
    assert '"books": 0' in capsys.readouterr().out
