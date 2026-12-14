"""Tiny files in Open Library's dump format, so the app can be tried without the multi-GB downloads.

The rating and shelving counts are invented sample numbers, not real data.
"""
import gzip
import json
import random
from pathlib import Path

WORKS = [
    # key, title, author key, author name, subjects, avg rating target, popularity
    ("OL1W", "Dune", "OL1A", "Frank Herbert", ["Science fiction", "Desert", "Politics"], 4.3, 400),
    ("OL2W", "The Left Hand of Darkness", "OL2A", "Ursula K. Le Guin", ["Science fiction", "Gender"], 4.1, 150),
    ("OL3W", "Foundation", "OL3A", "Isaac Asimov", ["Science fiction", "Galactic empires"], 4.2, 260),
    ("OL4W", "Neuromancer", "OL4A", "William Gibson", ["Science fiction", "Cyberpunk"], 3.9, 180),
    ("OL5W", "The Hobbit", "OL5A", "J.R.R. Tolkien", ["Fantasy", "Dragons", "Juvenile fiction"], 4.4, 500),
    ("OL6W", "A Wizard of Earthsea", "OL2A", "Ursula K. Le Guin", ["Fantasy", "Wizards"], 4.0, 160),
    ("OL7W", "The Name of the Wind", "OL7A", "Patrick Rothfuss", ["Fantasy", "Magic"], 4.5, 300),
    ("OL8W", "Pride and Prejudice", "OL8A", "Jane Austen", ["Love stories", "England", "Classics"], 4.3, 450),
    ("OL9W", "Jane Eyre", "OL9A", "Charlotte Bronte", ["Governesses", "Classics"], 4.1, 300),
    ("OL10W", "The Murder of Roger Ackroyd", "OL10A", "Agatha Christie", ["Detective and mystery stories"], 4.2, 200),
    ("OL11W", "The Hound of the Baskervilles", "OL11A", "Arthur Conan Doyle", ["Detective and mystery stories"], 4.1, 220),
    ("OL12W", "Sapiens", "OL12A", "Yuval Noah Harari", ["Human beings", "Civilization", "History"], 4.2, 350),
    ("OL13W", "A Brief History of Time", "OL13A", "Stephen Hawking", ["Cosmology", "Popular works"], 4.1, 260),
    ("OL14W", "Dune: Deluxe Edition", "OL1A", "Frank Herbert", ["Science fiction"], 4.4, 40),  # duplicate of OL1W
    ("OL15W", "Obscure Pamphlet", "OL15A", "Nobody", ["Pamphlets"], 2.0, 1),  # too unpopular to make the cut
]


def write(path: Path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write("\t".join(r) + "\n")


def main(out: str) -> dict:
    """Write the four sample dumps into `out`; returns their paths keyed like the ingest arguments."""
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(7)
    works, authors, ratings, shelves = [], {}, [], []
    for key, title, akey, aname, subjects, avg, pop in WORKS:
        doc = {"title": title, "authors": [{"author": {"key": f"/authors/{akey}"}}], "subjects": subjects,
               "description": {"type": "/type/text", "value": f"Sample description of {title}."},
               "first_publish_date": "1965"}
        works.append(["/type/work", f"/works/{key}", "1", "2024-01-01", json.dumps(doc)])
        authors[akey] = ["/type/author", f"/authors/{akey}", "1", "2024-01-01", json.dumps({"name": aname})]
        n_ratings = pop // 2
        for _ in range(n_ratings):
            r = max(1, min(5, round(rnd.gauss(avg, 0.8))))
            ratings.append([f"/works/{key}", "", str(r), "2024-01-01"])
        for _ in range(pop - n_ratings):
            shelves.append([f"/works/{key}", "", "already-read", "2024-01-01"])
    write(out_dir / "works.txt.gz", works)
    write(out_dir / "authors.txt.gz", authors.values())
    write(out_dir / "ratings.txt.gz", ratings)
    write(out_dir / "reading-log.txt.gz", shelves)
    return {k: str(out_dir / f"{k}.txt.gz") for k in ("works", "authors", "ratings", "reading-log")}
