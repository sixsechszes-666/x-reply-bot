"""Telemetry — эмуляция клиентских «scribe» событий x.com (jot/client_event).

Реальный веб-клиент постоянно шлёт пачки client_event-логов: показы твитов
(impressions), открытия твита, заходы в профиль, просмотры видео. Аккаунт,
который шлёт только мутации и ноль телеметрии, выглядит роботом — эти события
делают паттерн активности правдоподобнее.

ВАЖНО / ЧЕСТНО:
  * Польза для «здоровья» аккаунта правдоподобна, но НЕ доказана и не гарантирована.
  * Кривая/несогласованная телеметрия может НАВРЕДИТЬ (события о том, чего ты не
    делал; будущие таймстемпы; неверный namespace — сами по себе сигнал бота).
  * Поэтому привязывай события к РЕАЛЬНЫМ действиям: шли impressions для твитов,
    которые ты и правда получил через search/get_home_timeline/get_tweet.

Эндпоинт jot/client_event.json требует x-client-transaction-id (без него 404) —
этот модуль добавляет его сам. Эндпоинт отвечает пустым телом со статусом 200.
"""

from __future__ import annotations

import json
import time
from urllib.parse import urlparse, quote

from .client import TwitterClient
from . import transaction


JOT = "https://x.com/i/api/1.1/jot/client_event.json"
PREROLLS = "https://x.com/i/api/1.1/videoads/v2/prerolls.json"
BADGE = "https://x.com/i/api/2/badge_count/badge_count.json?supports_ntab_urt=1&include_xchat_count=1"
FLEETLINE = "https://x.com/i/api/fleets/v1/fleetline?only_spaces=true"
CLIENT_APP_ID = "3033300"  # web client
ITEM_TWEET = 0
ITEM_USER = 3


def _ms() -> int:
    return int(time.time() * 1000)


class Telemetry:
    """Слой client_event-телеметрии поверх TwitterClient."""

    def __init__(self, client: TwitterClient) -> None:
        self.client = client
        self._seq = 0
        self._gen = None

    # ---- низкоуровневое ----

    def _txid(self) -> str:
        if self._gen is None:
            self._gen = transaction.get_generator(self.client.session, self.client.impersonate)
        return self._gen.generate("POST", urlparse(JOT).path)

    def event(self, namespace: dict, items: list | None = None, **extra) -> dict:
        """Собрать одно client_event. namespace: {page, section, component,
        element, action, client}. items: список сущностей (твиты/юзеры)."""
        self._seq += 1
        ev = {
            "_category_": "client_event",
            "format_version": 2,
            "triggered_on": _ms(),
            "items": items or [],
            "event_namespace": {"client": "m5", **namespace},
            "client_event_sequence_start_timestamp": _ms() - 500,
            "client_event_sequence_number": self._seq,
            "client_app_id": CLIENT_APP_ID,
        }
        ev.update(extra)
        return ev

    def scribe(self, events: list[dict]) -> bool:
        """Отправить список client_event в jot/client_event.json. 200 = принято."""
        if not events:
            return True
        body = "debug=true&log=" + quote(json.dumps(events, separators=(",", ":")))
        resp = self.client.request(
            "POST", JOT, data=body, referer="https://x.com/home",
            extra_headers={"x-client-transaction-id": self._txid()},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"scribe {resp.status_code}: {resp.text[:200]}")
        return True

    # ---- высокоуровневые helpers (привязка к реальным сущностям) ----

    @staticmethod
    def _tweet_item(tw, position: int | None = None) -> dict:
        """tw — tweet dict (из reader) или строковый id."""
        if isinstance(tw, dict):
            item = {"item_type": ITEM_TWEET, "id": str(tw["id"])}
            if tw.get("author_id"):
                item["author_id"] = str(tw["author_id"])
        else:
            item = {"item_type": ITEM_TWEET, "id": str(tw)}
        if position is not None:
            item["position"] = position
        return item

    def impressions(
        self, tweets: list, *, page: str = "home", section: str = "home",
        component: str = "stream",
    ) -> bool:
        """Залогировать показы твитов, которые ты реально получил (одним батчем).
        tweets — список tweet-dict'ов или id."""
        items = [self._tweet_item(tw, i) for i, tw in enumerate(tweets)]
        if not items:
            return True
        ev = self.event(
            {"page": page, "section": section, "component": component,
             "element": "tweet", "action": "impression"},
            items=items,
        )
        return self.scribe([ev])

    def open_tweet(self, tweet, *, page: str = "home") -> bool:
        """Открытие твита (переход в детальный вид)."""
        ev = self.event(
            {"page": page, "section": "tweet", "component": "tweet",
             "element": "tweet", "action": "open"},
            items=[self._tweet_item(tweet)],
        )
        return self.scribe([ev])

    def profile_visit(self, user_id: str) -> bool:
        """Заход в профиль пользователя."""
        ev = self.event(
            {"page": "profile", "section": "profile", "component": "user",
             "element": "user", "action": "profile_click"},
            items=[{"item_type": ITEM_USER, "id": str(user_id)}],
        )
        return self.scribe([ev])

    # ---- фоновые поллинги (как открытая вкладка в простое) ----

    def badge_count(self) -> dict:
        """Опросить счётчики непрочитанного (клиент дёргает периодически)."""
        r = self.client.get(BADGE, referer="https://x.com/home")
        return r.json() if r.status_code < 400 else {}

    def fleetline(self) -> dict:
        """Опросить fleetline (живые Spaces). Возвращает refresh_delay_secs и threads."""
        r = self.client.get(FLEETLINE, referer="https://x.com/home")
        return r.json() if r.status_code < 400 else {}

    def heartbeat(self) -> dict:
        """Один «тик» фоновой активности открытой вкладки: опрос непрочитанного +
        fleetline. Дёргай раз в ~30 сек в простое, чтобы сессия выглядела живой."""
        return {"badge": self.badge_count(), "fleetline": self.fleetline()}

    def video_preroll(
        self, tweet_ids: list, *, display_location: str = "TIMELINE_HOME"
    ) -> int:
        """Проверка пре-ролл рекламы для видео-твита (как плеер перед стартом).

        Браузер обычно батчит сюда все видимые видео-твиты; нередко уходит через
        service worker (202 CachedForSync). Формат: единственное form-поле
        `tweets`, значение которого — весь JSON-объект целиком. Возвращает HTTP-
        статус (не падает). tweet_ids — id видео-твитов, что ты реально видел.
        """
        ids = [str(t["id"] if isinstance(t, dict) else t) for t in tweet_ids]
        if not ids:
            return 0
        payload = {
            "tweets": [{"tweet_id": i} for i in ids],
            "display_location": display_location,
        }
        body = {"tweets": json.dumps(payload, separators=(",", ":"))}
        resp = self.client.request(
            "POST", PREROLLS, data=body, referer="https://x.com/home",
            extra_headers={"x-client-transaction-id": self._txid()},
        )
        return resp.status_code
