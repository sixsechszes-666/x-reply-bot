"""Campaign configuration for the X auto-reply / auto-follow bot.

A single JSON file (config.json) holds the persona, reply targeting, follow
targeting, ban/allow lists and rate limits. Both the TUI dashboard and the
Telegram bot read/write this same file, so settings stay in sync across UIs.
"""
from __future__ import annotations

import copy
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.getenv("REPLY_CONFIG", os.path.join(HERE, "config.json"))

DEFAULT_CONFIG: dict = {
    "persona": {
        "name": "default",
        "tone": "friendly, sharp, concise — like a knowledgeable peer",
        "themes": "AI, tech, startups, crypto",
        "emojis": "rarely (0-1)",
        "max_chars": 240,
        "language": "auto",          # auto = match the tweet's language; or "en"/"ru"
        "instructions": ("Add genuine value or a sharp take. Be specific, never "
                         "generic praise. No hashtags, no links, no @handles, no "
                         "'great post' filler. Sound human."),
        "samples": [],               # example reply lines (manual or learned)
        "learned_from": "",          # @handle the persona was learned from, if any
    },
    "reply": {
        "enabled": True,
        "keywords": [],              # topic/keyword searches to pull tweets from
        "accounts": [],              # @handles whose newest tweets we reply to
        "list_ids": [],              # X List IDs (digits from x.com/i/lists/<id>) to reply within
        "parse_count": 8,            # cloak/UI mode: how many tweets to parse per list
        "replies_context_count": 5,  # cloak/UI mode: how many replies to scrape as context
        "feed_niche": "",            # optional niche label for trend/feed sourcing
        "min_views": 5000,           # skip low-reach tweets (keyword/feed sources)
        "min_faves": 20,
        "max_age_hours": 24,         # only reply to fresh tweets
        "max_per_run": 10,           # cap replies per campaign run
        "like_on_reply": True,       # also like the tweet we reply to
        "skip_replies_to_replies": True,   # only reply to top-level tweets
    },
    "follow": {
        "enabled": True,
        "seed_accounts": [],         # key accounts whose followers we follow
        "prefer_verified": True,     # follow their *verified* followers first (quality)
        "max_per_run": 20,           # cap follows per *single run*
        # ── quality filter (only follow accounts worth following) ──────────
        "min_followers": 500,        # skip accounts with fewer followers
        "min_follow_ratio": 0.7,     # following/followers >= this (active follow-backers)
        "require_verified": True,    # blue/gold/affiliate checkmark required
        "pages_per_seed": 2,         # how many follower pages to scroll per seed (API)
        "followers_scrolls": 40,     # cloak/UI: how deep to scroll the followers tab
                                     # (fallback when verified_followers ~30 isn't enough)
        # default/base seed: used when seed_accounts is empty. Its followers are
        # quality-filtered exactly like any seed (verified/min-followers/ratio) —
        # NOT a relaxed path. e.g. "poly_enjoyer".
        "fallback_seed": "poly_enjoyer",
        # ── pacing / anti-ban (counted across runs via history) ────────────
        "max_per_day": 75,           # hard daily follow cap
        "max_per_hour": 12,          # hard hourly follow cap
        "work_hours": [8, 23],       # only follow between these hours (local)
        # ── auto-unfollow ─────────────────────────────────────────────────
        "auto_unfollow": True,       # keep active bot-follows near the cap
        "active_follow_cap": 200,    # target active follows made by this bot (0 = legacy age mode)
        "active_follow_tolerance_pct": 10,  # +/- tolerance; 200 + 10% = upper bound 220
        "unfollow_after_hours": 22,  # legacy fallback when active_follow_cap is 0
        # ── batch sizing + rate window (twitter_aio parity) ───────────────
        "batch_min": 4,              # non-rage: random follows per batch (min)
        "batch_max": 10,             #           …and max
        "max_per_window": 15,        # hard ceiling: follows per rate window
        "window_s": 1800,            # rate window length (30 min)
        "max_per_session": 0,        # follows per continuous session (0 = unlimited)
        # ── RAGE mode ─────────────────────────────────────────────────────
        # rage = follow continuously pinned EXACTLY to the rate limit (no batch
        # cooldown); when the window is full, wait the exact seconds for a slot.
        # Interleaved with replies it drains up to rage_interleave_max per pass.
        "rage_mode": False,
        "rage_interleave_max": 5,
    },
    "lists": {
        "banlist": [],               # @handles we NEVER reply to / follow
        "allowlist": [],             # @handles we ALWAYS reply to (positive tone)
    },
    "limits": {
        "min_delay_sec": 30,         # human-like pause between actions (API mode)
        "max_delay_sec": 90,
        # UI/lists mode: SMALL random gap between replies; the LONG pause happens
        # only after a full round through all lists (continuous = cycle_wait_*).
        "reply_gap_min_s": 3,
        "reply_gap_max_s": 10,
    },
    "actions": {
        "backend": "api",            # "api" (curl-cffi, fast) or "cloak" (CloakBrowser, human-like)
        "headful": True,             # cloak backend: show the browser window (watch it act) vs hidden
    },
    # continuous mode = the twitter_aio cadence: ONE persistent browser kept open,
    # replies flow continuously while follow batches interleave on a long cooldown.
    "continuous": {
        "enabled": False,
        "follow_cooldown_min_s": 600,    # 10 min — min gap between follow batches
        "follow_cooldown_max_s": 1080,   # 18 min — max gap
        "follows_per_batch": 5,          # follows per interleaved batch (capped by day/hour budget)
        "unfollow_cooldown_min_s": 360,  # 6 min  — min gap between gentle unfollows
        "unfollow_cooldown_max_s": 720,  # 12 min — max gap
        "cycle_wait_min_s": 20,          # pause between source refreshes when out of tweets
        "cycle_wait_max_s": 75,
        "max_replies_per_session": 0,    # 0 = unlimited (stop only on user stop)
    },
    "dry_run": True,                 # True = generate/plan only, never post/follow
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def default_config() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)


def load_config(path: str = CONFIG_PATH) -> dict:
    """Load config, merged onto defaults so missing keys are filled in."""
    try:
        with open(path, encoding="utf-8") as f:
            return _deep_merge(DEFAULT_CONFIG, json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        return default_config()


def save_config(cfg: dict, path: str = CONFIG_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def norm_handle(h: str) -> str:
    """'@Foo ' / 'https://x.com/Foo' -> 'foo' (lowercased screen name)."""
    h = (h or "").strip()
    if "/" in h:                       # a URL — take the last path-ish segment
        h = h.rstrip("/").split("/")[-1].split("?")[0]
    return h.lstrip("@").strip().lower()


def in_list(handle: str, names: list[str]) -> bool:
    n = norm_handle(handle)
    return any(n == norm_handle(x) for x in (names or []))
