"""Account profiles managed at runtime (via the Telegram bot / dashboard) —
each profile is {name, token (auth_token), proxy}. Persisted to accounts.json.

These take priority over the static `.env` POST_ACCOUNTS list, so a buyer can add
or drop acting accounts without editing files. Each profile carries its OWN proxy
(falls back to the global PROXY when blank) and maps to its own persistent browser
profile dir (keyed by the token hash) for anti-detect."""
from __future__ import annotations

import json
import os

_DIR = os.path.dirname(os.path.abspath(__file__))
_FILE = os.getenv("ACCOUNTS_FILE", os.path.join(_DIR, "accounts.json"))


def load() -> list[dict]:
    try:
        with open(_FILE, encoding="utf-8") as f:
            data = json.load(f)
        out = []
        for a in (data.get("accounts") or []):
            if a.get("token"):
                out.append({"name": (a.get("name") or "").strip(),
                            "token": (a.get("token") or "").strip(),
                            "proxy": (a.get("proxy") or "").strip()})
        return out
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save(accts: list[dict]) -> None:
    try:
        with open(_FILE, "w", encoding="utf-8") as f:
            json.dump({"accounts": accts}, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def add(name: str, token: str, proxy: str = "") -> str:
    """Add (or replace by name) a profile. Returns the stored name."""
    accts = load()
    name = (name or "").strip() or f"acct{len(accts) + 1}"
    token = (token or "").strip()
    proxy = (proxy or "").strip()
    accts = [a for a in accts if a.get("name") != name]      # replace same name
    accts.append({"name": name, "token": token, "proxy": proxy})
    _save(accts)
    return name


def remove(name: str) -> bool:
    accts = load()
    kept = [a for a in accts if a.get("name") != name]
    _save(kept)
    return len(kept) != len(accts)


def get(name: str) -> dict | None:
    for a in load():
        if a.get("name") == name:
            return a
    return None
