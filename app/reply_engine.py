"""Find tweets worth replying to, then write a reply in the configured persona.

Targeting sources (all optional, combined): keyword/topic search, specific
accounts' newest tweets, X Lists (curated list timelines, like twitter_aio's
LIST_IDS mode), and an allowlist that is ALWAYS replied to (positively).
A banlist is never touched. Already-replied tweets are skipped via history.
"""
from __future__ import annotations

import random
import re

from config import in_list, norm_handle
import history


def _fresh(t: dict, max_age_hours: int) -> bool:
    age = t.get("age_seconds")
    return age is None or age <= max_age_hours * 3600


def format_replies_context(replies: list[dict]) -> str:
    """Render scraped replies as conversation context for generate_comment.
    Format: one `author: text` line per reply; "none" when there are no replies
    (the comment prompt treats "none" as 'ignore this section'). Ported from
    twitter_aio's format_replies_context."""
    if not replies:
        return "none"
    lines = []
    for r in replies:
        author = r.get("author") or "unknown"
        text = (r.get("text") or "").replace("\n", " ")[:150]
        lines.append(f"{author}: {text}")
    return "\n".join(lines)


def _candidate_ok(t: dict, cfg: dict, *, allow: bool) -> bool:
    if not t.get("id") or not (t.get("text") or "").strip():
        return False
    if in_list(t.get("author"), cfg["lists"]["banlist"]):
        return False
    if history.has_replied(t["id"]):
        return False
    r = cfg["reply"]
    if r.get("skip_replies_to_replies", True) and (t.get("text") or "").lstrip().startswith("@"):
        return False
    if allow:                                  # allowlisted authors bypass reach/age gates
        return True
    if not _fresh(t, r.get("max_age_hours", 24)):
        return False
    # reach gate: search results often lack a view count, so accept on EITHER
    # enough views OR enough likes (whichever signal X gave us).
    views, likes = (t.get("views") or 0), (t.get("likes") or 0)
    if views < r.get("min_views", 0) and likes < r.get("min_faves", 0):
        return False
    return True


def find_targets(reader, cfg: dict, limit: int | None = None) -> list[dict]:
    """Return de-duplicated candidate tweets to reply to, allowlist first."""
    r = cfg["reply"]
    limit = limit or r.get("max_per_run", 10)
    picked, seen = [], set()

    def take(tweets, *, allow):
        for t in tweets or []:
            if t["id"] in seen:
                continue
            if _candidate_ok(t, cfg, allow=allow):
                t["_allow"] = allow
                picked.append(t); seen.add(t["id"])

    # 1) allowlist accounts — always reply (positive), highest priority
    for h in cfg["lists"]["allowlist"]:
        try:
            take(reader.get_user_tweets(screen_name=norm_handle(h), count=10), allow=True)
        except Exception:
            pass
    # 2) explicit target accounts' newest tweets
    for h in r.get("accounts", []):
        try:
            take(reader.get_user_tweets(screen_name=norm_handle(h), count=10), allow=False)
        except Exception:
            pass
    # 3) X Lists — reply within curated lists (like twitter_aio's LIST_IDS mode).
    #    A list id is the digits from x.com/i/lists/<id>.
    for lid in r.get("list_ids", []):
        lid = str(lid).strip().rstrip("/").split("/")[-1]
        if not lid:
            continue
        try:
            take(reader.get_list_timeline(lid, count=30), allow=False)
        except Exception:
            pass
    # 4) keyword / topic searches (+ optional feed niche term)
    terms = list(r.get("keywords", []))
    if r.get("feed_niche"):
        terms.append(r["feed_niche"])
    for kw in terms:
        try:
            # Top = popular tweets worth replying to (Latest is fresh but no-reach)
            take(reader.search(kw, count=30, product="Top", pages=1), allow=False)
        except Exception:
            pass
    # allowlisted first, then by reach
    picked.sort(key=lambda t: (not t.get("_allow"), -(t.get("views") or 0)))
    return picked[:limit]


