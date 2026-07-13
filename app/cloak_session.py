"""CloakSession — a PERSISTENT stealth-browser session (ported from the user's
twitter_aio `curl_twi/cloak_writer.py`). The browser opens ONCE and stays open
for the whole campaign; every action (reply / like / follow / unfollow / quote)
reuses the same page — no relaunch per action.

Logged in by planting the account's auth_token cookie into a persistent profile
(cookies are kept on disk per account, so later runs are instant + warm). Uses
Twitter's stable data-testid selectors.

This is the "ui" backend's engine. Open as a context manager:
    with CloakSession(token, proxy, label="test") as s:
        s.reply(url, text); s.follow("@handle")
"""
from __future__ import annotations

import os
import random
import time
from pathlib import Path

from cloakbrowser import launch_persistent_context

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.getenv("CLOAK_PROFILES", os.path.join(HERE, "profiles"))


def _jitter(lo: float = 1.5, hi: float = 4.0) -> None:
    time.sleep(random.uniform(lo, hi))


class CloakSession:
    def __init__(self, auth_token: str, proxy: str | None = None, *,
                 label: str = "default", headless: bool | None = None,
                 humanize: bool = True) -> None:
        self.auth_token = (auth_token or "").strip()
        self.proxy = (proxy or "").strip() or None
        self.label = label or "default"
        self.profile_dir = str(Path(PROFILES_DIR, self.label).resolve())
        # headful by default so the user can watch (matches twitter_aio);
        # set CLOAK_HEADLESS=1 to run hidden.
        if headless is None:
            headless = (os.getenv("CLOAK_HEADLESS", "").strip() in ("1", "true", "yes"))
        self.headless = headless
        self.humanize = humanize
        self.ctx = None
        self.page = None

    # ── lifecycle ────────────────────────────────────────────────────────────
    def __enter__(self):
        return self.open()

    def open(self):
        if self.ctx is not None:
            return self
        Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
        kwargs = {"headless": self.headless, "humanize": self.humanize}
        if self.proxy:
            kwargs["proxy"] = self.proxy
        geoip = bool((os.getenv("X_GEOIP") or "").strip())
        kwargs["geoip"] = geoip
        try:
            self.ctx = launch_persistent_context(self.profile_dir, **kwargs)
        except TypeError:
            kwargs.pop("geoip", None)            # older cloakbrowser w/o geoip kw
            self.ctx = launch_persistent_context(self.profile_dir, **kwargs)
        self._seed_auth_cookie()
        self.page = self.ctx.new_page()
        return self

    def _seed_auth_cookie(self) -> None:
        if not self.auth_token:
            return
        cookie = {"name": "auth_token", "value": self.auth_token, "path": "/",
                  "secure": True, "httpOnly": True, "sameSite": "Lax"}
        try:
            self.ctx.add_cookies([{**cookie, "domain": ".x.com"},
                                  {**cookie, "domain": ".twitter.com"}])
        except Exception:
            pass

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        try:
            if self.ctx is not None:
                self.ctx.close()
        except Exception:
            pass
        finally:
            self.ctx = None
            self.page = None

    # ── low level ────────────────────────────────────────────────────────────
    def _goto_tweet(self, tweet_url: str) -> None:
        self.page.goto(tweet_url, wait_until="domcontentloaded", timeout=45_000)
        try:
            self.page.locator("article[data-testid='tweet']").first.wait_for(timeout=15_000)
        except Exception:
            pass
        _jitter(2.0, 5.0)

    def _click_first(self, *testids: str, timeout: int = 8_000) -> str:
        for t in testids:
            loc = self.page.locator(f"[data-testid='{t}']").first
            try:
                if loc.count() > 0:
                    loc.click(timeout=timeout)
                    return t
            except Exception:
                continue
        raise RuntimeError(f"none of testids found: {testids}")

    def _type_human(self, selector: str, text: str) -> None:
        ta = self.page.locator(selector).first
        ta.click()
        _jitter(0.3, 0.8)
        ta.type(text, delay=random.randint(40, 130))

    # ── engagement actions ───────────────────────────────────────────────────
    def like(self, tweet_url: str) -> None:
        self._goto_tweet(tweet_url)
        self._click_first("like")
        _jitter()

    def bookmark(self, tweet_url: str) -> None:
        self._goto_tweet(tweet_url)
        self._click_first("bookmark")
        _jitter()

    def retweet(self, tweet_url: str) -> None:
        self._goto_tweet(tweet_url)
        self._click_first("retweet")
        _jitter(0.5, 1.5)
        self._click_first("retweetConfirm")
        _jitter()

    def reply(self, tweet_url: str, text: str) -> None:
        self._goto_tweet(tweet_url)
        self.reply_here(text)

    def reply_here(self, text: str) -> None:
        """Reply on the ALREADY-OPEN tweet page (no navigation) — used by the
        per-post lists flow so each post is opened exactly once."""
        self._click_first("reply")
        _jitter(1.0, 2.5)
        self._type_human("[data-testid='tweetTextarea_0']", text)
        _jitter(0.8, 2.5)
        self._click_first("tweetButton", "tweetButtonInline")
        _jitter(2.0, 4.0)

    def like_here(self) -> None:
        """Like the currently-open tweet (no navigation). No-op if already liked."""
        try:
            self._click_first("like", timeout=4_000)
        except Exception:
            pass
        _jitter()

    def quote(self, tweet_url: str, text: str) -> None:
        self._goto_tweet(tweet_url)
        self._click_first("retweet")
        _jitter(0.5, 1.5)
        self.page.locator("[role='menuitem']").filter(has_text="Quote").first.click(timeout=5_000)
        _jitter(1.0, 2.0)
        self._type_human("[data-testid='tweetTextarea_0']", text)
        _jitter(0.8, 2.5)
        self._click_first("tweetButton", "tweetButtonInline")
        _jitter(2.0, 4.0)

    # ── relationship actions ─────────────────────────────────────────────────
    def _goto_profile(self, handle: str) -> None:
        handle = handle.lstrip("@")
        self.page.goto(f"https://x.com/{handle}", wait_until="domcontentloaded", timeout=45_000)
        try:
            self.page.locator("[data-testid='primaryColumn']").first.wait_for(timeout=20_000)
        except Exception:
            pass
        _jitter(1.5, 3.0)

    def _already_following(self) -> bool:
        try:
            return self.page.locator("[data-testid$='-unfollow']").first.count() > 0
        except Exception:
            return False

    def follow(self, handle: str) -> bool:
        """Returns True if followed (or already following)."""
        self._goto_profile(handle)
        if self._already_following():
            return True
        # primary follow button: data-testid ends with "-follow"
        loc = self.page.locator("[data-testid$='-follow']").first
        if loc.count() == 0:
            loc = self.page.locator("[aria-label^='Follow @']").first
        loc.click(timeout=12_000)
        _jitter(1.2, 2.5)
        return self._already_following()

    def unfollow(self, handle: str) -> bool:
        """Returns True if unfollowed (or already not following)."""
        self._goto_profile(handle)
        if not self._already_following():
            return True
        loc = self.page.locator("[data-testid$='-unfollow']").first
        if loc.count() == 0:
            loc = self.page.locator("[aria-label^='Following @']").first
        loc.click(timeout=12_000)
        _jitter(0.5, 1.2)
        # confirm sheet
        try:
            self._click_first("confirmationSheetConfirm", timeout=5_000)
        except Exception:
            pass
        _jitter(1.0, 2.0)
        return not self._already_following()

    # ── smooth human scroll (ported 1:1 from twitter_aio HumanBehavior) ───────
    def _animate_scroll(self, amount: int, duration_ms: int) -> None:
        """Eased, per-frame scroll animated IN the browser (requestAnimationFrame +
        easeInOutQuad) so the motion is genuinely smooth, not stepped."""
        try:
            self.page.evaluate(
                "([dist, dur]) => { const startY = window.pageYOffset || "
                "document.documentElement.scrollTop || 0; const t0 = performance.now(); "
                "const ease = t => t < 0.5 ? 2*t*t : 1 - Math.pow(-2*t+2,2)/2; "
                "function step(now){ const p = Math.min(1,(now-t0)/dur); "
                "window.scrollTo(0, startY + dist*ease(p)); if(p<1) requestAnimationFrame(step);} "
                "requestAnimationFrame(step); }", [amount, duration_ms])
        except Exception:
            pass
        time.sleep(duration_ms / 1000.0 + random.uniform(0.02, 0.12))

    def smooth_scroll(self, total: int | None = None, direction: int = 1) -> None:
        """Buttery eased scroll split into a few varied segments, with occasional
        pauses and a small re-read scroll-back — human but visually smooth."""
        if total is None:
            total = random.randint(500, 950)
        remaining, scrolled = total, 0
        segments = random.randint(2, 4)
        for i in range(segments):
            seg = remaining if i == segments - 1 else (
                random.randint(int(remaining * 0.3), int(remaining * 0.6)) or remaining)
            remaining -= seg
            if direction == 1 and i > 0 and random.random() < 0.18:    # re-read upward
                back = random.randint(40, 110)
                self._animate_scroll(-back, random.randint(180, 320))
                time.sleep(random.uniform(0.12, 0.4)); scrolled -= back
            dur = int(max(220, min(900, seg / random.uniform(0.55, 0.95))))
            self._animate_scroll(seg * direction, dur)
            scrolled += seg * direction
            time.sleep(random.uniform(0.3, 1.1) if random.random() < 0.22
                       else random.uniform(0.05, 0.25))
            if abs(scrolled) >= total:
                break

    # ── browser reader (ported from twitter_aio core/twitter_client.py) ───────
    def list_tweets(self, list_id: str, max_results: int = 8) -> list[str]:
        """Open an X List and return up to N tweet URLs (top of the list timeline),
        scrolling smoothly to load more. Skips replies/quotes/media sub-links."""
        list_id = str(list_id).strip().rstrip("/").split("/")[-1]
        url = f"https://x.com/i/lists/{list_id}"
        self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        try:
            self.page.locator("article[data-testid='tweet']").first.wait_for(timeout=20_000)
        except Exception:
            pass
        _jitter(2.0, 4.0)
        urls: list[str] = []
        seen: set[str] = set()
        for _ in range(10):
            found = self.page.evaluate(r"""
                () => {
                  const ignore = ['/analytics','/retweets','/quotes','/likes','/photo/','/video/'];
                  const out = [];
                  document.querySelectorAll('article[data-testid="tweet"]').forEach(tw => {
                    const txt = tw.innerText || '';
                    if (txt.includes('Replying to') || txt.includes('В ответ')) return;
                    for (const a of tw.querySelectorAll('a')) {
                      const href = a.getAttribute('href') || '';
                      if (!href.includes('/status/')) continue;
                      if (ignore.some(ik => href.toLowerCase().includes(ik))) continue;
                      const clean = href.split('?')[0].split('/photo/')[0].split('/video/')[0];
                      const id = clean.split('/').pop();
                      if (/^\d+$/.test(id)) {
                        out.push(clean.startsWith('/') ? 'https://x.com'+clean : clean);
                        break;
                      }
                    }
                  });
                  return out;
                }""") or []
            for u in found:
                if u not in seen:
                    seen.add(u); urls.append(u)
            if len(urls) >= max_results:
                break
            self.smooth_scroll()
        return urls[:max_results]

    def read_tweet(self, tweet_url: str, max_replies: int = 5) -> dict:
        """Open a tweet, parse its text/author/images AND scrape up to N replies
        (used as conversation context). Returns a candidate dict ready for filters."""
        self._goto_tweet(tweet_url)
        meta = self.page.evaluate(r"""
            () => {
              const textEl = document.querySelector('[data-testid="tweetText"]');
              const text = textEl ? textEl.innerText : '';
              let author = '';
              const un = document.querySelector('[data-testid="User-Name"]');
              if (un) for (const s of un.querySelectorAll('span')) {
                if ((s.textContent||'').startsWith('@')) { author = s.textContent; break; }
              }
              const images = [];
              document.querySelectorAll('[data-testid="tweetPhoto"] img').forEach(img => {
                const src = img.getAttribute('src') || '';
                if (src.includes('pbs.twimg.com/media'))
                  images.push(src.split('&name=')[0] + '&name=large');
              });
              return { text, author, images };
            }""") or {}
        replies = self._scrape_replies(max_replies)
        tid = tweet_url.rstrip("/").split("/")[-1]
        return {
            "id": tid, "url": tweet_url,
            "text": (meta.get("text") or "").strip(),
            "author": (meta.get("author") or "").lstrip("@"),
            "images": meta.get("images") or [],
            "replies": replies,
        }

    def _scrape_replies(self, max_replies: int = 5) -> list[dict]:
        """Scrape the replies under the currently open tweet (articles after the
        first one). Returns [{author, text}]."""
        try:
            self._animate_scroll(400, 350)
            _jitter(0.8, 1.6)
            raw = self.page.evaluate(r"""
                (LIMIT) => {
                  const arts = document.querySelectorAll('article[data-testid="tweet"]');
                  const out = [];
                  for (let i = 1; i < arts.length; i++) {
                    try {
                      const a = arts[i].querySelector('[data-testid="User-Name"]');
                      const t = arts[i].querySelector('[data-testid="tweetText"]');
                      const raw = a ? a.innerText : 'unknown';
                      const author = raw.includes('\n') ? raw.substring(0, raw.indexOf('\n')) : raw;
                      const text = t ? t.innerText : '';
                      if (text) out.push({ author, text });
                      if (out.length >= LIMIT) break;
                    } catch(e) {}
                  }
                  return out;
                }""", max_replies) or []
            return [{"author": r.get("author") or "unknown", "text": r.get("text") or ""}
                    for r in raw]
        except Exception:
            return []

    # ── people discovery in the UI (follow targets) ──────────────────────────
    def collect_user_cells(self) -> list[dict]:
        """Scrape the rendered people list (followers / verified_followers page) in
        the MAIN column only. Returns dicts:
        {handle, verified, can_follow, following, follows_me, follow_testid}."""
        try:
            return self.page.evaluate(r"""
                () => {
                  const root = document.querySelector('[data-testid="primaryColumn"]') || document;
                  const excluded = new Set();
                  const HEADS = ['who to follow','кого читать','you might like',
                                 'вам может понравиться','suggested for you'];
                  root.querySelectorAll('h2,[role="heading"]').forEach(h => {
                    const t = (h.textContent||'').trim().toLowerCase();
                    if (!HEADS.some(x => t.includes(x))) return;
                    let box = h.parentElement;
                    for (let i=0; i<8 && box; i++) {
                      const inside = box.querySelectorAll('[data-testid="UserCell"]');
                      if (inside.length >= 1 && inside.length <= 5) {
                        inside.forEach(uc => excluded.add(uc)); break;
                      }
                      box = box.parentElement;
                    }
                  });
                  const out = [];
                  root.querySelectorAll('[data-testid="UserCell"]').forEach(c => {
                    if (c.closest('[data-testid="sidebarColumn"]')) return;
                    if (excluded.has(c)) return;
                    const link = c.querySelector('a[href^="/"]');
                    let handle = link ? link.getAttribute('href').split('?')[0].replace(/^\//,'') : '';
                    if (!handle || handle.indexOf('/') !== -1) return;
                    const verified = !!c.querySelector('svg[data-testid="icon-verified"]');
                    const followBtn = c.querySelector('[data-testid$="-follow"]');
                    const unfollowBtn = c.querySelector('[data-testid$="-unfollow"]');
                    let followsMe = !!c.querySelector('[data-testid="userFollowIndicator"]');
                    if (!followsMe) {
                      const t = (c.innerText || '');
                      followsMe = t.includes('Follows you') || t.includes('Читает вас');
                    }
                    out.push({ handle, verified, can_follow: !!followBtn,
                               following: !!unfollowBtn, follows_me: followsMe,
                               follow_testid: followBtn ? followBtn.getAttribute('data-testid') : '' });
                  });
                  return out;
                }""") or []
        except Exception:
            return []

    def people_from(self, url: str, want: int = 20, max_scrolls: int = 10,
                    predicate=None) -> list[dict]:
        """Open a followers/verified-followers page and scroll-collect user cells
        until we have `want` that pass `predicate` (or run out of scrolls). With a
        verified-only predicate this keeps scrolling the (infinite) followers tab
        until it finds `want` verified accounts."""
        self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        try:
            self.page.locator("[data-testid='primaryColumn']").first.wait_for(timeout=20_000)
        except Exception:
            pass
        _jitter(1.5, 3.0)
        by_handle: dict[str, dict] = {}
        seen_any: set[str] = set()
        stagnant = 0
        for _ in range(max_scrolls):
            new_any = 0
            for u in self.collect_user_cells():
                h = u.get("handle")
                if not h:
                    continue
                if h not in seen_any:
                    seen_any.add(h); new_any += 1
                if h not in by_handle and (predicate is None or predicate(u)):
                    by_handle[h] = u
            if len(by_handle) >= want:
                break
            # bail only when the page stops loading ANY new cells (end of the list) —
            # keep scrolling past unverified people to find verified ones deeper.
            stagnant = stagnant + 1 if new_any == 0 else 0
            if stagnant >= 4:
                break
            self.smooth_scroll()
        return list(by_handle.values())[:want]

    def follow_by_testid(self, follow_testid: str) -> bool:
        """Click a specific Follow button by its data-testid (from collect_user_cells),
        so we follow people straight from a list without leaving the page."""
        if not follow_testid:
            return False
        try:
            loc = self.page.locator(f"[data-testid='{follow_testid}']").first
            if loc.count() == 0:
                return False
            loc.click(timeout=8_000)
            _jitter(1.0, 2.0)
            return True
        except Exception:
            return False
