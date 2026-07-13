"""tweet_sources.py — pull real, high-performing Polymarket tweets from X so the
generator can borrow a fresh *structure* (not the words) each run, instead of
producing near-identical posts.

Two streams are available (one X client per thread, curl_cffi sessions are
not shareable). A `source` switch picks which run:
  * SEARCH   — advanced keyword search: Polymarket + hype keywords, min_faves,
               last N days. Structures from the whole Polymarket conversation,
               not a fixed handful of accounts. (DEFAULT.)
  * ACCOUNTS — recent posts from the curated reference accounts (REF_ACCOUNTS).
  * BOTH     — run both in parallel and merge.
Select with the `source=` argument, the TEMPLATE_SOURCE env var, the post_ui
"K src" toggle, or make_post's --template-source.

Everything fetched is saved under post_data/ (raw query meta + parsed tweets)
so you can tune the queries and the prompt later.

Auth: reuses the existing X `auth_token` cookie. We look for AUTH_TOKEN in the
environment, then in a few known .env files, so no extra setup is needed.
"""
from __future__ import annotations

import os
import re
import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

try:
    from dotenv import dotenv_values
except Exception:                       # dotenv is optional
    dotenv_values = None

from xclient import TwitterClient, TwitterReader

HERE = Path(__file__).resolve().parent
POST_DATA = HERE / "post_data"

# Reference accounts whose Polymarket posts we mine for structure (variant 1).
REF_ACCOUNTS = ["PolymarketStory", "mahera777"]

# Hype keywords for the advanced search (variant 2) — mirrors the search URL.
SEARCH_KEYWORDS = '(screenshot OR chart OR mover OR volume OR whale OR "smart money" OR profit OR odds)'

# Where post structures are mined from. "search" = advanced keyword search only
# (the default — the whole Polymarket conversation, not a fixed account list);
# "accounts" = REF_ACCOUNTS only; "both" = merge the two.
_VALID_SOURCES = ("search", "accounts", "both")
DEFAULT_SOURCE = "search"


def _resolve_source(source):
    """Pick the effective source. The TEMPLATE_SOURCE env var overrides the
    argument when set to a valid value; otherwise the argument is used; an
    unknown value falls back to the default."""
    env = (os.getenv("TEMPLATE_SOURCE") or "").strip().lower()
    if env in _VALID_SOURCES:
        return env
    return source if source in _VALID_SOURCES else DEFAULT_SOURCE

# .env files to probe for AUTH_TOKEN, in priority order: next to the code (app/),
# then the project root (one level up) so a .env dropped in either place works.
_ENV_CANDIDATES = [
    HERE / ".env",
    HERE.parent / ".env",
]


def _load_creds():
    """Return (auth_token, proxy). Env wins; then the known .env files."""
    token = (os.getenv("AUTH_TOKEN") or "").strip()
    proxy = (os.getenv("PROXY") or "").strip() or None
    if token:
        return token, proxy
    if dotenv_values:
        for env_path in _ENV_CANDIDATES:
            if not env_path.exists():
                continue
            vals = dotenv_values(env_path)
            token = (vals.get("AUTH_TOKEN") or "").strip()
            if token:
                proxy = (vals.get("PROXY") or "").strip() or None
                return token, proxy
    return "", proxy


def _env_val(key):
    """Read KEY from os.environ, else from the known .env files."""
    v = (os.getenv(key) or "").strip()
    if v:
        return v
    if dotenv_values:
        for env_path in _ENV_CANDIDATES:
            if env_path.exists():
                v = (dotenv_values(env_path).get(key) or "").strip()
                if v:
                    return v
    return ""


def _stored_accounts():
    """Runtime-managed profiles (added via the TG bot / dashboard). [] if none."""
    try:
        import accounts_store
        return accounts_store.load()
    except Exception:
        return []


def account_proxy(label=None):
    """Proxy for an acting account: the profile's own proxy if set, else global."""
    _, gproxy = _load_creds()
    if label:
        for a in _stored_accounts():
            if a.get("name") == label:
                return (a.get("proxy") or "").strip() or gproxy
    return gproxy


def post_accounts():
    """Return [(label, token)] of the acting accounts you can choose from.
    Source priority: runtime profiles (accounts.json), then POST_ACCOUNTS
    ('label:token,label:token'), then POST_AUTH_TOKEN ('post'), then the parse
    AUTH_TOKEN ('parse'). Labels must be unique-ish."""
    accts, seen = [], set()
    for a in _stored_accounts():                 # runtime-managed profiles win
        tok = a.get("token")
        if tok and tok not in seen:
            accts.append((a.get("name") or f"acct{len(accts) + 1}", tok)); seen.add(tok)
    raw = _env_val("POST_ACCOUNTS")
    if raw:
        for part in re.split(r"[,\n]+", raw):
            part = part.strip()
            if not part:
                continue
            label, _, tok = part.partition(":")
            label, tok = label.strip(), tok.strip()
            if tok and tok not in seen:
                accts.append((label or f"acct{len(accts) + 1}", tok)); seen.add(tok)
    pt = _env_val("POST_AUTH_TOKEN")
    if pt and pt not in seen:
        accts.append(("post", pt)); seen.add(pt)
    if not accts:
        token, _ = _load_creds()
        if token:
            accts.append(("parse", token))
    return accts


