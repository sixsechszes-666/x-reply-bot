"""Action backends — the bot can ACT on X two ways, user's choice:

  • "api"   — curl-cffi GraphQL via xclient (fast, no browser). The writer token.
  • "cloak" — a real stealth CloakBrowser session (x_actor.js) that clicks like a
              human, logged in by the account's auth_token cookie.

Both expose the same interface: reply(tweet, text), follow(user), like(tweet).
"""
from __future__ import annotations

import json
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
X_ACTOR_JS = os.path.join(HERE, "x_actor.js")
NODE_BIN = os.getenv("NODE_BIN", "node")


class ApiActor:
    """curl-cffi API backend (xclient writer on the posting token)."""
    name = "api"

    def __init__(self, post_label: str | None = None):
        from engine import build_writer
        self.writer = build_writer(post_label)

    def reply(self, tweet: dict, text: str):
        return self.writer.reply(tweet["id"], text)

    def like(self, tweet: dict):
        return self.writer.like(tweet["id"])

    def follow(self, user: dict):
        return self.writer.follow(user["id"])

    def unfollow(self, user: dict):
        return self.writer.unfollow(user["id"])

    def close(self):
        pass


class CloakActor:
    """CloakBrowser backend — a PERSISTENT stealth-browser session (cloak_session
    .CloakSession, ported from twitter_aio's CloakWriter). The browser opens ONCE
    on the first action and is reused for every reply/like/follow/unfollow until
    .close() — no relaunch per action. Logged in via the posting account's
    auth_token cookie (+ shared proxy), profile kept on disk per account label."""
    name = "cloak"

    def __init__(self, post_label: str | None = None, headful: bool = True):
        from tweet_sources import _load_post_creds
        self.token, self.proxy = _load_post_creds(label=post_label)
        if not self.token:
            raise RuntimeError("no posting token for cloak backend")
        self.label = post_label or "default"
        self.headful = headful          # show the browser window vs run hidden
        self._session = None

    def _s(self):
        if self._session is None:
            from cloak_session import CloakSession
            self._session = CloakSession(self.token, self.proxy, label=self.label,
                                         headless=not self.headful).open()
        return self._session

    def reply(self, tweet: dict, text: str):
        self._s().reply(tweet["url"], text)
        return {"ok": True}

    def like(self, tweet: dict):
        self._s().like(tweet["url"])
        return {"ok": True}

    def follow(self, user: dict):
        ok = self._s().follow(user["screen_name"])
        return {"ok": bool(ok)}

    def unfollow(self, user: dict):
        ok = self._s().unfollow(user.get("screen_name") or user.get("handle", ""))
        return {"ok": bool(ok)}

    # ── UI reader passthroughs (browser parsing, used by the cloak find path) ──
    def session(self):
        """The live CloakSession (opens the browser if needed)."""
        return self._s()

    def list_tweets(self, list_id, n=8):
        return self._s().list_tweets(list_id, n)

    def read_tweet(self, url, max_replies=5):
        return self._s().read_tweet(url, max_replies)

    def reply_here(self, text):
        self._s().reply_here(text)
        return {"ok": True}

    def like_here(self):
        self._s().like_here()
        return {"ok": True}

    def people_from(self, url, want=20):
        return self._s().people_from(url, want)

    def follow_by_testid(self, testid):
        return self._s().follow_by_testid(testid)

    def close(self):
        if self._session is not None:
            self._session.close()
            self._session = None


def get_actor(cfg: dict, post_label: str | None = None):
    actions = cfg.get("actions", {}) or {}
    backend = actions.get("backend", "api").lower()
    if backend == "cloak":
        return CloakActor(post_label, headful=bool(actions.get("headful", True)))
    return ApiActor(post_label)
