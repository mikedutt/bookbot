# Bookbot

Bookbot ranks the most popular books, sorts them into genres, and keeps a top 10 for each genre.
Its chat bot, **Shelf**, recommends the best next book for each reader. Readers can also add books,
rate books, write reviews, and suggest a book for another genre.

## Free mode (no API key, no cost)

With no Anthropic credentials, the app switches to free mode automatically. Set `BOOKBOT_FREE=1`
to force it, or `0` to force Claude. In the Windows app, choose **Use free mode** on the first-run
screen. Everything still works, but the results are plainer:

| Step | With Claude | In free mode (`bookbot/free.py`) |
|---|---|---|
| Genres | Haiku 5.5 reads title, subjects and description | Keyword rules on library subjects; books with no match get no genre |
| List checks | Opus 5.5 catches wrong genres, box sets, study guides | Title rules catch box sets, study guides, journals |
| Moderation | Haiku 5.5, then Opus 5.5 if unsure | Rules for links, AI-instruction attempts, personal data, spoiler words; unclear nominations wait for you |
| Chat bot | Understands anything; explains picks in its own words | Understands genres and moods ("something scary") plus "finished *Title*, 4 stars" and "gave up on *Title*". Picks from the top 10, favoring authors and themes you rated highly and skipping what you've read |

Adding a key later switches everything back to Claude. Books that free mode couldn't sort are
then picked up by `classify`.

## Pipeline and which model does what

| Step | What happens | Model | Code |
|---|---|---|---|
| 1–2 | Build the catalog from Open Library dumps: keep the 500k most popular works, merge duplicates | none | `ingest/openlibrary.py` |
| 3 | Assign genres, 25 books per request, through the Batches API | **Claude Haiku 5.5** | `classify.py` |
| 3b | Second pass on books Haiku was unsure about (confidence < 0.6) | **Claude Sonnet 5.5** | `classify.py --recheck` |
| 4 | Score books with a Bayesian weighted rating; top 10 per genre | none (SQL + Python) | `rank.py` |
| 4b | Check each top 10 for wrong genres, box sets, study guides and duplicates, then re-rank | **Claude Opus 5.5** | `review_lists.py` |
| 5 | Chat bot that picks the reader's next book using their history | **Claude Opus 5.5**, `low` effort | `bot.py` |
| 6 | Check that a submitted book exists (Google Books) and isn't a duplicate | none | `ingest/lookup.py`, `submissions.py` |
| 7 | Moderate books, reviews and nominations, and assign genres, in real time | **Haiku 5.5**, then **Opus 5.5** if unsure, then a person | `submissions.py` |
| 9 | Nightly re-rank with user ratings and anti-manipulation rules | none | `rank.py` |

You can change any model with environment variables: `CLASSIFIER_MODEL`, `RECHECK_MODEL`,
`REVIEWER_MODEL`, `BOT_MODEL`, `BOT_EFFORT`.

Calls to Opus 5.5 and Sonnet 5.5 use the API's server-side refusal fallback (`fallbacks: "default"`).
If the model declines a request, the API retries it on another model in the same call. To turn
this off, set `USE_FALLBACKS=0`. Batch requests can't use it.

### Rough costs
- **Genres for 500k books:** about 20k Haiku batch requests, roughly **$10–15 once**.
- **List checks:** about 40 Opus calls per run, pennies.
- **Moderation:** under $0.001 per submission. Only unsure cases go to Opus.
- **Chat:** about $0.02 per turn on Opus 5.5 at `low` effort. Setting `BOT_MODEL=claude-sonnet-5-5` roughly halves that.

## Setup

```bash
pip install -r requirements.txt
```

```bash
ant auth login   # or: export ANTHROPIC_API_KEY=...
```

If Claude Code warns that its own `/login` is expiring or has ended, run `/login` before going on.
Otherwise Claude Code can switch to this sign-in without asking, which sends the conversation so
far to the Console organization and bills it there.

### 1. Build the catalog
Download the works, authors, ratings and reading-log files from https://openlibrary.org/developers/dumps.
The works file alone is several GB.

```bash
python -m bookbot ingest --works ol_dump_works_latest.txt.gz --authors ol_dump_authors_latest.txt.gz \
  --ratings ol_dump_ratings_latest.txt.gz --reading-log ol_dump_reading-log_latest.txt.gz --size 500000
```

Optional: blend in another ratings source, as a CSV with `work_key` or `isbn` or `title,author`, plus `avg_rating,rating_count`:

```bash
python -m bookbot import-ratings hardcover.csv
```

To try everything without the big downloads, generate small sample files instead. Their numbers are invented:

```bash
python scripts/make_sample_dumps.py sample_data
```

### 2. Assign genres

```bash
python -m bookbot classify             # sends batches (50% cheaper, most finish within an hour)
```

```bash
python -m bookbot collect              # waits, then applies results; re-run anytime
```

```bash
python -m bookbot classify --recheck   # Sonnet 5.5 second pass on low-confidence books
```

