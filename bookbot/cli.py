"""Command line for the data pipeline.  python -m bookbot <command> --help"""
import argparse
import json
import logging

import sys

from . import classify, config, db, llm, rank, review_lists
from .ingest import openlibrary


def main(argv=None):
    p = argparse.ArgumentParser(prog="bookbot")
    p.add_argument("--db", default=config.DB_PATH)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ingest", help="Step 1-2: build the catalog from Open Library dumps")
    s.add_argument("--works", required=True)
    s.add_argument("--authors", required=True)
    s.add_argument("--ratings", required=True)
    s.add_argument("--reading-log", required=True)
    s.add_argument("--size", type=int, default=config.CATALOG_SIZE)

    s = sub.add_parser("import-ratings", help="Blend another ratings source in (CSV)")
    s.add_argument("csv")

    s = sub.add_parser("classify", help="Step 3: assign genres (Batches API by default)")
    s.add_argument("--now", action="store_true", help="synchronous calls instead of a batch (small catalogs)")
    s.add_argument("--recheck", action="store_true", help=f"second pass on low-confidence books with {config.RECHECK_MODEL}")
    s.add_argument("--limit", type=int)

    s = sub.add_parser("collect", help="Step 3: apply finished batch results")
    s.add_argument("--no-wait", action="store_true")

    sub.add_parser("rank", help="Step 4/9: score books and rebuild every top 10")
    sub.add_parser("check-lists", help=f"Step 4b: {config.REVIEWER_MODEL} reviews each top 10")

    s = sub.add_parser("nightly", help="Classify new approved books, re-rank, optionally re-check lists")
    s.add_argument("--check-lists", action="store_true")

    s = sub.add_parser("chat", help="Talk to the bot in the terminal")
    s.add_argument("--user", default="cli-user")

    sub.add_parser("stats", help="Catalog counts")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        run(args, db.connect(args.db))
    except llm.CredentialsMissing as e:
        sys.exit(str(e))
    except TypeError as e:  # batch calls go to the SDK directly
        if "authentication" in str(e):
            sys.exit(str(llm.CredentialsMissing()))
        raise


def run(args, conn):

    if args.cmd == "ingest":
        n = openlibrary.build_catalog(conn, args.works, args.authors, args.ratings, args.reading_log, args.size)
        print(f"{n} books loaded")
    elif args.cmd == "import-ratings":
        print(f"{openlibrary.import_external_ratings(conn, args.csv)} books updated")
    elif args.cmd == "classify":
        if not llm.available():
            from . import free
            print(f"Free mode (no API key): {free.classify_all(conn, args.limit)} books sorted by keyword rules")
        elif args.now:
            print(f"{classify.classify_now(conn, args.limit, args.recheck)} books classified")
        else:
            ids = classify.submit_batches(conn, args.limit, args.recheck)
            print("submitted:", ", ".join(ids) or "nothing to do", "\nrun `python -m bookbot collect` when done")
    elif args.cmd == "collect":
        print(f"{classify.collect_batches(conn, wait=not args.no_wait)} books classified")
    elif args.cmd == "rank":
        tops = rank.rank_all(conn)
        print(f"{len(tops)} genres ranked")
    elif args.cmd == "check-lists":
        report = review_lists.check_all(conn)
        print(json.dumps(report, indent=2))
    elif args.cmd == "nightly":
        if llm.available():
            classify.classify_now(conn)  # user-added books approved by an admin, usually a handful
        else:
            from . import free
            free.classify_all(conn)
        rank.rank_all(conn)
        if args.check_lists:
            review_lists.check_all(conn)
        print("done")
    elif args.cmd == "chat":
        from . import bot
        session = None
        print("Type what you'd like to read next (Ctrl-D to quit).")
        while True:
            try:
                text = input("> ").strip()
            except EOFError:
                break
            if text:
                out = bot.chat(conn, args.user, text, session)
                session = out["session_id"]
                print(out["reply"], "\n")
    elif args.cmd == "stats":
        q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        print(json.dumps({
            "books": q("SELECT COUNT(*) FROM books WHERE status='approved'"),
            "unclassified": q("SELECT COUNT(*) FROM books WHERE status='approved' AND primary_genre IS NULL"),
            "genres_with_lists": q("SELECT COUNT(DISTINCT genre) FROM top_books"),
            "user_books": q("SELECT COUNT(*) FROM books WHERE source='user'"),
            "open_moderation_items": q("SELECT COUNT(*) FROM moderation_queue WHERE status='open'"),
        }, indent=2))


if __name__ == "__main__":
    main()
