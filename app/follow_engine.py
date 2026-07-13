"""Auto-follow targeting — a faithful port of the tuned follower_bot algorithm
from twitter_aio (quality filter + candidate queue + daily/hourly pacing +
auto-unfollow), adapted to this bot's xclient reader/writer + actor backends.

How it works:
  1. Gather candidates = the (verified-first) followers of each `seed_account`,
     keeping only quality accounts (min followers, follow-ratio, verified).
  2. If NOBODY passes the quality filter, fall back to following the followers
     of `fallback_seed` (e.g. @poly_enjoyer) with a relaxed filter — so a fresh
     account always has someone real to grow from.
  3. Candidates are cached in a queue (follow_queue.json) so we don't re-parse
     every run; we pop a batch sized to the remaining daily/hourly budget.
  4. Auto-unfollow can keep a rolling active-follow cap: first fill the active
     set, then remove the oldest bot-made follows when the cap tolerance is hit.

The actual follow/unfollow click happens through the chosen actor backend
(api = xclient writer, or ui/cloak = CloakBrowser), same as replies.
"""
from __future__ import annotations

import json
import os
import random
import time

from config import in_list, norm_handle
import history

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE_PATH = os.getenv("FOLLOW_QUEUE", os.path.join(HERE, "follow_queue.json"))