```bash
python -m bookbot collect
```

Books that fail in a batch stay unclassified, and the next `classify` picks them up.
For small catalogs, `classify --now` makes direct calls instead of using batches.

### 3. Rank and check the lists

```bash
python -m bookbot rank
```

```bash
python -m bookbot check-lists
```

### 4. Run the app

```bash
BOOKBOT_ADMIN_TOKEN=change-me uvicorn bookbot.api:app
```

Open http://localhost:8000 for chat, the top 10s, star ratings and an add-a-book form. To chat in
the terminal instead:

```bash
python -m bookbot chat --user me
```

### 5. Every night (cron)

```bash
python -m bookbot nightly --check-lists
```

This assigns genres to newly approved user books, re-ranks with user ratings, and re-checks the lists.

## Portable Windows app (Bookbot.exe)

A single exe with no installer. Double-click it: a small window shows the address, and the app
opens in your browser. Close the window to quit. On first run it asks for an Anthropic API key,
then offers to load 13 sample books to try it out.

![First-run screen](docs/setup-screen.png)

- **Portable:** the database and settings live in a `BookbotData` folder next to the exe, so you
  can move the folder or carry it on a USB stick. If that folder can't be written (for example,
  the exe is in Program Files), the app uses `%LOCALAPPDATA%\Bookbot` instead.
- **Your API key** is stored in `BookbotData\settings.json`. Anyone with that folder can use the
  key. An `ANTHROPIC_API_KEY` environment variable takes priority over the saved key.
- **Only your own browser can use it:** the app listens on `127.0.0.1`, and it refuses requests
  from other websites and from other hostnames.
- **Pipeline commands:** run these from a terminal, e.g. `Bookbot.exe ingest ...`,
  `Bookbot.exe classify`, `Bookbot.exe rank`. They use the same data folder.

**Building it.** PyInstaller only builds Windows exes on Windows. Two ways:
1. **GitHub:** push this project to a GitHub repository. Then go to Actions → "Build Windows exe" →
   Run workflow, and download `Bookbot.exe` from the run's artifacts. Pushing a `v*` tag also
   attaches the exe to a release.
2. **Any Windows PC with Python 3.12+:** double-click `build_windows.bat`. It produces `dist\Bookbot.exe`.

Windows SmartScreen will warn about an unsigned exe ("More info" → "Run anyway"). To remove the
warning for other people, sign the exe with a code-signing certificate.

## User submissions

| Submission | Checks in code | Model decision |
|---|---|---|
| New book | Rate limit, duplicate check, must exist in Google Books (otherwise a person reviews it) | Real book, and which genre? |
| Rating / reading status | 1–5, one per user per book, rate limit | none |
| Review | 10–5000 characters, rate limit | Approve, spoiler (hidden behind a tag), or reject. Attempts to instruct the AI are always rejected |
| Genre nomination | Valid genre, one per user per book per genre | Does the book fit? After 3 approved nominations it competes in that genre |

When Haiku is unsure (confidence < 0.8), Opus 5.5 decides. When Opus is unsure too, the item goes
to the admin queue:

```bash
curl -H "Authorization: Bearer $BOOKBOT_ADMIN_TOKEN" localhost:8000/api/admin/queue
```

```bash
curl -X POST -H "Authorization: Bearer $BOOKBOT_ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"approve": true}' localhost:8000/api/admin/queue/1
```

**How user ratings affect the top 10s.** User ratings count alongside outside ratings, with weight
`USER_RATING_WEIGHT` (default 1). Set it to 0 and user ratings only shape personal recommendations.
Protections:
- Only accounts at least 7 days old with at least 5 ratings count.
- People who give almost every book the same score count ¼.
- A sudden burst of ratings on one book (≥15 in 24h and ≥50% of its user ratings) is held back
  and sent to the admin queue.

**Prompt injection.** Reviews and submissions reach the models only as data inside tags.
Moderation rejects text that tries to instruct an AI. The bot's system prompt tells it never to
follow instructions found in tool results. The bot reads and writes only the signed-in user's data.

## Before going public

- **Sign-in:** the API trusts an `X-User-Id` header. Put real authentication in front of it.
- **Database:** SQLite is fine for one server. Move to Postgres for more traffic; the SQL is plain.
- **"Books like X" searches:** search currently uses SQLite full-text search. For better results,
  add embeddings (Voyage AI or an open-source model) in pgvector behind the `search_books` tool.
  Claude doesn't make embeddings.
- **Google Books:** set `GOOGLE_BOOKS_API_KEY` for a higher quota.
- **Live model calls are not tested yet.** The tests use a fake Claude client. Before launch, run
  `classify --now --limit 100` and a few chats against the real API, and check by hand that the
  genres and recommendations look right.

## Tests

```bash
python -m pytest -q
```

The tests cover ingest and duplicate merging, ranking, anti-manipulation, batch submit and collect,
list checks, every submission type, escalation, the bot's tool loop and session handling, refusals,
and the HTTP API.
