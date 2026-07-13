"""AccountPool — пул аккаунтов поверх Twitter-фасада.

Каждый аккаунт = свой auth_token + (опц.) прокси + своя кэш-сессия. Аккаунты
строятся лениво (ensure_ct0 при первом обращении). Менеджер даёт ротацию
(round-robin/random), поиск по хэндлу и автоматически выводит из строя мёртвые/
забаненные токены (через типизированные Unauthorized/Suspended).

    from xclient import AccountPool
    pool = AccountPool.from_file("accounts.txt", cache=True, safe_mode=True)
    for acc in pool.healthy():
        acc.tw.write.like(some_id)
    acc = pool.next()              # round-robin по живым
"""

from __future__ import annotations

import random as _random
from pathlib import Path

from .api import Twitter
from .errors import Unauthorized, Suspended


class Account:
    """Один аккаунт: ленивое построение Twitter, пометка мёртвых."""

    def __init__(self, token: str, proxy: str | None = None, **tw_kwargs) -> None:
        self.token = token
        self.proxy = proxy
        self.tw_kwargs = tw_kwargs
        self._tw: Twitter | None = None
        self.dead = False
        self.error: str | None = None

    @property
    def tw(self) -> Twitter:
        """Лениво построить Twitter. Помечает аккаунт мёртвым на Unauthorized/Suspended."""
        if self._tw is None:
            try:
                self._tw = Twitter.from_token(self.token, proxy=self.proxy, **self.tw_kwargs)
            except (Unauthorized, Suspended) as e:
                self.dead = True
                self.error = type(e).__name__
                raise
        return self._tw

    @property
    def handle(self) -> str | None:
        try:
            return (self.tw.me or {}).get("screen_name")
        except (Unauthorized, Suspended):
            return None

    def check(self) -> bool:
        """Проверить живость реальным authed-запросом (badge_count, который 401-ит
        на мёртвом токене). Помечает dead. True если жив."""
        try:
            self.tw.read.get_badge_count()
            return True
        except (Unauthorized, Suspended) as e:
            self.dead = True
            self.error = type(e).__name__
            return False
        except Exception:
            return True  # сетевые сбои не считаем смертью токена

    def __repr__(self) -> str:
        tag = "dead" if self.dead else (self._tw and "ready" or "lazy")
        return f"<Account {self.token[:8]}… {tag}>"


class AccountPool:
    def __init__(self, accounts: list[Account]) -> None:
        self.accounts = accounts
        self._rr = 0

    # ---- конструкторы ----

    @classmethod
    def from_tokens(cls, tokens, **tw_kwargs) -> "AccountPool":
        """tokens: список 'token' либо (token, proxy). tw_kwargs (cache/safe_mode/
        impersonate...) применяются ко всем."""
        accs = []
        for t in tokens:
            if isinstance(t, (tuple, list)):
                token, proxy = (t + (None,))[:2]
            else:
                token, proxy = t, None
            if token:
                accs.append(Account(token, proxy, **tw_kwargs))
        return cls(accs)

    @classmethod
    def from_file(cls, path, **tw_kwargs) -> "AccountPool":
        """Файл: по строке на аккаунт, '#'=коммент. Формат строки:
        `auth_token` или `auth_token,proxy` (разделитель — запятая или пробел)."""
        tokens = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.replace(",", " ").split()
            tokens.append((parts[0], parts[1] if len(parts) > 1 else None))
        return cls.from_tokens(tokens, **tw_kwargs)

    # ---- доступ / ротация ----

    def __len__(self) -> int:
        return len(self.accounts)

    def __iter__(self):
        return iter(self.accounts)

    def __getitem__(self, i) -> Account:
        return self.accounts[i]

    def healthy(self) -> list[Account]:
        """Аккаунты, не помеченные мёртвыми (без сетевой проверки)."""
        return [a for a in self.accounts if not a.dead]

    def alive(self) -> list[Account]:
        """Аккаунты, прошедшие реальную проверку identity (делает запросы)."""
        return [a for a in self.accounts if a.check()]

    def next(self) -> Account | None:
        """Следующий живой аккаунт по кругу (round-robin)."""
        pool = self.healthy()
        if not pool:
            return None
        acc = pool[self._rr % len(pool)]
        self._rr += 1
        return acc

    def random(self) -> Account | None:
        pool = self.healthy()
        return _random.choice(pool) if pool else None

    def get(self, handle: str) -> Account | None:
        """Найти аккаунт по @screen_name (строит сессии по мере поиска)."""
        h = handle.lstrip("@").lower()
        for a in self.healthy():
            if (a.handle or "").lower() == h:
                return a
        return None

    def map(self, fn, *, skip_dead: bool = True) -> list:
        """Выполнить fn(account) по всем; мёртвые/забаненные пропускаются."""
        out = []
        for a in self.accounts:
            if skip_dead and a.dead:
                continue
            try:
                out.append(fn(a))
            except (Unauthorized, Suspended):
                a.dead = True
        return out

    def __repr__(self) -> str:
        return f"<AccountPool {len(self.healthy())}/{len(self.accounts)} healthy>"
