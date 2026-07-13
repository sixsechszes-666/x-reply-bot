"""Campaign runner: wires reader (parse account) + writer (acting account), then
runs a reply pass and a follow pass with human-like delays. Reads = parse token;
writes (reply/follow/like) = the posting token. Honors dry_run (plan, don't act).

Every step is reported through an `on_event(kind, message, data)` callback so the
TUI and the Telegram bot can show live progress over the same engine.
"""
from __future__ import annotations

import random
import time

import history
from config import load_config
import reply_engine
import follow_engine


def _noop(kind, message, data=None):
    print(f"[{kind}] {message}")


def build_reader():
    """Reader bound to the PARSE account (read-only: search/timeline/followers)."""
    from tweet_sources import _load_creds
    from xclient import TwitterClient, TwitterReader
    token, proxy = _load_creds()
    if not token:
        raise RuntimeError("no parse AUTH_TOKEN set (.env)")
    return TwitterReader(TwitterClient(auth_token=token, proxy=proxy))


def build_writer(label: str | None = None):
    """Writer bound to the ACTING account (POST_AUTH_TOKEN / chosen account)."""
    from tweet_sources import _load_post_creds
    from xclient import TwitterClient, TwitterWriter
    token, proxy = _load_post_creds(label=label)
    if not token:
        raise RuntimeError("no posting token set (POST_AUTH_TOKEN / POST_ACCOUNTS)")
    client = TwitterClient(auth_token=token, proxy=proxy)
    client.ensure_ct0()
    return TwitterWriter(client)


def _sleep(cfg, on_event, stop=None):
    lo = cfg["limits"].get("min_delay_sec", 30)
    hi = max(lo, cfg["limits"].get("max_delay_sec", lo))
    d = random.uniform(lo, hi)
    on_event("wait", f"pausing {d:.0f}s")
    _interruptible_sleep(d, stop)


def _jit(n: int, pct: float = 0.10) -> int:
    """Humanize a cap with +/-pct jitter (e.g. 50 -> a random 45..55) so the bot
    never stops on a suspiciously round number."""
    n = int(n or 0)
    if n <= 0:
        return n
    return max(1, round(n * random.uniform(1 - pct, 1 + pct)))


def _short_gap(cfg, on_event, stop=None):
    """SMALL random gap between replies in UI/lists mode (default 3–10s). The LONG
    pause is reserved for AFTER a full round through all lists."""
    lo = cfg["limits"].get("reply_gap_min_s", 3)
    hi = max(lo, cfg["limits"].get("reply_gap_max_s", 10))
    d = random.uniform(lo, hi)
    on_event("wait", f"gap {d:.0f}s")
    _interruptible_sleep(d, stop)


def _interruptible_sleep(seconds: float, stop=None) -> None:
    """Sleep up to `seconds`, but bail early (in ~0.5s granularity) if stop()."""
    end = time.time() + seconds
    while time.time() < end:
        if stop and stop():
            return
        time.sleep(min(0.5, end - time.time()))