# ── candidate queue (persisted, deduped by user id) ─────────────────────────
def _load_queue() -> list[dict]:
    try:
        with open(QUEUE_PATH, encoding="utf-8") as f:
            q = json.load(f)
        return q if isinstance(q, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save_queue(q: list[dict]) -> None:
    try:
        with open(QUEUE_PATH, "w", encoding="utf-8") as f:
            json.dump(q, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def queue_size() -> int:
    return len(_load_queue())


def _add_to_queue(users: list[dict]) -> int:
    q = _load_queue()
    seen = {u["id"] for u in q}
    added = 0
    for u in users:
        if u["id"] not in seen:
            q.append(u)
            seen.add(u["id"])
            added += 1
    _save_queue(q)
    return added


def _pop_from_queue(n: int) -> list[dict]:
    q = _load_queue()
    batch, rest = q[:n], q[n:]
    _save_queue(rest)
    return batch


# ── quality filter ──────────────────────────────────────────────────────────
def _is_verified(u: dict) -> bool:
    return bool(u.get("is_blue_verified") or u.get("verified"))


def _passes_quality(u: dict, fcfg: dict) -> bool:
    """Mirror of twitter_aio parser._parse_user — the SAME gate applies to the
    fallback seed too (so we never follow unverified junk / fake-Elon spam)."""
    followers = u.get("followers_count") or 0
    following = u.get("friends_count") or 0
    if u.get("protected"):
        return False
    if followers < int(fcfg.get("min_followers", 500)):
        return False
    if followers == 0:
        return False
    if (following / followers) < float(fcfg.get("min_follow_ratio", 0.7)):
        return False
    if fcfg.get("require_verified", True) and not _is_verified(u):
        return False
    return True


def _eligible(u: dict, cfg: dict) -> bool:
    """Not banlisted and not already followed (ever)."""
    sn = u.get("screen_name")
    if not u.get("id") or not sn:
        return False
    if in_list(sn, cfg["lists"]["banlist"]):
        return False
    if history.has_followed(u["id"]):
        return False
    return True


def _collect_from_seed(reader, seed: str, fcfg: dict, want: int) -> list[dict]:
    """Fetch seed's followers (verified-first), keep only quality accounts. The
    SAME quality gate is applied to every seed including the fallback."""
    pages = int(fcfg.get("pages_per_seed", 2))
    per_page = max(20, min(100, want * 3))
    got = []
    try:
        if fcfg.get("prefer_verified", True):
            got = reader.get_blue_verified_followers(screen_name=seed, count=per_page)
        if len(got) < want:
            more = reader.get_followers(screen_name=seed, count=per_page, pages=pages)
            seen = {u["id"] for u in got}
            got += [u for u in more if u["id"] not in seen]
    except Exception:
        return []
    out = []
    for u in got:
        if _passes_quality(u, fcfg):
            out.append({"id": u["id"], "screen_name": u.get("screen_name"),
                        "name": u.get("name"), "source": seed})
    return out


# ── active-follow cap + pacing budget (counted across runs) ─────────────────
def _active_follow_bounds(cfg: dict) -> tuple[int, int, int] | None:
    """Return (target, lower, upper) for the rolling active-follow cap.

    active_follow_tolerance_pct accepts either 10 (= 10%) or 0.10 (= 10%).
    A cap of 0 disables cap-based churn and falls back to age-based unfollow.
    """
    f = cfg["follow"]
    cap = int(f.get("active_follow_cap", 0) or 0)
    if cap <= 0:
        return None
    raw_tol = float(f.get("active_follow_tolerance_pct", 10) or 0)
    tol = raw_tol / 100.0 if raw_tol > 1 else raw_tol
    tol = max(0.0, min(tol, 1.0))
    lower = max(0, int(round(cap * (1.0 - tol))))
    upper = max(cap, int(round(cap * (1.0 + tol))))
    return cap, lower, upper


def active_follow_bounds(cfg: dict) -> tuple[int, int, int] | None:
    return _active_follow_bounds(cfg)


def active_follow_slots(cfg: dict) -> int | None:
    """Available active-follow slots before hitting the tolerated upper bound."""
    bounds = _active_follow_bounds(cfg)
    if not bounds:
        return None
    _, _, upper = bounds
    return max(0, upper - history.active_follow_count())


def remaining_budget(cfg: dict) -> int:
    """How many follows we may do now, bounded by rate limits and active cap."""
    f = cfg["follow"]
    per_run = int(f.get("max_per_run", 20))
    day_left = int(f.get("max_per_day", 75)) - history.followed_since(86400)
    hour_left = int(f.get("max_per_hour", 12)) - history.followed_since(3600)
    budget = max(0, min(per_run, day_left, hour_left))
    slots = active_follow_slots(cfg)
    if slots is not None:
        budget = min(budget, slots)
    return max(0, budget)


def follow_slots_available(cfg: dict) -> int:
    """RAGE rate window: how many follows are allowed RIGHT NOW within the window
    (max_per_window per window_s), additionally bounded by the day/hour budget."""
    f = cfg["follow"]
    win = int(f.get("max_per_window", 15)) - history.followed_since(float(f.get("window_s", 1800)))
    return max(0, min(win, remaining_budget(cfg)))


def seconds_until_follow_slot(cfg: dict) -> float:
    """If the rate window is full, the exact seconds until the oldest follow ages
    out and a slot frees (0 if a slot is already free)."""
    if follow_slots_available(cfg) > 0:
        return 0.0
    window_s = float(cfg["follow"].get("window_s", 1800))
    oldest = history.oldest_follow_within(window_s)
    if oldest is None:
        return 0.0
    return max(0.0, window_s - (time.time() - oldest))


def batch_size(cfg: dict) -> int:
    """Random non-rage batch size (twitter_aio FOLLOWS_PER_BATCH_MIN..MAX)."""
    f = cfg["follow"]
    lo = int(f.get("batch_min", 4))
    hi = max(lo, int(f.get("batch_max", 10)))
    return random.randint(lo, hi)


def in_work_hours(cfg: dict) -> bool:
    from datetime import datetime
    wh = cfg["follow"].get("work_hours") or [0, 24]
    try:
        lo, hi = int(wh[0]), int(wh[1])
    except Exception:
        return True
    return lo <= datetime.now().hour < hi


# ── main entrypoint ─────────────────────────────────────────────────────────
def gather_follow_targets(reader, cfg: dict, limit: int | None = None) -> list[dict]:
    """Return up to the remaining budget of user dicts {id, screen_name, name,
    source} to follow. Refills the candidate queue from seeds (quality-filtered)
    when low; falls back to `fallback_seed` if no seed yields quality accounts."""
    f = cfg["follow"]
    budget = remaining_budget(cfg)
    if limit is not None:
        budget = min(budget, limit)
    if budget <= 0:
        return []

    # refill the queue if it can't cover this run's budget.
    # Seeds = the configured seed_accounts, or — when none are set — the default
    # base seed (poly_enjoyer). The SAME quality gate (verified/min-followers/
    # ratio) applies to every seed, so we never follow unverified junk.
    if queue_size() < budget:
        seeds = [norm_handle(s) for s in f.get("seed_accounts", []) if s.strip()]
        if not seeds:
            base = norm_handle(f.get("fallback_seed", "") or "")
            seeds = [base] if base else []
        random.shuffle(seeds)
        want = max(budget * 2, 20)
        collected = []
        for seed in seeds:
            cands = _collect_from_seed(reader, seed, f, want)
            collected += [c for c in cands if _eligible(c, cfg)]
            if len(collected) >= want:
                break
        _add_to_queue(collected)

    # pop a generous slice, take budget eligible ones, push the rest back so
    # stale/ineligible entries get dropped but unused-but-valid ones survive
    popped = _pop_from_queue(budget * 3)
    out, leftover = [], []
    for u in popped:
        if len(out) < budget and _eligible(u, cfg):
            out.append(u)
        elif _eligible(u, cfg):
            leftover.append(u)
        # ineligible (already-followed/banlisted) entries are simply dropped
    if leftover:
        _add_to_queue(leftover)
    return out


def _passes_quality_cloak(u: dict, fcfg: dict) -> bool:
    """UI quality gate. The browser UserCell exposes only `verified` + `can_follow`
    (no follower counts / ratio — those aren't in the cell), so we filter on those:
    require a Follow button (not already following) and, when require_verified is on,
    the blue check."""
    if not u.get("can_follow", True):
        return False
    if fcfg.get("require_verified", True) and not u.get("verified"):
        return False
    return True


def _collect_from_seed_cloak(actor, seed: str, fcfg: dict, want: int) -> list[dict]:
    """Scrape a seed's followers IN THE BROWSER, keeping only quality (verified +
    followable) accounts. Tries the `verified_followers` tab first (X caps it at
    ~30); if that doesn't yield enough, falls back to the regular `followers` tab
    and DEEP-scrolls it (infinite list), keeping only the verified ones. The same
    quality gate applies to both tabs."""
    # only count verified + followable cells toward the target while scrolling
    pred = lambda c: bool(c.get("verified")) and bool(c.get("can_follow"))
    deep = int(fcfg.get("followers_scrolls", 40))   # how far to scroll the followers tab
    plan = ([("verified_followers", 12), ("followers", deep)]
            if fcfg.get("prefer_verified", True) else [("followers", deep)])

    out, by = [], set()
    for sub, scrolls in plan:
        if len(out) >= want:
            break
        try:
            cells = actor.people_from(f"https://x.com/{seed}/{sub}",
                                      want=max(want * 2, 20), max_scrolls=scrolls,
                                      predicate=pred)
        except Exception:
            cells = []
        for c in cells:
            h = (c.get("handle") or "").lstrip("@")
            if not h or h.lower() == seed.lower() or h in by:
                continue
            cand = {"id": h, "screen_name": h, "name": h, "source": seed,
                    "verified": bool(c.get("verified")),
                    "can_follow": bool(c.get("can_follow")),
                    "follow_testid": c.get("follow_testid") or ""}
            if _passes_quality_cloak(cand, fcfg):
                out.append(cand); by.add(h)
    return out


def gather_follow_targets_cloak(actor, cfg: dict, limit: int | None = None) -> list[dict]:
    """UI version of gather_follow_targets: collects seed followers via the browser
    (collect_user_cells), same queue / budget / eligibility logic. Used when the
    cloak backend is active so follow discovery stays in the one browser."""
    f = cfg["follow"]
    budget = remaining_budget(cfg)
    if limit is not None:
        budget = min(budget, limit)
    if budget <= 0:
        return []

    if queue_size() < budget:
        seeds = [norm_handle(s) for s in f.get("seed_accounts", []) if s.strip()]
        if not seeds:
            base = norm_handle(f.get("fallback_seed", "") or "")
            seeds = [base] if base else []
        random.shuffle(seeds)
        want = max(budget * 2, 20)
        collected = []
        for seed in seeds:
            cands = _collect_from_seed_cloak(actor, seed, f, want)
            collected += [c for c in cands if _eligible(c, cfg)]
            if len(collected) >= want:
                break
        _add_to_queue(collected)

    popped = _pop_from_queue(budget * 3)
    out, leftover = [], []
    for u in popped:
        if len(out) < budget and _eligible(u, cfg):
            out.append(u)
        elif _eligible(u, cfg):
            leftover.append(u)
    if leftover:
        _add_to_queue(leftover)
    return out


def due_for_unfollow(cfg: dict) -> list[dict]:
    """Accounts to unfollow now, oldest first.

    With active_follow_cap > 0, the bot fills up to the tolerated upper bound
    first, then frees the oldest bot-made follows back toward the target. With
    cap disabled, it uses the legacy age-based unfollow_after_hours behavior.
    """
    f = cfg["follow"]
    if not f.get("auto_unfollow", True):
        return []
    bounds = _active_follow_bounds(cfg)
    if bounds:
        target, _, upper = bounds
        active = history.active_follow_count()
        if active < upper:
            return []
        return history.active_follows_oldest(max(1, active - target))
    return history.due_for_unfollow(float(f.get("unfollow_after_hours", 22)))