def _load_post_creds(label=None):
    """Return (auth_token, proxy) for the ACTING account. Picks the account named
    `label` from post_accounts(); defaults to the first. Proxy is the profile's own
    (if set in accounts.json) else the global PROXY."""
    accts = post_accounts()
    if not accts:
        token, proxy = _load_creds()
        return token, proxy
    if label:
        for lbl, tok in accts:
            if lbl == label:
                return tok, account_proxy(label)
    first_label, first_tok = accts[0]
    return first_tok, account_proxy(first_label)


def load_env():
    """Load EVERY KEY=VALUE from the local .env into os.environ so the whole process
    tree can see them — AUTH_TOKEN, PROXY (which must reach the headless duck.ai
    capture browser, it ignores TUN/system proxies), TG_BOT_TOKEN, etc. Real
    environment values are never overridden. Call once at startup."""
    if not dotenv_values:
        return
    for env_path in _ENV_CANDIDATES:
        if not env_path.exists():
            continue
        for key, val in dotenv_values(env_path).items():
            v = (val or "").strip()
            if v and not (os.getenv(key) or "").strip():
                os.environ[key] = v
        break


def _since(days: int) -> str:
    d = datetime.now(timezone.utc) - timedelta(days=days)
    return d.strftime("%Y-%m-%d")


# cached X session (cookies incl. ct0) so we can skip the network handshake that
# x.com sometimes resets (curl 35). Reused for up to 12h; refreshed on save.
_XSESS = POST_DATA / "x_session.json"


def _is_transient(e) -> bool:
    """True for the intermittent TLS/connection resets x.com throws (curl 35),
    which succeed on a fresh attempt — worth retrying."""
    s = str(e).lower()
    return ("curl: (35)" in s or "connection was reset" in s or "recv failure" in s
            or "tls connect error" in s or "curl: (56)" in s or "timed out" in s)


def _x_attempts(default=4) -> int:
    """Retry count for transient X resets. Raise X_RETRIES on a flaky network."""
    try:
        return min(max(int(os.getenv("X_RETRIES", str(default))), 1), 10)
    except ValueError:
        return default


def _x_retry(fn, *args, attempts=None, label="", **kwargs):
    """Call an X request, retrying transient curl-35 resets with backoff. ~17% of
    requests reset, so 4 tries drops the failure odds to ~0.1% (tune with X_RETRIES).
    Re-raises the last error if every attempt is a NON-transient failure or all
    transient ones fail."""
    if attempts is None:
        attempts = _x_attempts()
    dbg = os.getenv("X_DEBUG", "").strip().lower() in ("1", "true", "yes")
    tag = f"{label} " if label else ""
    last = None
    for i in range(max(1, attempts)):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last = e
            if not _is_transient(e):
                if dbg:
                    print(f"[X]: {tag}non-transient error: {e!r}")
                raise
            if dbg:
                print(f"[X]: {tag}transient (try {i + 1}/{attempts}): {e}")
            if i < attempts - 1:
                time.sleep(0.8 * (i + 1))            # 0.8s, 1.6s, 2.4s
    # full (untruncated) error when we finally give up, for diagnosis
    print(f"[X]: {tag}gave up after {attempts} tries — {last}")
    raise last


def _new_client(token, proxy, retries=None):
    """X client factory. Does a FRESH ct0 warmup handshake every time — exactly the
    behaviour that worked 100% before the multi-mode rework. (An earlier version
    cached/reused the session and skipped the handshake; firing a cold GraphQL call
    without that warmup correlated with curl-35 resets, so reuse was removed.) The
    only addition over the original is a transient-reset retry with backoff."""
    if retries is None:
        retries = _x_attempts()
    last = None
    for i in range(max(1, retries)):
        try:
            c = TwitterClient(auth_token=token, proxy=proxy)
            c.ensure_ct0()                          # real warmup GET to x.com, like the old code
            return c
        except Exception as e:
            last = e
            if not _is_transient(e):
                raise
            if i < retries - 1:
                time.sleep(0.8 * (i + 1))           # 0.8s, 1.6s, 2.4s backoff
    print(f"[X]: client init gave up after {retries} tries — {last}")
    raise last if last else RuntimeError("could not init X client")


def _fetch_search(token, proxy, raw_query, count):
    """Advanced-search stream (variant 2). X currently gates SearchTimeline
    behind extra anti-bot checks, so this often 404s — we degrade gracefully."""
    try:
        reader = TwitterReader(_new_client(token, proxy))
        return _x_retry(reader.search, raw_query, count=count, product="Top", skip_retweets=True)
    except Exception as e:
        print(f"[X]: search stream unavailable ({str(e)[:80]})")
        return []


