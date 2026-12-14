"""Central settings: models, ranking knobs, genre list, limits.

Everything can be overridden with environment variables of the same name.
"""
import os


def _env(name: str, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return type(default)(raw)


# ---- Models (one per job; see README "Which model does what") ----
CLASSIFIER_MODEL = _env("CLASSIFIER_MODEL", "claude-haiku-5-5")   # genres + moderation (high volume)
REVIEWER_MODEL = _env("REVIEWER_MODEL", "claude-opus-5-5")        # list checks + escalations (judgment)
BOT_MODEL = _env("BOT_MODEL", "claude-opus-5-5")                  # recommendation chat
RECHECK_MODEL = _env("RECHECK_MODEL", "claude-sonnet-5-5")       # second pass on low-confidence genres
BOT_EFFORT = _env("BOT_EFFORT", "low")                            # low keeps chat fast and cheap

# Server-side refusal fallback for Opus 5.5 calls (Claude API only; not allowed in batches).
USE_FALLBACKS = _env("USE_FALLBACKS", 1) == 1
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Free mode: rules instead of Claude (no API costs). "auto" = free when no Anthropic credentials are set.
FREE_MODE = os.environ.get("BOOKBOT_FREE", "auto")  # auto | 1 | 0

# ---- Storage ----
DB_PATH = _env("BOOKBOT_DB", "bookbot.db")

# ---- Catalog ----
CATALOG_SIZE = _env("CATALOG_SIZE", 500_000)
CLASSIFY_BOOKS_PER_REQUEST = _env("CLASSIFY_BOOKS_PER_REQUEST", 25)
BATCH_MAX_REQUESTS = 50_000  # well under the API's 100k / 256 MB per-batch limits

# ---- Ranking ----
TOP_N = 10
VOTE_PERCENTILE = 0.80          # m = this percentile of rating counts in the genre
MIN_M = 25                      # floor for m so tiny genres still need real support
MIN_VOTES_FOR_TOP = 20          # a book needs this many (weighted) ratings to enter a top 10
USER_RATING_WEIGHT = _env("USER_RATING_WEIGHT", 1.0)   # 0 = user ratings only feed personal recs
NOMINATIONS_TO_JOIN_GENRE = 3   # approved nominations before a book joins another genre's pool

# ---- Anti-manipulation ----
TRUSTED_ACCOUNT_AGE_DAYS = 7
TRUSTED_MIN_RATINGS = 5
FLAT_RATER_WEIGHT = 0.25        # users who give (almost) everything the same score
BURST_WINDOW_HOURS = 24
BURST_MIN_RATINGS = 15          # a burst needs at least this many ratings in the window...
BURST_SHARE = 0.5               # ...and must be at least this share of the book's user ratings

# ---- Submission limits (per user per hour) ----
RATE_LIMITS = {"book": 5, "review": 10, "rating": 60, "nomination": 10}

# ---- Moderation ----
GENRE_RECHECK_BELOW = 0.6       # genre confidence under this gets a second pass
CONFIDENCE_TO_AUTO_DECIDE = 0.8  # below this, Haiku's decision is escalated to Opus

# ---- Admin ----
ADMIN_TOKEN = os.environ.get("BOOKBOT_ADMIN_TOKEN", "")

GENRES = [
    "Literary Fiction", "Historical Fiction", "Mystery", "Thriller & Suspense", "Crime",
    "Horror", "Science Fiction", "Fantasy", "Romance", "Contemporary Fiction",
    "Young Adult", "Children's", "Classics", "Poetry", "Drama & Plays",
    "Graphic Novels & Comics", "Short Stories", "Humor",
    "Biography & Memoir", "History", "Science", "Popular Science", "Philosophy",
    "Religion & Spirituality", "Psychology", "Self-Help", "Business & Economics",
    "Politics & Society", "True Crime", "Travel", "Nature & Environment",
    "Health & Fitness", "Food & Cooking", "Art & Design", "Music", "Sports",
    "Technology & Computing", "Mathematics", "Education & Reference", "Parenting & Family",
]