def run_campaign(cfg: dict | None = None, *, on_event=None, dry_run: bool | None = None,
                 post_label: str | None = None, stop=None) -> dict:
    """Run one reply + follow pass. `stop` is an optional callable -> bool to abort
    between actions. Returns stats dict."""
    cfg = cfg or load_config()
    on_event = on_event or _noop
    dry = cfg.get("dry_run", True) if dry_run is None else dry_run
    persona = cfg["persona"]
    stats = {"replied": 0, "followed": 0, "unfollowed": 0,
             "reply_planned": 0, "follow_planned": 0, "unfollow_planned": 0,
             "dry_run": dry}

    def stopped():
        return bool(stop and stop())

    # API reader (parse account). Not needed in pure cloak/UI lists mode, so a
    # missing parse token isn't fatal there — only the API find/follow paths need it.
    try:
        reader = build_reader()
    except Exception as e:
        reader = None
        on_event("info", f"no API reader ({str(e)[:80]}) — cloak/UI mode only")
    actor = None                          # built lazily on first real action

    def ensure_actor():
        nonlocal actor
        if actor is None:
            from actors import get_actor
            actor = get_actor(cfg, post_label)
            on_event("info", f"action backend: {actor.name}")
        return actor

    try:
        # ── reply pass ──────────────────────────────────────────────────────
        if cfg["reply"].get("enabled", True) and not stopped():
            on_event("phase", "finding tweets to reply to…")
            from comment_generator import generate_comment
            ui_mode = (cfg["actions"].get("backend") == "cloak"
                       and cfg["reply"].get("list_ids"))
            if ui_mode:
                # twitter_aio lists flow, ONE LIST AT A TIME: parse a list -> reply to
                # its posts -> parse the next list -> reply, ... Each post is opened
                # exactly once (parse + reply on the same page).
                on_event("info", "browser lists mode — per list: parse, reply, next list")
                actor = ensure_actor()
                cap = _jit(cfg["reply"].get("max_per_run", 10))   # ±10% (e.g. 50 -> ~45-55)
                if cap:
                    on_event("info", f"reply target this run: ~{cap}")
                for lid in reply_engine.shuffled_lists(cfg):
                    if stopped() or (cap and stats["reply_planned"] >= cap):
                        break
                    urls = reply_engine.list_urls(actor, cfg, lid)
                    on_event("info", f"list {lid}: {len(urls)} posts to scan")
                    for url in urls:
                        if stopped() or (cap and stats["reply_planned"] >= cap):
                            break
                        cand = reply_engine.cloak_candidate(actor, cfg, url)
                        if not cand:
                            continue
                        res = generate_comment(post_text=cand["text"], author=cand["author"],
                                               replies_context=cand["replies_context"], image_urls=[])
                        if res.get("skip") or not res.get("comment"):
                            on_event("skip", f"@{cand.get('author')}: {res.get('analysis', 'skipped')}")
                            continue
                        text = res["comment"]
                        stats["reply_planned"] += 1
                        on_event("reply_planned", f"@{cand.get('author')}\n  ↳ {text}",
                                 {"tweet": cand, "text": text})
                        if not dry:
                            try:
                                actor.reply_here(text)          # reply on the open page
                                if cfg["reply"].get("like_on_reply", True):
                                    try:
                                        actor.like_here()
                                    except Exception:
                                        pass
                                history.mark_replied(cand["id"], author=cand.get("author", ""),
                                                     text=text, url=cand.get("url", ""))
                                stats["replied"] += 1
                                on_event("replied", f"replied to @{cand.get('author')}")
                            except Exception as e:
                                on_event("error", f"reply to @{cand.get('author')} failed: {str(e)[:160]}")
                            if not stopped():
                                _short_gap(cfg, on_event, stopped)   # small gap between replies
            else:
                targets = reply_engine.find_targets(reader, cfg)
                on_event("info", f"{len(targets)} reply candidates")
                for t in targets:
                    if stopped():
                        break
                    res = generate_comment(post_text=t.get("text", ""),
                                           author=t.get("author", ""),
                                           replies_context=t.get("replies_context", ""),
                                           image_urls=[])
                    if res.get("skip") or not res.get("comment"):
                        on_event("skip", f"@{t.get('author')}: {res.get('analysis', 'skipped')}")
                        continue
                    text = res["comment"]
                    stats["reply_planned"] += 1
                    on_event("reply_planned",
                             f"@{t.get('author')} ({(t.get('views') or 0):,} views)\n"
                             f"  ↳ {text}", {"tweet": t, "text": text})
                    if not dry:
                        try:
                            act = ensure_actor()
                            act.reply(t, text)
                            if cfg["reply"].get("like_on_reply", True):
                                try:
                                    act.like(t)
                                except Exception:
                                    pass
                            history.mark_replied(t["id"], author=t.get("author", ""),
                                                 text=text, url=t.get("url", ""))
                            stats["replied"] += 1
                            on_event("replied", f"replied to @{t.get('author')}")
                        except Exception as e:
                            on_event("error", f"reply to @{t.get('author')} failed: {str(e)[:160]}")
                        if not stopped():
                            _sleep(cfg, on_event)

        # ── unfollow pass (rolling cap / legacy age churn) ───────────────
        if cfg["follow"].get("enabled", True) and cfg["follow"].get("auto_unfollow", True) and not stopped():
            stale = follow_engine.due_for_unfollow(cfg)
            if stale:
                on_event("phase", f"unfollowing {len(stale)} oldest active follows...")
            for u in stale:
                if stopped():
                    break
                handle = u.get("handle", "")
                stats["unfollow_planned"] += 1
                on_event("unfollow_planned", f"@{handle or u['id']}", {"user": u})
                if not dry:
                    try:
                        ensure_actor().unfollow({"id": u["id"], "screen_name": handle})
                        history.mark_unfollowed(u["id"], handle=handle)
                        stats["unfollowed"] += 1
                        on_event("unfollowed", f"unfollowed @{handle or u['id']}")
                    except Exception as e:
                        on_event("error", f"unfollow @{handle or u['id']} failed: {str(e)[:160]}")
                    if not stopped():
                        _sleep(cfg, on_event)

        # ── follow pass ─────────────────────────────────────────────────────
        if cfg["follow"].get("enabled", True) and not stopped():
            if not follow_engine.in_work_hours(cfg):
                on_event("info", "outside follow work-hours — skipping follow pass")
            else:
                on_event("phase", "gathering accounts to follow…")
                # Gather candidates via the API (it carries follower counts + ratio,
                # so the FULL quality gate — verified + min_followers + min_follow_ratio
                # — applies, exactly like twitter_aio's follower_bot). We still FOLLOW
                # through the chosen backend (cloak = in the browser). DOM scrape is a
                # fallback only when there's no parse token (reader unavailable).
                if reader is not None:
                    users = follow_engine.gather_follow_targets(reader, cfg)
                else:
                    users = follow_engine.gather_follow_targets_cloak(ensure_actor(), cfg)
                budget = follow_engine.remaining_budget(cfg)
                on_event("info", f"{len(users)} follow candidates (budget {budget} this run)")
                for u in users:
                    if stopped():
                        break
                    stats["follow_planned"] += 1
                    on_event("follow_planned", f"@{u.get('screen_name')}", {"user": u})
                    if not dry:
                        try:
                            ensure_actor().follow(u)
                            history.mark_followed(u["id"], handle=u.get("screen_name", ""),
                                                  source=u.get("source", ""))
                            stats["followed"] += 1
                            on_event("followed", f"followed @{u.get('screen_name')}")
                        except Exception as e:
                            on_event("error", f"follow @{u.get('screen_name')} failed: {str(e)[:160]}")
                        if not stopped():
                            _sleep(cfg, on_event)
    finally:
        if actor is not None:
            try:
                actor.close()
            except Exception:
                pass

    on_event("done", (f"dry-run: planned {stats['reply_planned']} replies, "
                      f"{stats['follow_planned']} follows, {stats['unfollow_planned']} unfollows"
                      if dry else
                      f"done: {stats['replied']} replies, {stats['followed']} follows, "
                      f"{stats['unfollowed']} unfollows"))
    return stats


