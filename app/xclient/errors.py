"""Типизированные ошибки xclient.

Позволяют скрипту программно реагировать: токен умер -> сменить аккаунт,
rate limit -> подождать, бан -> вывести из пула и т.п. Вместо голого
RuntimeError(text).
"""

from __future__ import annotations


class TwitterError(RuntimeError):
    """База. Несёт http-статус, код ошибки X и кусок тела ответа."""

    def __init__(self, message: str, *, status: int | None = None,
                 code: int | None = None, response=None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.response = response


class RateLimited(TwitterError):
    """429. reset — epoch-секунды сброса окна (если отдан в заголовке)."""

    def __init__(self, message="rate limited", *, reset: int | None = None, **kw) -> None:
        super().__init__(message, **kw)
        self.reset = reset


class Unauthorized(TwitterError):
    """401 / мёртвый или протухший auth_token (X code 32/89)."""


class Suspended(TwitterError):
    """Аккаунт заблокирован/ограничен (X code 64) или временно залочен (326)."""


class Forbidden(TwitterError):
    """403, не подпадающее под Suspended (напр. read-only, action blocked)."""


class NotFound(TwitterError):
    """404 (X code 34) — нет такого ресурса/протух query_id."""


# X error-коды, по которым однозначно ясно «токен/аккаунт не годен».
_DEAD_TOKEN_CODES = {32, 89, 99}
_SUSPENDED_CODES = {64, 141, 326}


def _extract(resp) -> tuple[int | None, str]:
    """(первый X-код ошибки, сообщение) из json-тела, если есть."""
    try:
        j = resp.json()
    except Exception:
        return None, (getattr(resp, "text", "") or "")[:300]
    errs = j.get("errors") if isinstance(j, dict) else None
    if isinstance(errs, list) and errs:
        e0 = errs[0]
        if isinstance(e0, dict):
            return e0.get("code"), str(e0.get("message") or errs)
        return None, str(errs)
    return None, (getattr(resp, "text", "") or "")[:300]


def raise_for_status(resp, op: str | None = None) -> None:
    """Бросить типизированную ошибку, если HTTP-статус >= 400. Иначе ничего."""
    status = resp.status_code
    if status < 400:
        return
    code, msg = _extract(resp)
    prefix = f"{op}: " if op else ""
    kw = {"status": status, "code": code, "response": resp}

    if status == 429:
        reset = resp.headers.get("x-rate-limit-reset")
        try:
            reset = int(reset) if reset else None
        except ValueError:
            reset = None
        raise RateLimited(f"{prefix}rate limited (reset={reset})", reset=reset, **kw)
    if status == 401 or code in _DEAD_TOKEN_CODES:
        raise Unauthorized(f"{prefix}unauthorized (code={code}): {msg}", **kw)
    if code in _SUSPENDED_CODES:
        raise Suspended(f"{prefix}account restricted (code={code}): {msg}", **kw)
    if status == 403:
        raise Forbidden(f"{prefix}forbidden (code={code}): {msg}", **kw)
    if status == 404:
        raise NotFound(f"{prefix}not found (code={code}): {msg}", **kw)
    raise TwitterError(f"{prefix}HTTP {status} (code={code}): {msg}", **kw)


def raise_for_graphql(data: dict, op: str | None = None, resp=None) -> None:
    """Бросить, если GraphQL-ответ (HTTP 200) содержит errors[]."""
    errs = data.get("errors") if isinstance(data, dict) else None
    if not errs:
        return
    e0 = errs[0] if isinstance(errs, list) and errs else {}
    code = e0.get("code") if isinstance(e0, dict) else None
    msg = e0.get("message") if isinstance(e0, dict) else str(errs)
    prefix = f"{op}: " if op else ""
    kw = {"status": getattr(resp, "status_code", None), "code": code, "response": resp}
    if code in _SUSPENDED_CODES:
        raise Suspended(f"{prefix}{msg}", **kw)
    if code in _DEAD_TOKEN_CODES:
        raise Unauthorized(f"{prefix}{msg}", **kw)
    raise TwitterError(f"{prefix}{op or 'graphql'} errors: {errs}", **kw)
