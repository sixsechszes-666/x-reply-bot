"""Twitter — единый фасад поверх TwitterClient + TwitterReader + TwitterWriter.

Цель: за одну строку получить готовый объект, через который доступны и чтение
(`.read`), и действия (`.write`), и информация о собственном аккаунте (`.me`).

    from xclient import Twitter
    x = Twitter.from_env()              # подхватит AUTH_TOKEN из env или .env
    print(x.me["screen_name"])          # кто залогинен
    tweets = x.read.search("solana", count=20)
    x.write.like(tweets[0]["id"])
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import unquote

from .client import TwitterClient
from .reader import TwitterReader
from .writer import TwitterWriter
from .telemetry import Telemetry
from .pacer import ActionPacer


# .env-файлы, которые пробуем (по приоритету), если токен не передан и не в env.
_ENV_CANDIDATES = [
    Path.cwd() / ".env",
    Path(__file__).resolve().parent.parent / ".env",
    Path(__file__).resolve().parent.parent / "req_example" / ".env",
]


def _read_env_file(path: Path) -> dict:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return out


def load_creds() -> tuple[str, str | None]:
    """(auth_token, proxy). env (AUTH_TOKEN/PROXY) > .env-файлы."""
    token = (os.getenv("AUTH_TOKEN") or "").strip()
    proxy = (os.getenv("PROXY") or "").strip() or None
    if token:
        return token, proxy
    for path in _ENV_CANDIDATES:
        if path.exists():
            vals = _read_env_file(path)
            token = (vals.get("AUTH_TOKEN") or "").strip()
            if token:
                return token, (vals.get("PROXY") or "").strip() or None
    return "", proxy


class Twitter:
    """Высокоуровневый фасад. Держит client/reader/writer и кэширует identity."""

    def __init__(
        self, client: TwitterClient, *, cache_path: Path | None = None, pacer=None,
    ) -> None:
        self.client = client
        self.read = TwitterReader(client)
        self.write = TwitterWriter(client, pacer=pacer)
        self.telemetry = Telemetry(client)
        self.pacer = pacer
        self._cache_path = cache_path
        self._me: dict | None = None

    # ---- конструкторы ----

    @staticmethod
    def _resolve_cache(auth_token: str, cache) -> Path | None:
        """cache: False -> нет; True -> ~/.xclient/<token8>.json; str/Path -> он."""
        if not cache:
            return None
        if cache is True:
            h = hashlib.sha1(auth_token.encode()).hexdigest()[:8]
            return Path.home() / ".xclient" / f"{h}.json"
        return Path(cache)

    @classmethod
    def from_token(
        cls, auth_token: str, *, proxy: str | None = None, cache=False,
        safe_mode=False, pacer=None, **client_kwargs
    ) -> "Twitter":
        """cache=True кэширует куки/ct0 в ~/.xclient/<token8>.json (быстрый старт,
        меньше логин-запросов). safe_mode=True включает ActionPacer (джиттер-паузы
        + суточные лимиты на действия; состояние в ~/.xclient/pacer_<token8>.json).
        Можно передать свой pacer."""
        client = TwitterClient(auth_token=auth_token, proxy=proxy, **client_kwargs)
        cache_path = cls._resolve_cache(auth_token, cache)
        if cache_path:
            client.load_session(cache_path)
        client.ensure_ct0()
        if cache_path:
            client.save_session(cache_path)
        if pacer is None and safe_mode:
            h = hashlib.sha1(auth_token.encode()).hexdigest()[:8]
            pacer = ActionPacer(state_file=Path.home() / ".xclient" / f"pacer_{h}.json")
        return cls(client, cache_path=cache_path, pacer=pacer)

    @classmethod
    def from_env(cls, *, cache=False, safe_mode=False, pacer=None, **client_kwargs) -> "Twitter":
        """Собрать из AUTH_TOKEN/PROXY в окружении или .env-файле."""
        token, proxy = load_creds()
        if not token:
            raise RuntimeError(
                "AUTH_TOKEN не найден (ни в env, ни в .env). "
                "Положи AUTH_TOKEN=... в .env или передай Twitter.from_token(token)."
            )
        return cls.from_token(
            token, proxy=proxy, cache=cache, safe_mode=safe_mode, pacer=pacer,
            **client_kwargs,
        )

    def save_session(self) -> None:
        """Сохранить текущую сессию в кэш (если он включён)."""
        if self._cache_path:
            self.client.save_session(self._cache_path)

    # ---- identity ----

    @property
    def my_id(self) -> str | None:
        """Числовой user_id залогиненного аккаунта (из cookie twid)."""
        twid = self.client.session.cookies.get("twid")
        if not twid:
            self.client.ensure_ct0()
            twid = self.client.session.cookies.get("twid")
        if not twid:
            return None
        return unquote(twid).split("u=")[-1] or None

    @property
    def me(self) -> dict | None:
        """Профиль залогиненного аккаунта (кэшируется)."""
        if self._me is None:
            uid = self.my_id
            if uid:
                self._me = self.read.get_user_by_id(uid)
        return self._me

    def whoami(self) -> dict | None:
        """Принудительно перечитать собственный профиль."""
        self._me = None
        return self.me

    def __repr__(self) -> str:
        who = (self._me or {}).get("screen_name")
        return f"<Twitter @{who}>" if who else "<Twitter (identity not loaded)>"
