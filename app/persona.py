"""The reply persona — either configured by hand or *learned* from a reference
account's real replies. Learning fetches that account's recent replies and asks
the LLM to distil a reusable persona spec (tone, themes, emoji use, sample lines).
"""
from __future__ import annotations

import json
import re

from config import default_config

_SYSTEM = (
    "You are a brand-voice analyst. Given real reply tweets from one X account, "
    "distil a concise, reusable PERSONA for writing replies in that exact voice. "
    "Output ONLY minified JSON with keys: tone (short phrase), themes (comma list), "
    "emojis (one of: none/rarely/often), max_chars (int 120-280), instructions "
    "(2-3 sentences of dos & don'ts that capture the voice), samples (3-5 short "
    "representative reply lines, no @handles/hashtags/links). No prose, JSON only."
)


def default_persona() -> dict:
    return default_config()["persona"]


def _looks_like_reply(text: str) -> bool:
    return (text or "").lstrip().startswith("@")


def _strip_lead_mentions(text: str) -> str:
    return re.sub(r"^(?:@\w+\s+)+", "", (text or "").strip())


def _extract_json(s: str) -> dict | None:
    s = re.sub(r"^```[a-z]*|```$", "", (s or "").strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def collect_reply_samples(reader, handle: str, n: int = 60) -> list[str]:
    """Recent replies (preferred) or tweets from @handle, cleaned for style."""
    handle = handle.lstrip("@")
    tweets = reader.get_user_tweets(screen_name=handle, count=n, skip_retweets=True) or []
    replies = [t for t in tweets if _looks_like_reply(t.get("text"))]
    pool = replies or tweets
    out, seen = [], set()
    for t in pool:
        txt = _strip_lead_mentions(t.get("text"))
        txt = re.sub(r"https?://\S+", "", txt).strip()
        if 8 <= len(txt) <= 280 and txt.lower() not in seen:
            out.append(txt); seen.add(txt.lower())
    return out[:25]


def learn_from_account(reader, handle: str) -> dict:
    """Build a persona dict in @handle's voice. Raises on no usable samples."""
    from nvidia_client import call_nvidia
    handle = handle.lstrip("@")
    samples = collect_reply_samples(reader, handle)
    if not samples:
        raise RuntimeError(f"no usable replies/tweets found for @{handle}")
    user = ("Reference account: @" + handle + "\nReply samples:\n"
            + "\n".join(f"- {s}" for s in samples)
            + "\n\nReturn the persona JSON now.")
    raw = call_nvidia(_SYSTEM, user, max_tokens=500, temperature=0.4)
    data = _extract_json(raw) or {}
    base = default_persona()
    persona = {
        "name": handle,
        "tone": str(data.get("tone") or base["tone"]),
        "themes": str(data.get("themes") or base["themes"]),
        "emojis": str(data.get("emojis") or base["emojis"]),
        "max_chars": int(data.get("max_chars") or base["max_chars"]),
        "language": "auto",
        "instructions": str(data.get("instructions") or base["instructions"]),
        "samples": [str(x) for x in (data.get("samples") or [])][:5] or samples[:5],
        "learned_from": handle,
    }
    return persona
