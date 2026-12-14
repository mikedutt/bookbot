"""Portable desktop launcher (the entry point of Bookbot.exe).

  Bookbot.exe                  start the app and open it in the browser
  Bookbot.exe ingest ...       any pipeline command from `python -m bookbot` (see README)

Portable: everything the app saves (database, settings) lives in a "BookbotData" folder next to the
exe, so the folder can be moved or put on a USB stick. If that folder can't be written (e.g. the exe
is in Program Files), %LOCALAPPDATA%\\Bookbot is used instead.
"""
import json
import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from . import config, db, llm

CLI_COMMANDS = {"ingest", "import-ratings", "classify", "collect", "rank", "check-lists", "nightly", "chat", "stats"}


def app_dir() -> Path:
    if getattr(sys, "frozen", False):  # running as the PyInstaller exe
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def data_dir() -> Path:
    portable = app_dir() / "BookbotData"
    try:
        portable.mkdir(exist_ok=True)
        probe = portable / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        return portable
    except OSError:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Bookbot"
        base.mkdir(parents=True, exist_ok=True)
        return base


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> dict:
    try:
        return json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_settings(settings: dict) -> None:
    settings_path().write_text(json.dumps(settings, indent=2), encoding="utf-8")


def apply_settings() -> dict:
    """Point the app at the data folder and load the saved key. An ANTHROPIC_API_KEY env var wins."""
    settings = load_settings()
    if not settings.get("admin_token"):
        settings["admin_token"] = secrets.token_urlsafe(24)
        save_settings(settings)
    config.DB_PATH = str(data_dir() / "bookbot.db")
    db.connect().close()  # create the tables on first run
    config.ADMIN_TOKEN = os.environ.get("BOOKBOT_ADMIN_TOKEN") or settings["admin_token"]
    if settings.get("api_key") and not os.environ.get("ANTHROPIC_API_KEY"):
        os.environ["ANTHROPIC_API_KEY"] = settings["api_key"]
        llm.set_client(None)
    if settings.get("mode") == "free" and not os.environ.get("ANTHROPIC_API_KEY"):
        config.FREE_MODE = "1"
    return settings


def choose_free_mode() -> None:
    settings = load_settings()
    settings["mode"] = "free"
    save_settings(settings)
    config.FREE_MODE = "1"


def store_api_key(key: str) -> None:
    settings = load_settings()
    settings["api_key"] = key
    settings["mode"] = "ai"
    save_settings(settings)
    config.FREE_MODE = "auto"
    os.environ["ANTHROPIC_API_KEY"] = key
    llm.set_client(None)  # next call builds a client with the new key


def has_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                or load_settings().get("api_key"))


def _free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def run_app(open_browser: bool = True) -> None:
    import uvicorn

    from . import api

    port = _free_port()
    api.DESKTOP_PORT = port  # turns on the localhost-only checks in api.py
    url = f"http://127.0.0.1:{port}/"
    print(f"Bookbot is running at {url}")
    print(f"Your data is in {data_dir()}")
    print("Keep this window open while you use Bookbot. Close it to quit.")
    if open_browser:
        threading.Timer(1.5, webbrowser.open, args=[url]).start()
    uvicorn.run(api.app, host="127.0.0.1", port=port, log_level="warning")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    apply_settings()
    if argv and (argv[0] in CLI_COMMANDS or argv[0].startswith("-")) and argv[0] not in ("--no-browser",):
        from . import cli
        cli.main(argv)
        return
    run_app(open_browser="--no-browser" not in argv)


if __name__ == "__main__":
    main()
