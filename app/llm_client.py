"""
llm_client.py — shared LLM client for the twitter_bot comment pipeline.

Mirrors the `traders/nvidia_client.py` design: the PRIMARY provider is duck.ai
(free DuckDuckGo AI chat running Claude Haiku 4.5), called DIRECTLY from Python
via curl-cffi with Chrome TLS impersonation; Kimi K2.6 over NVIDIA endpoints is
the automatic FALLBACK.

call_nvidia() is the public entry point (name kept to match the traders client
so call sites read the same). It tries duck.ai first and, on any failure (rate
limit / challenge / network), transparently falls back to Kimi.

INFRASTRUCTURE REUSE:
  The duck.ai stale-token refresh spins up a headless CloakBrowser via Node, and
  that dependency (node_modules with `cloakbrowser`) lives in the sibling
  `traders` project — twitter_bot has none. So we POINT the capture script + the
  saved session JSON at the traders directory and run Node there (cwd=traders).
  Override with env DUCK_INFRA_DIR if the traders project moves. The two projects
  then SHARE one duck_capture.json session — both want Claude Haiku 4.5 anyway.

Providers:
  - duck.ai (PRIMARY): no API key. Talks to https://duck.ai/duckchat/v1/chat
    directly via `curl_cffi.requests` with `impersonate="chrome142"` and a
    Chrome 145 UA + high-entropy Sec-CH-UA-* client hints. Auth is the captured
    `x-vqd-hash-1`; when it goes stale (HTTP 418) or anything non-200 hits, the
    client re-runs duck_capture.js (rotating identity) to mint a fresh hash and
    retries once. Model via DUCK_MODEL env (default = the captured session's
    model, typically claude-haiku-4-5). duck.ai ignores temperature / top_p /
    max_tokens and rejects a "system" role — we fold the system prompt into the
    user message. Set DISABLE_DUCK=1 to skip duck.ai and go straight to Kimi.
  - NVIDIA/Kimi (FALLBACK): keys from twitter_bot/nvidia_keys.txt (one per line)
    or NVIDIA_API_KEYS / NVIDIA_API_KEY env vars, with 40 RPM per-key limiting +
    rotation on 429/idle/error.

Usage:
    from ai.llm_client import call_nvidia
    text = call_nvidia(system_prompt, user_prompt, max_tokens=380)
"""
import os
import sys
import json
import time
import subprocess
import requests
from collections import deque

try:  # package import (from ai.llm_client import ...)
    from .chrome_identities import IDENTITIES, TLS_IMPERSONATE, pick_identity, headers_for
except ImportError:  # script / flat import
    from chrome_identities import IDENTITIES, TLS_IMPERSONATE, pick_identity, headers_for

KIMI_MODEL = os.getenv("KIMI_MODEL", "moonshotai/kimi-k2.6")
NVIDIA_ENDPOINT = "https://integrate.api.nvidia.com/v1/chat/completions"
RPM_LIMIT = 40

# --- shared HTTP timeouts (connect, idle) -------------------------------
CONNECT_TIMEOUT = 15
IDLE_TIMEOUT = 90

# --- primary provider: duck.ai via curl-cffi (Python) -------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
# The duck.ai capture script + node_modules live in the sibling traders project.
# Default: pw_list/traders (three levels up from ai/ then into traders). Override
# with DUCK_INFRA_DIR if traders moves.
_DEFAULT_DUCK_DIR = os.path.abspath(os.path.join(_HERE, "..", "..", "..", "traders"))
DUCK_DIR = os.path.abspath(os.getenv("DUCK_INFRA_DIR", _DEFAULT_DUCK_DIR))
DUCK_CAPTURE_JS = os.path.join(DUCK_DIR, "duck_capture.js")
DUCK_CAPTURE_JSON = os.path.join(DUCK_DIR, "duck_capture.json")
DUCK_CHAT_URL = "https://duck.ai/duckchat/v1/chat"
# Empty = use whatever model the captured session was created with (picked in the
# browser at capture time, e.g. "Claude Haiku 4.5"). Set DUCK_MODEL to a raw API
# id only to override that.
DUCK_MODEL = os.getenv("DUCK_MODEL", "").strip()
# Empty = use the session's reasoningEffort ("none" for Claude). Override with
# DUCK_REASONING only if needed.
DUCK_REASONING = os.getenv("DUCK_REASONING", "").strip()
NODE_BIN = os.getenv("NODE_BIN", "node")
# generous: a stale-token refresh spins up a headless browser (~10-20s)
DUCK_TIMEOUT = int(os.getenv("DUCK_TIMEOUT", "120"))