def shuffled_lists(cfg: dict) -> list[str]:
    """The configured X List ids in a RANDOM order (random queue each cycle). The
    caller processes them ONE AT A TIME — parse a list, reply to its posts, then move
    to the next list (twitter_aio's per-list rotation)."""
    lists = [str(x).strip() for x in cfg["reply"].get("list_ids", []) if str(x).strip()]
    random.shuffle(lists)
    return lists


def list_urls(actor, cfg: dict, lid: str) -> list[str]:
    """Open ONE X List in the browser and return its top `parse_count` tweet URLs,
    deduped against already-replied. Cheap list-level work only — the caller opens
    each post one at a time to parse + reply."""
    n = int(cfg["reply"].get("parse_count", 8))
    try:
        got = actor.list_tweets(lid, n)
    except Exception:
        return []
    out, seen = [], set()
    for u in got:
        tid = u.rstrip("/").split("/")[-1]
        if tid in seen or history.has_replied(tid):
            continue
        seen.add(tid); out.append(u)
    return out


def cloak_candidate(actor, cfg: dict, url: str) -> dict | None:
    """Open ONE list post in the browser, parse it + its replies (context), and
    apply the per-post filters (empty / banlist / reply-to-reply). Returns a ready
    candidate dict (with `replies_context`) or None to skip. Leaves the browser ON
    the tweet page so the caller can reply_here() without re-opening it."""
    k = int(cfg["reply"].get("replies_context_count", 5))
    try:
        d = actor.read_tweet(url, k)
    except Exception:
        return None
    text = (d.get("text") or "").strip()
    if not text:
        return None
    if in_list(d.get("author"), cfg["lists"]["banlist"]):
        return None
    if cfg["reply"].get("skip_replies_to_replies", True) and text.lstrip().startswith("@"):
        return None
    d["replies_context"] = format_replies_context(d.get("replies") or [])
    d["_allow"] = False
    return d


_SYS = (
    "You write a single short X (Twitter) REPLY in a specific persona. Rules:\n"
    "- Persona tone: {tone}\n- Themes you care about: {themes}\n"
    "- Emoji use: {emojis}\n- Max length: {max_chars} characters, ideally shorter.\n"
    "- {lang_rule}\n- {mood}\n"
    "- {instructions}\n"
    "- No hashtags, no links, no @handles, no quotation marks around the reply, "
    "no 'great post'/'well said' filler. Output ONLY the reply text."
)


def _persona_system(persona: dict, positive: bool, tweet_lang_hint: str = "") -> str:
    lang = (persona.get("language") or "auto").lower()
    if lang == "auto":
        lang_rule = "Reply in the SAME language as the tweet."
    else:
        lang_rule = f"Reply in {lang}."
    mood = ("This author is a priority — be warm, supportive and positive while still "
            "adding something real." if positive else
            "Be genuine and add value; agree, extend, or offer a sharp angle.")
    sys = _SYS.format(
        tone=persona.get("tone", ""), themes=persona.get("themes", ""),
        emojis=persona.get("emojis", "rarely"),
        max_chars=int(persona.get("max_chars", 240)),
        lang_rule=lang_rule, mood=mood,
        instructions=persona.get("instructions", ""),
    )
    samples = persona.get("samples") or []
    if samples:
        sys += "\nVoice examples (match this style, do NOT copy):\n" + \
               "\n".join(f"- {s}" for s in samples[:5])
    return sys


_CLEAN = re.compile(r'^[\s"“”\']+|[\s"“”\']+$')


def generate_reply(tweet: dict, persona: dict, *, positive: bool = False) -> str:
    """LLM reply text for a tweet, in persona. Empty string on failure."""
    from nvidia_client import call_nvidia
    body = " ".join((tweet.get("text") or "").split())
    user = (f"Tweet by @{tweet.get('author','?')}:\n\"{body}\"\n\n"
            "Write the reply now (reply text only).")
    try:
        out = call_nvidia(_persona_system(persona, positive), user,
                          max_tokens=160, temperature=0.8).strip()
    except Exception:
        return ""
    out = _CLEAN.sub("", out)
    out = re.sub(r"[#]\w+", "", out)                 # strip hashtags
    out = re.sub(r"https?://\S+", "", out).strip()
    cap = int(persona.get("max_chars", 240))
    if len(out) > cap:
        out = out[:cap].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return out