def run_continuous(cfg: dict | None = None, *, on_event=None, dry_run: bool | None = None,
                   post_label: str | None = None, stop=None) -> dict:
    """The twitter_aio cadence, improved: ONE persistent browser stays open while
    replies flow continuously and follow batches interleave on a long cooldown
    (auto-unfollow churn on its own cooldown). Loops until stop() or the optional
    per-session reply cap. Improvements over the original: work-hours gate +
    daily/hourly follow budget + the verified quality filter + interruptible stop.
    """
    cfg = cfg or load_config()
    on_event = on_event or _noop
    dry = cfg.get("dry_run", True) if dry_run is None else dry_run
    cont = cfg.get("continuous", {}) or {}
    stats = {"replied": 0, "followed": 0, "unfollowed": 0,
             "reply_planned": 0, "follow_planned": 0, "unfollow_planned": 0,
             "cycles": 0, "dry_run": dry}

    def stopped():
        return bool(stop and stop())

    try:
        reader = build_reader()
    except Exception as e:
        reader = None
        on_event("info", f"no API reader ({str(e)[:80]}) — cloak/UI mode only")
    actor = None

    def ensure_actor():
        nonlocal actor
        if actor is None:
            from actors import get_actor
            actor = get_actor(cfg, post_label)
            on_event("info", f"action backend: {actor.name} (persistent)")
        return actor

    # cooldown timers (start "armed" so the first follow batch fires after one
    # cooldown, like twitter_aio — replies lead, follows interleave).
    follow_cd = random.uniform(cont.get("follow_cooldown_min_s", 600),
                               cont.get("follow_cooldown_max_s", 1080))
    unfollow_cd = random.uniform(cont.get("unfollow_cooldown_min_s", 360),
                                 cont.get("unfollow_cooldown_max_s", 720))
    last_follow = time.time()
    last_unfollow = time.time()
    max_session = _jit(cont.get("max_replies_per_session", 0) or 0)   # ±10% session target
    session_follows = 0

    def _follow_session_cap_reached():
        cap = int(cfg["follow"].get("max_per_session", 0) or 0)
        return cap > 0 and session_follows >= cap

    def maybe_follow_batch():
        """Non-rage: a random 4-10 batch on a long cooldown. RAGE: pinned to the
        rate window — whenever slots are free, drain up to rage_interleave_max now
        (no cooldown). Both honour work-hours + day/hour budget + session cap."""
        nonlocal last_follow, follow_cd, session_follows
        fcfg = cfg["follow"]
        if not fcfg.get("enabled", True) or stopped():
            return
        if not follow_engine.in_work_hours(cfg) or _follow_session_cap_reached():
            return
        rage = bool(fcfg.get("rage_mode", False))
        if rage:
            slots = follow_engine.follow_slots_available(cfg)
            if slots <= 0:
                return
            n = min(slots, int(fcfg.get("rage_interleave_max", 5)))
        else:
            if (time.time() - last_follow) < follow_cd:
                return
            n = min(follow_engine.batch_size(cfg), follow_engine.remaining_budget(cfg))
        if n > 0:
            # API gather (full KPI filter), browser follow — see the reply pass note.
            if reader is not None:
                users = follow_engine.gather_follow_targets(reader, cfg, limit=n)
            else:
                users = follow_engine.gather_follow_targets_cloak(ensure_actor(), cfg, limit=n)
            if users:
                on_event("phase", f"{'RAGE ' if rage else ''}follow batch — {len(users)} accounts")
            for u in users:
                if stopped() or _follow_session_cap_reached():
                    break
                stats["follow_planned"] += 1
                on_event("follow_planned", f"@{u.get('screen_name')}", {"user": u})
                if not dry:
                    try:
                        ensure_actor().follow(u)
                        history.mark_followed(u["id"], handle=u.get("screen_name", ""),
                                              source=u.get("source", ""))
                        stats["followed"] += 1
                        session_follows += 1
                        on_event("followed", f"followed @{u.get('screen_name')}")
                    except Exception as e:
                        on_event("error", f"follow @{u.get('screen_name')} failed: {str(e)[:160]}")
                    if not stopped():
                        _sleep(cfg, on_event, stopped)
        if not rage:
            last_follow = time.time()
            follow_cd = random.uniform(cont.get("follow_cooldown_min_s", 600),
                                       cont.get("follow_cooldown_max_s", 1080))
            on_event("info", f"next follow batch in ~{follow_cd/60:.0f} min")

    def maybe_unfollow():
        nonlocal last_unfollow, unfollow_cd
        if not cfg["follow"].get("auto_unfollow", True) or stopped():
            return
        if (time.time() - last_unfollow) < unfollow_cd:
            return
        due = follow_engine.due_for_unfollow(cfg)
        if due:
            u = due[0]                       # gentle: one at a time, oldest first
            handle = u.get("handle", "")
            stats["unfollow_planned"] += 1
            on_event("unfollow_planned", f"@{handle or u['id']}", {"user": u})
            if not dry:
                try:
                    ensure_actor().unfollow({"id": u["id"], "screen_name": handle})
                    history.mark_unfollowed(u["id"], handle=handle)
                    stats["unfollowed"] += 1
                    on_event("unfollowed", f"unfollowed @{handle or u['id']}")
                except Exception as e:
                    on_event("error", f"unfollow @{handle or u['id']} failed: {str(e)[:160]}")
        last_unfollow = time.time()
        unfollow_cd = random.uniform(cont.get("unfollow_cooldown_min_s", 360),
                                     cont.get("unfollow_cooldown_max_s", 720))

    on_event("phase", "continuous mode — browser stays open, interleaving replies + follows")
    try:
        from comment_generator import generate_comment
        while not stopped():
            stats["cycles"] += 1
            # LIVE settings: re-read config each cycle so dashboard / TG edits take
            # effect WITHOUT a restart (the run's dry/live mode is kept as-is).
            try:
                cfg = load_config()
                cont = cfg.get("continuous", {}) or {}
            except Exception:
                pass
            # backend OR visible-browser switched live? drop the actor so it
            # rebuilds (a browser's headless/headful is fixed at launch).
            want_name = "cloak" if cfg["actions"].get("backend") == "cloak" else "api"
            want_headful = bool(cfg["actions"].get("headful", True))
            if actor is not None and (
                getattr(actor, "name", None) != want_name
                or (want_name == "cloak" and getattr(actor, "headful", want_headful) != want_headful)):
                on_event("info", f"backend → {want_name} (rebuilding session)")
                try:
                    actor.close()
                except Exception:
                    pass
                actor = None
            did_reply_work = False
            if cfg["reply"].get("enabled", True):
                # The jump to follows can happen at ANY gap between replies, as soon
                # as it's allowed: maybe_follow_batch() self-gates on the cooldown /
                # free rate-window, and a random chance scatters WHICH gap it uses so
                # the moment isn't fixed. RAGE drains every chance it gets.
                _rage = cfg["follow"].get("rage_mode", False)
                ui_mode = (cfg["actions"].get("backend") == "cloak"
                           and cfg["reply"].get("list_ids"))
                if ui_mode:
                    # ONE LIST AT A TIME: parse a list -> reply to its posts -> next list.
                    actor = ensure_actor()
                    cap = _jit(cfg["reply"].get("max_per_run", 10))   # ±10% per-cycle cap
                    cycle_replies = 0
                    any_urls = False
                    for lid in reply_engine.shuffled_lists(cfg):
                        if stopped() or (cap and cycle_replies >= cap):
                            break
                        urls = reply_engine.list_urls(actor, cfg, lid)
                        if urls:
                            any_urls = True
                        on_event("info", f"cycle {stats['cycles']} · list {lid}: {len(urls)} posts")
                        for url in urls:
                            if stopped() or (cap and cycle_replies >= cap):
                                break
                            if _rage or random.random() < 0.5:
                                maybe_follow_batch()
                            maybe_unfollow()
                            if stopped():
                                break
                            cand = reply_engine.cloak_candidate(actor, cfg, url)
                            if not cand:
                                continue
                            res = generate_comment(post_text=cand["text"], author=cand["author"],
                                                   replies_context=cand["replies_context"], image_urls=[])
                            if res.get("skip") or not res.get("comment"):
                                on_event("skip", f"@{cand.get('author')}: {res.get('analysis', 'skipped')}")
                                continue
                            text = res["comment"]
                            stats["reply_planned"] += 1
                            cycle_replies += 1
                            on_event("reply_planned", f"@{cand.get('author')}\n  ↳ {text}",
                                     {"tweet": cand, "text": text})
                            if not dry:
                                try:
                                    actor.reply_here(text)          # reply on the open page
                                    if cfg["reply"].get("like_on_reply", True):
                                        try:
                                            actor.like_here()
                                        except Exception:
                                            pass
                                    history.mark_replied(cand["id"], author=cand.get("author", ""),
                                                         text=text, url=cand.get("url", ""))
                                    stats["replied"] += 1
                                    did_reply_work = True
                                    on_event("replied", f"replied to @{cand.get('author')}")
                                except Exception as e:
                                    on_event("error", f"reply to @{cand.get('author')} failed: {str(e)[:160]}")
                                if max_session and stats["replied"] >= max_session:
                                    on_event("done", f"session reply cap ({max_session}) reached")
                                    return stats
                                if not stopped():
                                    _short_gap(cfg, on_event, stopped)   # small gap between replies
                    if not any_urls:           # empty cycle — still let follows progress
                        maybe_follow_batch()
                        maybe_unfollow()
                else:
                    targets = reply_engine.find_targets(reader, cfg)
                    on_event("info", f"cycle {stats['cycles']}: {len(targets)} reply candidates")
                    for t in targets:
                        if stopped():
                            break
                        if _rage or random.random() < 0.5:
                            maybe_follow_batch()
                        maybe_unfollow()
                        if stopped():
                            break
                        if history.has_replied(t["id"]):
                            continue
                        res = generate_comment(post_text=t.get("text", ""),
                                               author=t.get("author", ""),
                                               replies_context=t.get("replies_context", ""),
                                               image_urls=[])
                        if res.get("skip") or not res.get("comment"):
                            on_event("skip", f"@{t.get('author')}: {res.get('analysis', 'skipped')}")
                            continue
                        text = res["comment"]
                        stats["reply_planned"] += 1
                        on_event("reply_planned",
                                 f"@{t.get('author')} ({(t.get('views') or 0):,} views)\n  ↳ {text}",
                                 {"tweet": t, "text": text})
                        if not dry:
                            try:
                                act = ensure_actor()
                                act.reply(t, text)
                                if cfg["reply"].get("like_on_reply", True):
                                    try:
                                        act.like(t)
                                    except Exception:
                                        pass
                                history.mark_replied(t["id"], author=t.get("author", ""),
                                                     text=text, url=t.get("url", ""))
                                stats["replied"] += 1
                                did_reply_work = True
                                on_event("replied", f"replied to @{t.get('author')}")
                            except Exception as e:
                                on_event("error", f"reply to @{t.get('author')} failed: {str(e)[:160]}")
                            if max_session and stats["replied"] >= max_session:
                                on_event("done", f"session reply cap ({max_session}) reached")
                                return stats
                            if not stopped():
                                _sleep(cfg, on_event, stopped)
                    if not targets:        # empty cycle — still let follows progress
                        maybe_follow_batch()
                        maybe_unfollow()
            else:
                # follow-only continuous: no replies, just follow (+ gentle unfollow)
                maybe_follow_batch()
                maybe_unfollow()
                # RAGE follow-only: when the window is full, sleep the EXACT seconds
                # until the next slot frees (pinned to the rate limit), then loop.
                if cfg["follow"].get("rage_mode") and follow_engine.follow_slots_available(cfg) <= 0:
                    wait = follow_engine.seconds_until_follow_slot(cfg)
                    if wait > 0:
                        on_event("info", f"RAGE window full — next slot in ~{wait:.0f}s")
                        _interruptible_sleep(min(wait + 1.0, 300), stopped)
                        continue

            if stopped():
                break
            wait = random.uniform(cont.get("cycle_wait_min_s", 20),
                                  cont.get("cycle_wait_max_s", 75))
            on_event("info", f"cycle done — next sweep in ~{wait:.0f}s")
            _interruptible_sleep(wait, stopped)
    finally:
        if actor is not None:
            try:
                actor.close()
            except Exception:
                pass

    on_event("done", f"stopped: {stats['replied']} replies, {stats['followed']} follows, "
                     f"{stats['unfollowed']} unfollows over {stats['cycles']} cycles")
    return stats