# headers fetch/undici/curl will set itself — never replay these from capture
_STRIP_HEADERS = {"content-length", "accept-encoding", "connection", "host"}
# the current Chrome identity (UA + Sec-CH-UA-*) used for both the captured
# browser AND the curl-cffi calls. Picked at first use; rotated on every refresh.
_current_identity = None
# after duck.ai reports a 429 (per-user rate cap), stop hitting it for a while and
# serve from Kimi directly — a single comment run can fire several LLM calls, and
# hammering a rate-limited endpoint just wastes a round-trip on each one.
DUCK_COOLDOWN_S = int(os.getenv("DUCK_COOLDOWN", "180"))
_duck_cooldown_until = 0.0

# --- HAIKU-ONLY mode -----------------------------------------------------
# When ON: never fall back to Kimi. Instead retry duck.ai (Claude Haiku 4.5)
# indefinitely with backoff until it succeeds. Toggle at startup via the env
# HAIKU_ONLY=1 (read live on each call) or programmatically via set_haiku_only().
# How long to wait between Haiku retries when it keeps failing (seconds).
HAIKU_RETRY_WAIT = int(os.getenv("HAIKU_RETRY_WAIT", "10"))
# Max duck.ai retries for a TRANSIENT failure (network / empty / 5xx) before giving
# up on a single post (it returns next continuous cycle). 0 = retry forever.
HAIKU_MAX_TRIES = int(os.getenv("HAIKU_MAX_TRIES", "5"))
# When duck.ai reports a per-USER rate cap (ERR_USER_LIMIT), the current session
# is throttled — sleeping and retrying the SAME session is pointless. Instead we
# immediately rotate the duck identity (fresh capture = fresh cookies = fresh
# quota) and retry on it, giving up after HAIKU_MAX_RL_TRIES rotations so a single
# stuck post doesn't block the run forever (it'll be retried next continuous cycle).
HAIKU_MAX_RL_TRIES = int(os.getenv("HAIKU_MAX_RL_TRIES", "8"))  # 0 = never give up
_haiku_only_override = None  # None = defer to env; True/False = forced by caller


def set_haiku_only(enabled: bool) -> None:
    """Force haiku-only mode on/off from code (e.g. main.py startup flag).
    Overrides the HAIKU_ONLY env var until set back to None."""
    global _haiku_only_override
    _haiku_only_override = bool(enabled)


def _haiku_only() -> bool:
    if _haiku_only_override is not None:
        return _haiku_only_override
    if os.getenv("HAIKU_ONLY", "").strip().lower() in ("1", "true", "yes"):
        return True
    # DUCK_ONLY is the post-bot's name for the same intent — honour it here too.
    if os.getenv("DUCK_ONLY", "").strip().lower() in ("1", "true", "yes"):
        return True
    # No NVIDIA/Kimi keys => there is NO fallback to fall back TO, so retrying
    # duck.ai is strictly better than failing a post after a single attempt.
    return len(NVIDIA_API_KEYS) == 0


class _DuckRateLimited(RuntimeError):
    """duck.ai returned 429 (rate limited) — distinct so call_nvidia can pause it."""


class DuckInputTooLarge(RuntimeError):
    """duck.ai returned 429 ERR_INPUT_LIMIT — the request (system+user) exceeds the
    ~20k-char input cap. Distinct from a plain rate-limit: retrying the SAME prompt
    is pointless, the input must be shrunk or the post skipped."""


def _duck_enabled() -> bool:
    if os.getenv("DISABLE_DUCK", "").strip() in ("1", "true", "yes"):
        return False
    return os.path.exists(DUCK_CAPTURE_JS)


