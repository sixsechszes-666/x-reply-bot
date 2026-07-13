"""dashboard.py — live web dashboard for the X auto-reply / auto-follow bot.

Serves the existing dashboard.html UI unchanged, but feeds it from THIS project's
reply engine + history.json + config.json (instead of the original bot). A tiny
stdlib HTTP server: the page polls /api/data (stats/charts/heatmap/logs) and
/api/console (live campaign log); Start/Stop run a campaign in a background thread.

    python dashboard.py              # http://127.0.0.1:8766 (opens automatically)
    python dashboard.py --port 9000 --no-browser
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import winansi  # enables ANSI colours on Windows consoles (incl. bare Sandbox)

try:
    from tweet_sources import load_env
    load_env()
except Exception:
    pass

import config as cfg_mod
import history
import engine

HERE = os.path.dirname(os.path.abspath(__file__))
HTML_FILE = os.path.join(HERE, "dashboard.html")

# ── settings shown in the dashboard's gear panel → config.json paths ──────────
# (key, label, type, [path], [options]); type: text|int|bool|select. Lists are
# edited as comma-separated text. "persona_learn" is a one-shot action field.
CONFIG_FIELDS = [
    {"key": "backend", "label": "Бэкенд действий", "type": "select",
     "options": ["api", "cloak"], "path": ["actions", "backend"]},
    {"key": "headful", "label": "🖥 Видимый браузер (cloak)", "type": "bool", "path": ["actions", "headful"]},
    {"key": "dry_run", "label": "Dry-run (только план)", "type": "bool", "path": ["dry_run"]},
    {"key": "reply_enabled", "label": "Реплаи вкл", "type": "bool", "path": ["reply", "enabled"]},
    {"key": "follow_enabled", "label": "Фоллоу вкл", "type": "bool", "path": ["follow", "enabled"]},
    {"key": "keywords", "label": "Ключевые слова (через запятую)", "type": "text", "path": ["reply", "keywords"], "list": True},
    {"key": "accounts", "label": "Аккаунты-цели (через запятую)", "type": "text", "path": ["reply", "accounts"], "list": True},
    {"key": "list_ids", "label": "📋 X-листы — id (через запятую)", "type": "text", "path": ["reply", "list_ids"], "list": True},
    {"key": "parse_count", "label": "📋 Парсить твитов с листа (UI)", "type": "int", "path": ["reply", "parse_count"]},
    {"key": "replies_context_count", "label": "💬 Реплаев в контекст (UI)", "type": "int", "path": ["reply", "replies_context_count"]},
    {"key": "banlist", "label": "🚫 Банлист (через запятую)", "type": "text", "path": ["lists", "banlist"], "list": True},
    {"key": "allowlist", "label": "✅ Аллоулист (через запятую)", "type": "text", "path": ["lists", "allowlist"], "list": True},
    {"key": "seeds", "label": "👥 Сид-аккаунты фоллоу (через запятую)", "type": "text", "path": ["follow", "seed_accounts"], "list": True},
    {"key": "min_views", "label": "Мин. просмотров", "type": "int", "path": ["reply", "min_views"]},
    {"key": "min_faves", "label": "Мин. лайков", "type": "int", "path": ["reply", "min_faves"]},
    {"key": "max_age_hours", "label": "Макс. возраст (ч)", "type": "int", "path": ["reply", "max_age_hours"]},
    {"key": "reply_max", "label": "Реплаев / запуск", "type": "int", "path": ["reply", "max_per_run"]},
    {"key": "like_on_reply", "label": "Лайкать при реплае", "type": "bool", "path": ["reply", "like_on_reply"]},
    {"key": "prefer_verified", "label": "Фоллоу verified-первыми", "type": "bool", "path": ["follow", "prefer_verified"]},
    {"key": "follow_max", "label": "Фоллоу / запуск", "type": "int", "path": ["follow", "max_per_run"]},
    {"key": "fallback_seed", "label": "👤 Базовый сид (если свои не заданы)", "type": "text", "path": ["follow", "fallback_seed"]},
    {"key": "min_followers", "label": "Мин. фолловеров кандидата", "type": "int", "path": ["follow", "min_followers"]},
    {"key": "min_follow_ratio", "label": "Мин. follow-ratio (0–1)", "type": "float", "path": ["follow", "min_follow_ratio"]},
    {"key": "require_verified", "label": "Только verified-кандидаты", "type": "bool", "path": ["follow", "require_verified"]},
    {"key": "follow_per_day", "label": "Фоллоу / день", "type": "int", "path": ["follow", "max_per_day"]},
    {"key": "follow_per_hour", "label": "Фоллоу / час", "type": "int", "path": ["follow", "max_per_hour"]},
    {"key": "auto_unfollow", "label": "Авто-анфоллоу", "type": "bool", "path": ["follow", "auto_unfollow"]},
    {"key": "active_follow_cap", "label": "Активный кап подписок", "type": "int", "path": ["follow", "active_follow_cap"]},
    {"key": "active_follow_tolerance_pct", "label": "Допуск активного капа (%)", "type": "float", "path": ["follow", "active_follow_tolerance_pct"]},
    {"key": "unfollow_after_hours", "label": "Анфоллоу через (ч, если кап=0)", "type": "int", "path": ["follow", "unfollow_after_hours"]},
    {"key": "rage_mode", "label": "🔥 RAGE (фоллоу на пределе лимита)", "type": "bool", "path": ["follow", "rage_mode"]},
    {"key": "rage_interleave", "label": "🔥 RAGE: подписок за вклин", "type": "int", "path": ["follow", "rage_interleave_max"]},
    {"key": "follow_per_window", "label": "Потолок фоллоу/окно", "type": "int", "path": ["follow", "max_per_window"]},
    {"key": "follow_window_s", "label": "Окно лимита (сек)", "type": "int", "path": ["follow", "window_s"]},
    {"key": "follow_batch_min", "label": "Батч подписок мин", "type": "int", "path": ["follow", "batch_min"]},
    {"key": "follow_batch_max", "label": "Батч подписок макс", "type": "int", "path": ["follow", "batch_max"]},
    {"key": "follow_per_session", "label": "Фоллоу/сессию (0=∞)", "type": "int", "path": ["follow", "max_per_session"]},
    {"key": "min_delay", "label": "Задержка мин (сек)", "type": "int", "path": ["limits", "min_delay_sec"]},
    {"key": "max_delay", "label": "Задержка макс (сек)", "type": "int", "path": ["limits", "max_delay_sec"]},
    {"key": "cont_follow_cd_min", "label": "🔁 Follow-кулдаун мин (сек)", "type": "int", "path": ["continuous", "follow_cooldown_min_s"]},
    {"key": "cont_follow_cd_max", "label": "🔁 Follow-кулдаун макс (сек)", "type": "int", "path": ["continuous", "follow_cooldown_max_s"]},
    {"key": "cont_batch", "label": "🔁 Подписок в батче", "type": "int", "path": ["continuous", "follows_per_batch"]},
    {"key": "cont_max_replies", "label": "🔁 Реплаев/сессию (0=∞)", "type": "int", "path": ["continuous", "max_replies_per_session"]},
    {"key": "persona_name", "label": "Персона: имя", "type": "text", "path": ["persona", "name"]},
    {"key": "persona_tone", "label": "Персона: тон", "type": "text", "path": ["persona", "tone"]},
    {"key": "persona_learn", "label": "🎓 Выучить персону с (@аккаунт)", "type": "text", "action": "learn"},
]


def _get(cfg, path):
    cur = cfg
    for p in path:
        cur = (cur or {}).get(p)
    return cur


def _set(cfg, path, val):
    cur = cfg
    for p in path[:-1]:
        cur = cur.setdefault(p, {})
    cur[path[-1]] = val


import accounts_store
_ACTIVE_FILE = os.path.join(HERE, "active_account.json")


def _active_name() -> str:
    try:
        with open(_ACTIVE_FILE, encoding="utf-8") as f:
            return (json.load(f).get("name") or "").strip()
    except Exception:
        return ""


def _set_active(name: str) -> None:
    try:
        with open(_ACTIVE_FILE, "w", encoding="utf-8") as f:
            json.dump({"name": name}, f)
    except Exception:
        pass


def accounts_payload() -> dict:
    """List acting accounts (name, last-4 of token, own-proxy, removable, active)."""
    from tweet_sources import post_accounts
    active = _active_name()
    stored = {a["name"] for a in accounts_store.load()}
    out = []
    for label, tok in post_accounts():
        a = accounts_store.get(label)
        out.append({"name": label, "tail": (tok or "")[-4:],
                    "proxy": (a or {}).get("proxy", ""),
                    "removable": label in stored, "active": label == active})
    if out and not any(o["active"] for o in out):
        out[0]["active"] = True
    return {"accounts": out}


def accounts_action(body: dict) -> dict:
    act = (body or {}).get("action")
    if act == "add":
        name = accounts_store.add(body.get("name", ""), body.get("token", ""),
                                  body.get("proxy", ""))
        _set_active(name)
    elif act == "remove":
        accounts_store.remove(body.get("name", ""))
    elif act == "set":
        _set_active(body.get("name", ""))
    return accounts_payload()


def current_config() -> dict:
    cfg = cfg_mod.load_config()
    values = {}
    for f in CONFIG_FIELDS:
        if f.get("action"):
            values[f["key"]] = ""
            continue
        v = _get(cfg, f["path"])
        if f.get("list"):
            values[f["key"]] = ", ".join(v or [])
        elif f["type"] == "bool":
            values[f["key"]] = bool(v)
        else:
            values[f["key"]] = "" if v is None else str(v)
    pub = [{k: f[k] for k in f if k not in ("path",)} for f in CONFIG_FIELDS]
    return {"fields": pub, "values": values}


def save_config(updates: dict) -> None:
    cfg = cfg_mod.load_config()
    learn_handle = ""
    for f in CONFIG_FIELDS:
        if f["key"] not in updates:
            continue
        raw = updates[f["key"]]
        if f.get("action") == "learn":
            learn_handle = str(raw).strip()
            continue
        if f.get("list"):
            _set(cfg, f["path"], [x.strip().lstrip("@") for x in str(raw).replace("\n", ",").split(",") if x.strip()])
        elif f["type"] == "bool":
            _set(cfg, f["path"], bool(raw) if isinstance(raw, bool) else str(raw).lower() in ("1", "true", "on", "yes"))
        elif f["type"] == "int":
            try:
                _set(cfg, f["path"], int(float(raw)))
            except (ValueError, TypeError):
                pass
        elif f["type"] == "float":
            try:
                _set(cfg, f["path"], float(raw))
            except (ValueError, TypeError):
                pass
        else:
            _set(cfg, f["path"], str(raw))
    cfg_mod.save_config(cfg)
    if learn_handle:
        try:
            from persona import learn_from_account
            cfg = cfg_mod.load_config()
            cfg["persona"] = learn_from_account(engine.build_reader(), learn_handle.lstrip("@"))
            cfg_mod.save_config(cfg)
            _console(f"[learn] persona learned from @{learn_handle.lstrip('@')}")
        except Exception as e:
            _console(f"[learn] failed: {str(e)[:160]}")


# ── campaign control + console ────────────────────────────────────────────────
_CAMP = {"running": False, "stop": False}
_CON = {"buf": ""}


def _console(line: str):
    _CON["buf"] += time.strftime("[%H:%M:%S] ") + line + "\n"
    if len(_CON["buf"]) > 400000:
        _CON["buf"] = _CON["buf"][-300000:]


def start_campaign(clear: bool, continuous: bool = False):
    if _CAMP["running"]:
        return "already running"
    if clear:
        _CON["buf"] = ""
    cfg = cfg_mod.load_config()
    _CAMP.update(running=True, stop=False)
    live = "DRY-RUN" if cfg.get("dry_run", True) else "LIVE"
    mode = f"CONTINUOUS · {live}" if continuous else live
    _console(f"=== START · backend={cfg['actions']['backend']} · {mode} ===")

    def on_event(kind, message, data=None):
        _console(f"{kind}: {message}")

    def worker():
        try:
            if continuous:
                engine.run_continuous(cfg, on_event=on_event, dry_run=cfg.get("dry_run", True),
                                      stop=lambda: _CAMP["stop"])
            else:
                engine.run_campaign(cfg, on_event=on_event, dry_run=cfg.get("dry_run", True),
                                    stop=lambda: _CAMP["stop"])
        except Exception as e:
            _console(f"error: {str(e)[:200]}")
        _CAMP["running"] = False
        _console("=== finished ===")

    threading.Thread(target=worker, daemon=True).start()
    return "started"


def stop_campaign():
    if _CAMP["running"]:
        _CAMP["stop"] = True
        _console("=== stop requested ===")
    return "stopping"


# ── data builder (feeds the existing dashboard's /api/data contract) ──────────
def _ago(ts: int | None) -> str:
    if not ts:
        return "—"
    s = max(0, int(time.time()) - int(ts))
    if s < 60:
        return f"{s}с"
    if s < 3600:
        return f"{s // 60}м"
    if s < 86400:
        return f"{s // 3600}ч"
    return f"{s // 86400}д"


def _count_since(items, hours):
    cut = time.time() - hours * 3600
    return sum(1 for x in items if x.get("ts", 0) >= cut)


def _today_count(items):
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return sum(1 for x in items if x.get("ts", 0) >= start)


def _chart_24h(items):
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    labels, counts = [], []
    for i in range(23, -1, -1):
        h = now - timedelta(hours=i)
        lo = h.timestamp(); hi = lo + 3600
        labels.append(h.strftime("%H:00"))
        counts.append(sum(1 for x in items if lo <= x.get("ts", 0) < hi))
    return {"labels": labels, "counts": counts}


def _heatmap(items):
    days, grid = [], []
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for d in range(6, -1, -1):
        day = today - timedelta(days=d)
        days.append(day.strftime("%m-%d"))
        row = [0] * 24
        for x in items:
            dt = datetime.fromtimestamp(x.get("ts", 0))
            if dt.strftime("%m-%d") == day.strftime("%m-%d"):
                row[dt.hour] += 1
        grid.append(row)
    return days, grid


def build_data() -> dict:
    cfg = cfg_mod.load_config()
    hist = history._load()
    rl, fl = hist["reply_log"], hist["follow_log"]
    last_f = fl[-1]["ts"] if fl else None
    f_days, f_heat = _heatmap(fl)
    _, r_heat = _heatmap(rl)
    win_min = max(1, cfg["limits"].get("min_delay_sec", 30) // 60 or 1) * 30
    cap = cfg["follow"].get("active_follow_cap", 0) or 0
    tol = cfg["follow"].get("active_follow_tolerance_pct", 0) or 0
    stats = {
        "follows_total": len(hist["followed"]), "follows_today": _today_count(fl),
        "follows_24h": _count_since(fl, 24), "follows_7d": _count_since(fl, 168),
        "follows_30d": _count_since(fl, 720), "follows_window": _count_since(fl, 0.5),
        "window_max": cfg["follow"].get("max_per_run", 0), "window_min": 30,
        "follows_rate": round(_count_since(fl, 24) / 24, 1), "last_follow": _ago(last_f),
        "sources_used": len({x.get("source") for x in fl if x.get("source")}),
        "replies_total": len(hist["replied"]), "replies_today": _today_count(rl),
        "replies_24h": _count_since(rl, 24), "replies_7d": _count_since(rl, 168),
        "replies_30d": _count_since(rl, 720),
        "active_follows": len(hist["follow_active"]),
        "active_follow_cap": cap,
        "active_follow_tolerance_pct": tol,
        # auto-unfollow churn (now tracked)
        "unfollowers_total": len(hist["unfollow_log"]),
        "unfollows_24h": _count_since(hist["unfollow_log"], 24),
        # not tracked by this bot — shown as zero/—
        "backs_total": 0, "backs_today": 0, "conversion": "—",
        "followers_count": "—", "following_count": 0, "export_ago": "—", "export_today": True,
    }
    fmt = lambda ts: datetime.fromtimestamp(ts).strftime("%H:%M:%S")
    return {
        "updated": datetime.now().strftime("%H:%M:%S"),
        "bot_running": _CAMP["running"],
        "mode": f"{cfg['actions']['backend']} · {'LIVE' if not cfg.get('dry_run', True) else 'dry-run'}",
        "stats": stats,
        "replies": [{"ts": fmt(x["ts"]), "author": x.get("author", ""),
                     "text": x.get("text", ""), "url": x.get("url", "")} for x in rl[-60:]],
        "follows": [{"ts": fmt(x["ts"]), "handle": x.get("handle", ""),
                     "source": x.get("source", ""), "url": x.get("url", "")} for x in fl[-60:]],
        "backs": [], "unfollowers": [],
        "charts": {"follows_24h": _chart_24h(fl), "replies_24h": _chart_24h(rl),
                   "backs_24h": {"labels": [], "counts": []},
                   "followers_history": {"labels": [], "counts": []}},
        "heatmap": {"days": f_days, "follows": f_heat, "replies": r_heat},
    }


def build_bucket(typ: str, day: str, hour: int) -> list:
    items = history.follow_log() if typ == "follows" else history.reply_log()
    out = []
    for x in items:
        dt = datetime.fromtimestamp(x.get("ts", 0))
        if dt.strftime("%m-%d") == day and dt.hour == hour:
            if typ == "follows":
                out.append({"ts": dt.strftime("%H:%M:%S"), "handle": x.get("handle", ""),
                            "source": x.get("source", ""), "url": x.get("url", "")})
            else:
                out.append({"ts": dt.strftime("%H:%M:%S"), "author": x.get("author", ""),
                            "text": x.get("text", ""), "url": x.get("url", "")})
    return out


# ── HTTP server ───────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _qs(self):
        from urllib.parse import urlparse, parse_qs
        return parse_qs(urlparse(self.path).query)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/index.html", "/dashboard.html"):
            try:
                with open(HTML_FILE, encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(500, b"dashboard.html missing", "text/plain")
        elif p == "/api/data":
            self._send(200, build_data())
        elif p == "/api/config":
            self._send(200, current_config())
        elif p == "/api/console":
            off = int((self._qs().get("offset", ["0"])[0]) or 0)
            buf = _CON["buf"]
            if off > len(buf):
                off = 0
            self._send(200, {"text": buf[off:], "offset": len(buf)})
        elif p == "/api/bucket":
            q = self._qs()
            self._send(200, build_bucket(q.get("type", ["replies"])[0],
                                         q.get("day", [""])[0], int(q.get("hour", ["0"])[0])))
        elif p == "/api/accounts":
            self._send(200, accounts_payload())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/api/config":
            n = int(self.headers.get("Content-Length", 0) or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            save_config(body)
            self._send(200, {"ok": True})
        elif p in ("/api/start", "/api/restart"):
            qs = self._qs()
            clear = qs.get("clear", ["0"])[0] == "1"
            continuous = qs.get("continuous", ["0"])[0] == "1"
            if p == "/api/restart":
                stop_campaign(); time.sleep(0.5)
            self._send(200, {"status": start_campaign(clear, continuous)})
        elif p == "/api/stop":
            self._send(200, {"status": stop_campaign()})
        elif p == "/api/accounts":
            n = int(self.headers.get("Content-Length", 0) or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            self._send(200, accounts_action(body))
        else:
            self._send(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "8766")))
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"[DASHBOARD] up at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[DASHBOARD] stopped")


if __name__ == "__main__":
    main()