def _fetch_accounts(token, proxy, accounts, per_account, days, min_faves):
    """Reference-accounts stream (variant 1) via UserTweets. Works today."""
    out = []
    try:
        reader = TwitterReader(_new_client(token, proxy))
    except Exception as e:
        print(f"[X]: accounts stream client failed ({str(e)[:80]})")
        return out
    cutoff = days * 86400
    for handle in accounts:
        try:
            tweets = _x_retry(reader.get_user_tweets, screen_name=handle,
                              count=per_account, skip_retweets=True)
        except Exception as e:
            print(f"[X]: @{handle} skipped ({str(e)[:60]})")
            continue
        time.sleep(0.4)                              # gentle pacing between accounts
        for t in tweets:
            age = t.get("age_seconds")
            if age is not None and age > cutoff:
                continue
            if (t.get("likes") or 0) < min_faves:
                continue
            out.append(t)
    return out


# ── tweet quality / dedupe ───────────────────────────────────────────────────
_URL_RE = re.compile(r"https?://\S+")
_WS_RE = re.compile(r"\s+")


def _strip_for_len(text: str) -> str:
    return _WS_RE.sub(" ", _URL_RE.sub("", text or "")).strip()


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", _URL_RE.sub("", (text or "").lower())).strip()


def _is_usable(t: dict) -> bool:
    body = _strip_for_len(t.get("text"))
    if len(body) < 40:                      # too short to carry a structure
        return False
    if body.count("@") >= 4:                # reply pile / mention spam
        return False
    return True


def _dedupe(tweets):
    seen, out = set(), []
    for t in tweets:
        key = _norm(t.get("text"))[:120]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def _slim(t: dict, source: str) -> dict:
    return {
        "text": t.get("text"),
        "author": t.get("author"),
        "likes": t.get("likes"),
        "views": t.get("views"),
        "views_per_hour": t.get("views_per_hour"),
        "url": t.get("url"),
        "source": source,
    }


def fetch_templates(kind=None, *, source=DEFAULT_SOURCE, days=2, min_faves=30,
                    per_query=30, account_days=7, account_min_faves=15,
                    per_account=40, keep=12):
    """Fetch + rank real Polymarket tweets to use as structure references.

    source: 'search' (advanced keyword search only, the default), 'accounts'
        (REF_ACCOUNTS only), or 'both' (run both in parallel and merge). The
        TEMPLATE_SOURCE env var overrides this when set.
    kind: 'trader' | 'event' | None — lightly biases the search keywords.
    Returns a list of slim tweet dicts (best first). Always saves what it got
    to post_data/. Returns [] (never raises) so callers can fall back.
    """
    token, proxy = _load_creds()
    if not token:
        print("[X]: no AUTH_TOKEN found (env or .env) — skipping tweet templates")
        return []

    source = _resolve_source(source)
    run_search = source in ("search", "both")
    run_accounts = source in ("accounts", "both")

    since = _since(days)
    extra = ""
    if kind == "trader":
        extra = " (trader OR whale OR wallet OR profit)"
    elif kind == "event":
        extra = " (odds OR market OR resolve OR volume)"
    search_q = (
        f"Polymarket {SEARCH_KEYWORDS}{extra} "
        f"min_faves:{min_faves} since:{since} lang:en -filter:replies"
    )

    # only spin up the stream(s) the chosen source needs
    results = {"accounts": [], "search": []}
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {}
        if run_accounts:
            futs["accounts"] = ex.submit(_fetch_accounts, token, proxy, REF_ACCOUNTS,
                                         per_account, account_days, account_min_faves)
        if run_search:
            futs["search"] = ex.submit(_fetch_search, token, proxy, search_q, per_query)
        for name, fut in futs.items():
            results[name] = fut.result()

    # merge, drop junk, dedupe
    merged = []
    for src, tweets in results.items():
        for t in tweets:
            if _is_usable(t):
                merged.append(_slim(t, src))
    merged = _dedupe(merged)

    # rank: likes first, then velocity
    merged.sort(key=lambda t: (t.get("likes") or 0, t.get("views_per_hour") or 0), reverse=True)
    top = merged[:keep]

    _save({
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "source": source,
        "since": since,
        "accounts": REF_ACCOUNTS if run_accounts else [],
        "search_query": search_q if run_search else None,
        "counts": {src: len(v) for src, v in results.items()},
        "kept": len(top),
        "templates": top,
    }, prefix="templates")

    print(f"[X]: templates [{source}] — accounts={len(results['accounts'])} "
          f"search={len(results['search'])} -> kept {len(top)}")
    return top


def _save(obj, *, prefix):
    try:
        POST_DATA.mkdir(exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = POST_DATA / f"{prefix}_{ts}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        return path
    except Exception as e:
        print(f"[X]: could not save {prefix}: {e}")
        return None


# manual run: python tweet_sources.py [trader|event] [search|accounts|both]
if __name__ == "__main__":
    import sys
    k = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in ("trader", "event") else None
    src = next((a for a in sys.argv[1:] if a in _VALID_SOURCES), DEFAULT_SOURCE)
    t0 = time.time()
    tpl = fetch_templates(kind=k, source=src)
    print(f"\n{len(tpl)} templates in {time.time()-t0:.1f}s\n")
    for i, t in enumerate(tpl, 1):
        print(f"--- {i}. @{t['author']}  likes={t['likes']} views={t['views']}")
        print(t["text"])
        print()
