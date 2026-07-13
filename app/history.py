"""Dedup memory + activity log: which tweets we've replied to and which users we've
followed (with timestamps and details), so a campaign never repeats itself and the
dashboard has real data to chart. Plain JSON on disk."""
from __future__ import annotations

import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY_PATH = os.getenv("REPLY_HISTORY", os.path.join(HERE, "history.json"))


def _load() -> dict:
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            d = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        d = {}
    d.setdefault("replied", {})        # tweet_id -> ts (fast dedup)
    d.setdefault("followed", {})       # user_id  -> ts  (permanent dedup: never re-follow)
    d.setdefault("follow_active", {})  # user_id  -> {handle, ts}  (still-following, unfollow queue)
    d.setdefault("reply_log", [])      # [{ts, id, author, text, url}]
    d.setdefault("follow_log", [])     # [{ts, id, handle, source, url}]
    d.setdefault("unfollow_log", [])   # [{ts, id, handle}]
    return d


def _save(d: dict) -> None:
    try:
        with open(HISTORY_PATH, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def has_replied(tweet_id: str) -> bool:
    return str(tweet_id) in _load()["replied"]


def mark_replied(tweet_id: str, *, author: str = "", text: str = "", url: str = "") -> None:
    d = _load()
    d["replied"][str(tweet_id)] = int(time.time())
    d["reply_log"].append({"ts": int(time.time()), "id": str(tweet_id),
                           "author": author or "", "text": text or "", "url": url or ""})
    d["reply_log"] = d["reply_log"][-2000:]
    _save(d)


def has_followed(user_id: str) -> bool:
    return str(user_id) in _load()["followed"]


def mark_followed(user_id: str, *, handle: str = "", source: str = "") -> None:
    d = _load()
    now = int(time.time())
    d["followed"][str(user_id)] = now
    d["follow_active"][str(user_id)] = {"handle": handle or "", "ts": now}
    d["follow_log"].append({"ts": now, "id": str(user_id),
                            "handle": handle or "", "source": source or "",
                            "url": f"https://x.com/{handle}" if handle else ""})
    d["follow_log"] = d["follow_log"][-2000:]
    _save(d)


def mark_unfollowed(user_id: str, *, handle: str = "") -> None:
    """Remove from the active-follow set (so we don't unfollow twice) and log it.
    Stays in `followed` permanently so we never re-follow the same account."""
    d = _load()
    rec = d["follow_active"].pop(str(user_id), None)
    handle = handle or (rec or {}).get("handle", "")
    d["unfollow_log"].append({"ts": int(time.time()), "id": str(user_id),
                              "handle": handle})
    d["unfollow_log"] = d["unfollow_log"][-2000:]
    _save(d)


def active_follow_count() -> int:
    """How many bot-made follows are still active."""
    return len(_load()["follow_active"])


def active_follows_oldest(limit: int | None = None) -> list[dict]:
    """Still-active bot follows, oldest first. Returns [{id, handle, ts}]."""
    out = []
    for uid, rec in _load()["follow_active"].items():
        if isinstance(rec, dict):
            ts = rec.get("ts", 0) or 0
            handle = rec.get("handle", "") or ""
        else:
            ts, handle = 0, ""
        out.append({"id": str(uid), "handle": handle, "ts": ts})
    out.sort(key=lambda x: (x.get("ts", 0), x["id"]))
    if limit is not None:
        out = out[:max(0, int(limit))]
    return out


def due_for_unfollow(after_hours: float) -> list[dict]:
    """Accounts followed >= after_hours ago that we're still following.
    Returns [{id, handle}] (oldest first)."""
    now = time.time()
    cutoff = after_hours * 3600
    out = []
    for uid, rec in _load()["follow_active"].items():
        ts = rec.get("ts", 0) if isinstance(rec, dict) else 0
        if now - ts >= cutoff:
            out.append({"id": uid, "handle": (rec or {}).get("handle", ""), "ts": ts})
    out.sort(key=lambda x: (x.get("ts", 0), x["id"]))
    return out


def followed_since(seconds: float) -> int:
    """How many follows we've made in the last `seconds` (windowed rate limit)."""
    now = time.time()
    return sum(1 for e in _load()["follow_log"] if now - e.get("ts", 0) <= seconds)


def oldest_follow_within(seconds: float):
    """Oldest follow timestamp still inside the window (for slot-free timing), or None."""
    now = time.time()
    ts = [e.get("ts", 0) for e in _load()["follow_log"] if now - e.get("ts", 0) <= seconds]
    return min(ts) if ts else None


def reply_log() -> list:
    return _load()["reply_log"]


def follow_log() -> list:
    return _load()["follow_log"]


def stats() -> dict:
    d = _load()
    return {"replied": len(d["replied"]), "followed": len(d["followed"])}