def _parse_sse(text: str) -> str:
    """Stitch a duck.ai SSE stream into the plain assistant text."""
    msg = []
    for line in (text or "").split("\n"):
        if not line.startswith("data:"):
            continue
        payload = line[line.index(":") + 1:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except Exception:
            continue
        m = obj.get("message")
        if isinstance(m, str):
            msg.append(m)
    return "".join(msg)


def _load_capture() -> dict:
    """Load the saved duck.ai session (captured headers, cookies, identity)."""
    with open(DUCK_CAPTURE_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def _refresh_duck_session(identity: dict) -> None:
    """Re-run duck_capture.js headlessly (in the traders dir, where node_modules
    lives) with the given Chrome identity so the fresh hash + the curl-cffi
    requests share one consistent client."""
    if not os.path.exists(DUCK_CAPTURE_JS):
        raise RuntimeError(f"duck_capture.js not found at {DUCK_CAPTURE_JS} "
                           f"(set DUCK_INFRA_DIR to the traders project)")
    # carry the captured session's model label over so the picker re-selects it
    # (otherwise a fresh capture drifts back to duck.ai's default GPT-5 mini)
    model_label = "Claude Haiku 4.5"
    try:
        prev = _load_capture()
        if prev.get("modelLabel"):
            model_label = prev["modelLabel"]
    except Exception:
        pass
    env = {**os.environ,
           "CHROME_IDENTITY": json.dumps(identity),
           "DUCK_MODEL_LABEL": model_label}
    print(f"[DUCK]: refreshing session (identity={identity.get('label','?')}, "
          f"model={model_label})…")
    try:
        proc = subprocess.run(
            [NODE_BIN, DUCK_CAPTURE_JS, "--out=" + DUCK_CAPTURE_JSON, "refresh ping"],
            env=env, cwd=DUCK_DIR, timeout=DUCK_TIMEOUT,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
    except FileNotFoundError:
        raise RuntimeError(f"node not found ({NODE_BIN}); install Node or set NODE_BIN")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"duck.ai refresh timed out after {DUCK_TIMEOUT}s")
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-2:]
        raise RuntimeError(f"duck_capture.js refresh failed (exit {proc.returncode}): "
                           f"{' | '.join(tail)}")


def _call_duck(system_prompt: str, user_prompt: str, _retried: bool = False) -> str:
    """PRIMARY provider: POST to duck.ai chat directly via curl-cffi with Chrome
    TLS impersonation + the captured x-vqd-hash-1. On non-200 we re-capture
    (rotating identity) and retry once; 429 raises _DuckRateLimited so the
    cooldown breaker in call_nvidia can pause duck briefly."""
    global _current_identity
    if _current_identity is None:
        _current_identity = pick_identity()

    # if no capture yet, refresh first (turns the very first call into a setup)
    if not os.path.exists(DUCK_CAPTURE_JSON):
        _refresh_duck_session(_current_identity)

    capture = _load_capture()
    src_hdrs = capture.get("requestHeaders") or {}
    hdrs = {k: v for k, v in src_hdrs.items()
            if not k.startswith(":") and k.lower() not in _STRIP_HEADERS}
    # OVERRIDE UA + Sec-CH-UA-* with the current identity so the curl-cffi call
    # presents the exact same client the captured browser did.
    hdrs.update(headers_for(_current_identity))
    if isinstance(capture.get("cookies"), list) and capture["cookies"]:
        hdrs["cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in capture["cookies"])

    # duck.ai rejects role:"system" (400) — fold it into the first user message
    user_content = (f"{system_prompt}\n\n{user_prompt}" if system_prompt else user_prompt)
    sb = capture.get("bodyParsed") or {}
    body = {
        "model": DUCK_MODEL or sb.get("model") or "claude-haiku-4-5",
        "metadata": {"toolChoice": {"NewsSearch": False, "VideosSearch": False,
                                     "LocalSearch": False, "WeatherForecast": False}},
        "messages": [{"role": "user", "content": user_content}],
        "canUseTools": False,
        "reasoningEffort": DUCK_REASONING or sb.get("reasoningEffort") or "none",
        "canUseApproxLocation": None,
        "canDelegateImageGeneration": None,
    }

    # lazy import: curl_cffi pulls in a native binding, no need at module load
    from curl_cffi import requests as _cr

    t_start = time.monotonic()
    try:
        r = _cr.post(DUCK_CHAT_URL, json=body, headers=hdrs,
                     impersonate=TLS_IMPERSONATE, timeout=DUCK_TIMEOUT)
    except Exception as e:
        raise RuntimeError(f"duck.ai network error: {str(e)[:120]}")

    if r.status_code == 200:
        answer = _parse_sse(r.text)
        if not answer.strip():
            raise RuntimeError("duck.ai returned an empty answer")
        print(f"[PROVIDER OK]: {body['model']} via duck.ai "
              f"(t={time.monotonic() - t_start:.1f}s)")
        return answer

    # error path — get a useful detail snippet from the body
    body_text = ""
    try:
        body_text = (r.text or "")[:200].replace("\n", " ")
    except Exception:
        pass

    if r.status_code == 429:
        # ERR_INPUT_LIMIT = the prompt is too big, NOT a per-user rate cap.
        # Retrying the identical prompt loops forever — surface it distinctly so
        # the caller shrinks the input or skips the post.
        if "ERR_INPUT_LIMIT" in body_text:
            raise DuckInputTooLarge(f"duck.ai 429 ERR_INPUT_LIMIT (input too large): {body_text[:120]}")
        raise _DuckRateLimited(f"duck.ai 429 (rate limited): {body_text[:120]}")

    if _retried:
        raise RuntimeError(f"duck.ai status {r.status_code}: {body_text[:160]}")

    # 418 (stale hash) or other non-200, non-429 — re-capture with a fresh
    # identity (rotation as a safety lever) and try again ONCE.
    _current_identity = pick_identity()
    _refresh_duck_session(_current_identity)
    return _call_duck(system_prompt, user_prompt, _retried=True)


def _load_nvidia_keys() -> list[str]:
    """Kimi fallback keys: twitter_bot/nvidia_keys.txt (parent of ai/), then envs."""
    keys: list[str] = []
    keys_file = os.path.abspath(os.path.join(_HERE, "..", "nvidia_keys.txt"))
    if os.path.exists(keys_file):
        with open(keys_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    keys.append(line)
    if not keys and os.getenv("NVIDIA_API_KEYS"):
        keys = [k.strip() for k in os.getenv("NVIDIA_API_KEYS", "").split(",") if k.strip()]
    if not keys and os.getenv("NVIDIA_API_KEY"):
        keys = [os.getenv("NVIDIA_API_KEY")]  # type: ignore
    return keys


NVIDIA_API_KEYS: list[str] = _load_nvidia_keys()
_key_calls: dict[str, deque] = {k: deque() for k in NVIDIA_API_KEYS}
_key_cooldown_until: dict[str, float] = {k: 0.0 for k in NVIDIA_API_KEYS}
_current_key_idx = 0


def _key_label(key: str) -> str:
    try:
        return f"key#{NVIDIA_API_KEYS.index(key) + 1}"
    except ValueError:
        return "key?"


def _pick_nvidia_key() -> str:
    global _current_key_idx
    if not NVIDIA_API_KEYS:
        raise RuntimeError(
            "No NVIDIA API keys — set NVIDIA_API_KEY/NVIDIA_API_KEYS or create nvidia_keys.txt"
        )
    n = len(NVIDIA_API_KEYS)
    now = time.monotonic()
    best_key, best_wait = None, float("inf")
    for offset in range(n):
        idx = (_current_key_idx + offset) % n
        key = NVIDIA_API_KEYS[idx]
        dq = _key_calls[key]
        while dq and now - dq[0] >= 60.0:
            dq.popleft()
        cooldown_wait = max(0.0, _key_cooldown_until[key] - now)
        rpm_wait = 0.0 if len(dq) < RPM_LIMIT else (60.0 - (now - dq[0]) + 0.1)
        wait = max(cooldown_wait, rpm_wait)
        if wait <= 0:
            _current_key_idx = (idx + 1) % n
            dq.append(now)
            return key
        if wait < best_wait:
            best_wait, best_key = wait, key
    print(f"[RPM]: all {n} keys blocked, sleeping {best_wait:.1f}s")
    time.sleep(best_wait)
    return _pick_nvidia_key()


def _consume_sse(resp, label: str) -> str:
    """Read an OpenAI-style SSE chat stream from `resp`; return the concatenated
    assistant text. Raises RuntimeError if no tokens arrive. Always closes resp.
    May raise requests.RequestException on an idle/disconnect mid-stream."""
    chunks: list[str] = []
    first_token_logged = False
    t_start = time.monotonic()
    try:
        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            data = raw_line[5:].strip() if raw_line.startswith("data:") else raw_line.strip()
            if not data or data == "[DONE]":
                if data == "[DONE]":
                    break
                continue
            try:
                obj = json.loads(data)
            except (ValueError, TypeError):
                continue
            try:
                delta = obj["choices"][0].get("delta", {}).get("content")
            except (KeyError, IndexError, TypeError):
                delta = None
            if delta:
                if not first_token_logged:
                    ttfb = time.monotonic() - t_start
                    print(f"[PROVIDER OK]: {label} (ttfb={ttfb:.1f}s)")
                    first_token_logged = True
                chunks.append(delta)
    finally:
        resp.close()
    if not chunks:
        raise RuntimeError("empty stream (no tokens received)")
    return "".join(chunks)


def _build_payload(model: str, system_prompt: str, user_prompt: str,
                   max_tokens: int, temperature: float, top_p: float) -> dict:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_tokens,
        "stream": True,
    }


def _call_kimi_nvidia(system_prompt: str, user_prompt: str, max_tokens: int,
                      temperature: float, top_p: float) -> str:
    """FALLBACK provider: Kimi K2.6 via NVIDIA, with per-key RPM + rotation."""
    payload = _build_payload(KIMI_MODEL, system_prompt, user_prompt,
                             max_tokens, temperature, top_p)
    max_attempts = max(3, len(NVIDIA_API_KEYS) * 2)
    last_err = None
    for attempt in range(1, max_attempts + 1):
        key = _pick_nvidia_key()
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        try:
            resp = requests.post(
                NVIDIA_ENDPOINT, headers=headers, json=payload,
                timeout=(CONNECT_TIMEOUT, IDLE_TIMEOUT), stream=True,
            )
        except requests.RequestException as e:
            last_err = str(e)
            print(f"[NET ERR {_key_label(key)}]: {e} ({attempt}/{max_attempts})")
            continue

        if resp.status_code == 429:
            retry_after = int(resp.headers.get("retry-after", "60"))
            _key_cooldown_until[key] = time.monotonic() + retry_after
            print(f"[429 {_key_label(key)}]: cooldown {retry_after}s, rotating")
            resp.close()
            continue
        if resp.status_code != 200:
            last_err = f"{resp.status_code}: {resp.text[:300]}"
            print(f"[HTTP {resp.status_code} {_key_label(key)}]: rotating ({attempt}/{max_attempts})")
            resp.close()
            continue

        try:
            return _consume_sse(resp, f"Kimi K2.6 via {_key_label(key)}")
        except requests.RequestException as e:
            last_err = f"stream idle/disconnect: {e}"
            print(f"[STREAM ERR {_key_label(key)}]: {e} ({attempt}/{max_attempts})")
            continue
        except RuntimeError:
            last_err = "empty stream (no tokens received)"
            print(f"[STREAM ERR {_key_label(key)}]: empty response, rotating")
            continue
    raise RuntimeError(f"NVIDIA API: exhausted {max_attempts} attempts. last={last_err}")


import re as _re
# Long dashes (em —, en –, horizontal bar ―, figure ‒, minus −, 2/3-em) are a
# dead giveaway of AI text. Hard machine filter on EVERY model response — collapse
# any of them (with surrounding spaces, never across a newline) to a plain " - ".
_DASH_RE = _re.compile(r"[ \t]*[‒–—―−⸺⸻][ \t]*")


def fix_dashes(text: str) -> str:
    if not text:
        return text
    t = _DASH_RE.sub(" - ", text)
    t = _re.sub(r"(?m)^[ \t]+- ", "- ", t)
    t = _re.sub(r"[ \t]+\n", "\n", t)
    t = _re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()


def call_nvidia(system_prompt: str, user_prompt: str, max_tokens: int = 380,
                temperature: float = 0.7, top_p: float = 0.9,
                kimi_system_prompt: str = None, shrink=None) -> str:
    """Public entry point — strips long dashes from every response (fix_dashes)."""
    return fix_dashes(_call_nvidia_impl(system_prompt, user_prompt, max_tokens,
                                        temperature, top_p, kimi_system_prompt, shrink))


def _call_nvidia_impl(system_prompt: str, user_prompt: str, max_tokens: int = 380,
                temperature: float = 0.7, top_p: float = 0.9,
                kimi_system_prompt: str = None, shrink=None) -> str:
    """Tries duck.ai (free Claude Haiku 4.5) first; on any
    failure falls back to Kimi K2.6 via NVIDIA. Returns assistant text or raises
    RuntimeError if every provider is exhausted.

    system_prompt goes to duck.ai/Haiku. kimi_system_prompt, when given, is used
    for the Kimi fallback instead — duck.ai caps total input at ~20k chars, so a
    caller can pass a compact prompt for Haiku and the full prompt for Kimi.

    shrink: optional callable(system_prompt, user_prompt) -> (sp, up) | None.
    Called when duck.ai rejects the request with ERR_INPUT_LIMIT (input too big).
    It should return a SMALLER prompt to retry with, or None when it can't shrink
    further. In HAIKU-ONLY mode this is the only way past an oversized input — a
    plain retry would loop forever; without a shrinker we raise DuckInputTooLarge
    so the caller can skip the post.

    NOTE: duck.ai ignores max_tokens / temperature / top_p — those only affect
    the Kimi fallback path."""
    global _duck_cooldown_until

    # HAIKU-ONLY mode: never touch Kimi. Retry duck.ai forever with backoff.
    if _haiku_only():
        if not _duck_enabled():
            raise RuntimeError("HAIKU_ONLY is set but duck.ai is disabled/unavailable "
                               "(missing duck_capture.js or DISABLE_DUCK=1)")
        global _current_identity
        attempt = 0
        rl_tries = 0  # consecutive rate-limit (ERR_USER_LIMIT) tries
        while True:
            attempt += 1
            try:
                return _call_duck(system_prompt, user_prompt)
            except DuckInputTooLarge as e:
                # Retrying the same oversized prompt is futile. Try to shrink it;
                # if we can't shrink further, give up so the caller skips the post.
                if shrink is None:
                    print(f"[HAIKU-ONLY]: {e} — no shrinker available, giving up")
                    raise
                shrunk = None
                try:
                    shrunk = shrink(system_prompt, user_prompt)
                except Exception as se:
                    print(f"[HAIKU-ONLY]: shrink failed ({se})")
                if not shrunk:
                    print(f"[HAIKU-ONLY]: {e} — cannot compress further, skipping")
                    raise
                system_prompt, user_prompt = shrunk
                print(f"[HAIKU-ONLY]: input too large — recompressed to "
                      f"{len(system_prompt) + len(user_prompt)} chars, retry #{attempt}")
            except _DuckRateLimited as e:
                # Per-user cap: the SESSION is throttled, so retrying it as-is is
                # futile. Immediately rotate the duck identity (fresh capture =
                # fresh cookies = fresh quota) and retry on the new session — no
                # point sleeping on a dead one. Give up after a cap so a single
                # post can't block the run (it returns next continuous cycle).
                rl_tries += 1
                if HAIKU_MAX_RL_TRIES and rl_tries >= HAIKU_MAX_RL_TRIES:
                    print(f"[HAIKU-ONLY]: {e} — still rate limited after {rl_tries} "
                          f"session rotations, skipping post")
                    raise
                try:
                    _current_identity = pick_identity()
                    _refresh_duck_session(_current_identity)
                    print(f"[HAIKU-ONLY]: {e} — rotating session to "
                          f"{_current_identity.get('label','?')} (#{rl_tries}) for a fresh quota")
                    continue  # retry right away on the fresh session, no sleep
                except Exception as re:
                    # rotation itself failed (e.g. node/capture issue) — back off
                    # briefly before trying to rotate again rather than hammering.
                    wait = max(HAIKU_RETRY_WAIT, 1)
                    print(f"[HAIKU-ONLY]: session rotation failed ({re}); "
                          f"retry #{attempt} in {wait}s")
                    time.sleep(wait)
            except Exception as e:
                rl_tries = 0  # non-rate-limit failure: reset the rl counter
                if HAIKU_MAX_TRIES and attempt >= HAIKU_MAX_TRIES:
                    print(f"[HAIKU-ONLY]: duck.ai failed ({e}) — gave up after "
                          f"{attempt} tries, skipping post")
                    raise
                wait = max(HAIKU_RETRY_WAIT, 1)
                print(f"[HAIKU-ONLY]: duck.ai failed ({e}); retry "
                      f"#{attempt}/{HAIKU_MAX_TRIES or '∞'} in {wait}s")
                time.sleep(wait)

    # Default mode: duck.ai (Haiku) first, automatic Kimi fallback on failure.
    if _duck_enabled() and time.monotonic() >= _duck_cooldown_until:
        try:
            return _call_duck(system_prompt, user_prompt)
        except _DuckRateLimited as e:
            _duck_cooldown_until = time.monotonic() + DUCK_COOLDOWN_S
            print(f"[FALLBACK]: {e} — pausing duck.ai for {DUCK_COOLDOWN_S}s, "
                  f"serving from Kimi K2.6")
        except Exception as e:
            print(f"[FALLBACK]: duck.ai failed ({e}); falling back to Kimi K2.6")
    return _call_kimi_nvidia(kimi_system_prompt or system_prompt, user_prompt,
                             max_tokens, temperature, top_p)


def keys_loaded() -> int:
    return len(NVIDIA_API_KEYS)


if __name__ == "__main__":
    # quick smoke test: python -m ai.llm_client "your prompt"
    sp = "You are concise. Answer in one short sentence."
    up = " ".join(sys.argv[1:]) or "Say hello."
    print(call_nvidia(sp, up))
