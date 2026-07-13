"""Telegram control panel for the X auto-reply / auto-follow bot.

Drives the same engine + config.json as the CLI and dashboard. Raw Bot API over
long polling, routed through a proxy (Telegram is region-blocked). Campaigns run
in a background thread so the bot stays responsive and is stoppable.
"""
from __future__ import annotations

import html
import json
import os
import threading
import time

import requests

import winansi  # enables ANSI colours on Windows consoles (incl. bare Sandbox)

try:
    from tweet_sources import load_env
    load_env()
except Exception:
    pass

import config as cfg_mod
import history
import engine

BOT_TOKEN = (os.getenv("TG_BOT_TOKEN") or "").strip()
ALLOWED = {x for x in (os.getenv("TG_ALLOWED_USER") or "").replace(";", ",").replace(" ", ",").split(",") if x}
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
_PROXY = (os.getenv("TG_PROXY") or os.getenv("PROXY") or "").strip()
DIV = "━━━━━━━━━━━━━━━"

_STATE: dict[int, dict] = {}           # chat -> {panel_mid, awaiting}
_CAMP: dict[int, dict] = {}            # chat -> {thread, stop, lines, mid, running}


# ── Telegram transport (proxy + retry) ───────────────────────────────────────
def _new_session():
    s = requests.Session(); s.trust_env = False
    if _PROXY:
        s.proxies = {"http": _PROXY, "https": _PROXY}
    return s


_TG = _new_session()


def _reset():
    global _TG
    try:
        _TG.close()
    except Exception:
        pass
    _TG = _new_session()


def _api(method, **params):
    params = {k: v for k, v in params.items() if v is not None}
    try:
        return _TG.post(f"{API}/{method}", json=params, timeout=60).json()
    except Exception as e:
        print(f"[TG] {method} failed: {e}", flush=True)
        return {}


def _btn(text, data):
    return {"text": text, "callback_data": data}


def send(chat, text, buttons=None):
    kb = {"inline_keyboard": buttons} if buttons else None
    return _api("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=kb)


def edit(chat, mid, text, buttons=None):
    kb = {"inline_keyboard": buttons} if buttons else None
    return _api("editMessageText", chat_id=chat, message_id=mid, text=text,
                parse_mode="HTML", disable_web_page_preview=True, reply_markup=kb)


def answer_cb(cb_id, text=""):
    _api("answerCallbackQuery", callback_query_id=cb_id, text=text)


def panel(chat, text, buttons=None):
    st = _STATE.setdefault(chat, {})
    mid = st.get("panel_mid")
    kb = {"inline_keyboard": buttons or []}
    if mid:
        r = _api("editMessageText", chat_id=chat, message_id=mid, text=text,
                 parse_mode="HTML", disable_web_page_preview=True, reply_markup=kb)
        if r.get("ok") or "not modified" in str(r.get("description", "")).lower():
            return mid
    r = send(chat, text, buttons=buttons)
    st["panel_mid"] = (r.get("result") or {}).get("message_id")
    return st["panel_mid"]


def new_panel(chat):
    _STATE.setdefault(chat, {}).pop("panel_mid", None)


# ── config helpers ────────────────────────────────────────────────────────────
def _cfg():
    return cfg_mod.load_config()


def _save(cfg):
    cfg_mod.save_config(cfg)


# ── i18n (EN/RU) ──────────────────────────────────────────────────────────────
import tg_i18n


def t(chat, key, **kw):
    return tg_i18n.t(chat, key, **kw)


def _lang(chat):
    return tg_i18n.lang(chat)


def _set_lang(chat, lng):
    tg_i18n.set_lang(chat, lng)


def _yn(chat, b):
    return t(chat, "yn_on" if b else "yn_off")


# ── acting-account selection (profiles managed via accounts_store) ─────────────
import accounts_store
_ACTIVE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "active_account.json")


def _post_accts():
    from tweet_sources import post_accounts
    return post_accounts()


def _active_account():
    try:
        with open(_ACTIVE_FILE, encoding="utf-8") as f:
            name = (json.load(f).get("name") or "").strip()
        if name and any(lbl == name for lbl, _ in _post_accts()):
            return name
    except Exception:
        pass
    accts = _post_accts()
    return accts[0][0] if accts else None


def _set_account(name):
    try:
        with open(_ACTIVE_FILE, "w", encoding="utf-8") as f:
            json.dump({"name": name}, f)
    except Exception:
        pass


# ── menus ─────────────────────────────────────────────────────────────────────
def main_menu(chat):
    cfg = _cfg()
    backend = cfg["actions"]["backend"]
    dry = cfg.get("dry_run", True)
    h = history.stats()
    txt = "\n".join([
        t(chat, "main_title"), DIV,
        t(chat, "main_status", backend=backend, dry=t(chat, "on") if dry else t(chat, "off")),
        t(chat, "main_persona", persona=html.escape(cfg["persona"].get("name", "default"))),
        t(chat, "main_life", replied=h["replied"], followed=h["followed"]),
        "", t(chat, "main_hint"),
    ])
    panel(chat, txt, buttons=[
        [_btn(t(chat, "btn_dry"), "run:dry"), _btn(t(chat, "btn_live"), "run:live")],
        [_btn(t(chat, "btn_cont"), "run:cont")],
        [_btn(t(chat, "btn_account", acct=_active_account() or "—"), "menu:accounts")],
        [_btn(t(chat, "btn_settings"), "menu:settings"), _btn(t(chat, "btn_lang"), "lang:toggle")],
        [_btn(t(chat, "btn_stats"), "menu:stats")],
    ])


def account_menu(chat):
    active = _active_account()
    stored = {a["name"] for a in accounts_store.load()}
    rows = []
    for label, tok in _post_accts():
        mark = "✅ " if label == active else ""
        a = accounts_store.get(label)
        prox = " 🌐" if (a and a.get("proxy")) else ""
        sel = _btn(f"{mark}{label} · …{tok[-4:]}{prox}", f"acct:set:{label}")
        rows.append([sel, _btn("🗑", f"acct:del:{label}")] if label in stored else [sel])
    rows.append([_btn(t(chat, "btn_acct_add"), "acct:add")])
    rows.append([_btn(t(chat, "btn_back"), "menu:main")])
    panel(chat, t(chat, "acct_title"), buttons=rows)


def settings_menu(chat):
    cfg = _cfg()
    panel(chat, t(chat, "settings_title"), buttons=[
        [_btn(t(chat, "btn_backend", b=cfg["actions"]["backend"]), "set:backend")],
        [_btn(t(chat, "btn_headful", s=_yn(chat, cfg["actions"].get("headful", True))), "set:headful")],
        [_btn(t(chat, "btn_dryrun", s=_yn(chat, cfg.get("dry_run", True))), "set:dry")],
        [_btn(t(chat, "btn_persona"), "menu:persona")],
        [_btn(t(chat, "btn_targets"), "menu:targets")],
        [_btn(t(chat, "btn_lists"), "menu:lists")],
        [_btn(t(chat, "btn_follow_menu"), "menu:follow")],
        [_btn(t(chat, "btn_back"), "menu:main")],
    ])


def persona_menu(chat):
    cfg = _cfg(); p = cfg["persona"]
    learned = t(chat, "persona_learned", h=html.escape(p["learned_from"])) if p.get("learned_from") else ""
    txt = t(chat, "persona_title", name=html.escape(p.get("name", "default")),
            learned=learned, tone=html.escape(p.get("tone", ""))[:120])
    panel(chat, txt, buttons=[
        [_btn(t(chat, "btn_learn"), "ask:learn")],
        [_btn(t(chat, "btn_back"), "menu:settings")],
    ])


def targets_menu(chat):
    cfg = _cfg(); r = cfg["reply"]
    txt = t(chat, "targets_title",
            kw=html.escape(", ".join(r.get("keywords", [])) or "—"),
            ac=html.escape(", ".join(r.get("accounts", [])) or "—"),
            li=html.escape(", ".join(str(x) for x in r.get("list_ids", [])) or "—"),
            pc=r.get("parse_count", 8), rc=r.get("replies_context_count", 5),
            mv=r.get("min_views"), mf=r.get("min_faves"), mr=r.get("max_per_run"),
            en=_yn(chat, r.get("enabled", True)))
    panel(chat, txt, buttons=[
        [_btn(t(chat, "btn_keywords"), "ask:keywords"), _btn(t(chat, "btn_accounts"), "ask:accounts")],
        [_btn(t(chat, "btn_listids"), "ask:listids")],
        [_btn(t(chat, "btn_parsecount"), "ask:parse_count"),
         _btn(t(chat, "btn_repliesctx"), "ask:replies_context_count")],
        [_btn(t(chat, "btn_reply_toggle", s=_yn(chat, r.get("enabled", True))), "set:reply_enabled")],
        [_btn(t(chat, "btn_back"), "menu:settings")],
    ])


def lists_menu(chat):
    cfg = _cfg(); L = cfg["lists"]
    txt = t(chat, "lists_title",
            ban=html.escape(", ".join(L.get("banlist", [])) or "—"),
            allow=html.escape(", ".join(L.get("allowlist", [])) or "—"))
    panel(chat, txt, buttons=[
        [_btn(t(chat, "btn_banlist"), "ask:banlist"), _btn(t(chat, "btn_allowlist"), "ask:allowlist")],
        [_btn(t(chat, "btn_back"), "menu:settings")],
    ])


def follow_menu(chat):
    cfg = _cfg(); f = cfg["follow"]
    mode = t(chat, "follow_mode_rage") if f.get("rage_mode") else t(chat, "follow_mode_norm")
    try:
        tol = f"{float(f.get('active_follow_tolerance_pct', 0) or 0):g}"
    except Exception:
        tol = str(f.get("active_follow_tolerance_pct", 0) or 0)
    txt = t(chat, "follow_title",
            seeds=html.escape(", ".join(f.get("seed_accounts", [])) or "—"),
            ver=_yn(chat, f.get("prefer_verified", True)), mr=f.get("max_per_run"),
            mode=mode, auto=_yn(chat, f.get("auto_unfollow", True)),
            cap=f.get("active_follow_cap", 0) or 0, tol=tol,
            en=_yn(chat, f.get("enabled", True)))
    panel(chat, txt, buttons=[
        [_btn(t(chat, "btn_seeds"), "ask:seeds")],
        [_btn(t(chat, "btn_verified", s=_yn(chat, f.get("prefer_verified", True))), "set:prefer_verified")],
        [_btn(t(chat, "btn_rage", s=_yn(chat, f.get("rage_mode", False))), "set:rage_mode")],
        [_btn(t(chat, "btn_unfollow", s=_yn(chat, f.get("auto_unfollow", True))), "set:auto_unfollow")],
        [_btn(t(chat, "btn_follow_toggle", s=_yn(chat, f.get("enabled", True))), "set:follow_enabled")],
        [_btn(t(chat, "btn_back"), "menu:settings")],
    ])


def stats_menu(chat):
    cfg = _cfg(); h = history.stats()
    txt = t(chat, "stats_title", replied=h["replied"], followed=h["followed"],
            backend=cfg["actions"]["backend"],
            dry=t(chat, "on") if cfg.get("dry_run", True) else t(chat, "off_short"))
    panel(chat, txt, buttons=[[_btn(t(chat, "btn_back"), "menu:main")]])


# ── editable fields (text input) ──────────────────────────────────────────────
_ASK = {
    "learn": "🎓 Send an @account to learn its reply voice from:",
    "keywords": "✏️ Send keywords, comma-separated (e.g. <code>AI agents, Claude Code</code>):",
    "accounts": "✏️ Send target @accounts, comma-separated:",
    "banlist": "🚫 Send @handles to NEVER reply to, comma-separated:",
    "allowlist": "✅ Send @handles to ALWAYS reply to (positive), comma-separated:",
    "seeds": "👥 Send seed @accounts (we follow their followers), comma-separated:",
}


def _apply_input(chat, field, text):
    cfg = _cfg()
    if field == "acct_add":                      # "name | auth_token | proxy(optional)"
        import re as _re
        parts = [p.strip() for p in _re.split(r"[|\n]+", text)]
        name = parts[0] if parts else ""
        token = parts[1] if len(parts) > 1 else ""
        proxy = parts[2] if len(parts) > 2 else ""
        if not token:                            # single field → it's the token
            token, name = name, ""
        if not token:
            send(chat, t(chat, "acct_add_bad"))
            account_menu(chat); return
        saved = accounts_store.add(name, token, proxy)
        _set_account(saved)
        send(chat, t(chat, "acct_added", name=html.escape(saved), proxy=html.escape(proxy or "—")))
        account_menu(chat)
        return
    if field == "learn":
        handle = text.strip().lstrip("@").split()[0]
        panel(chat, f"🎓 learning persona from @{html.escape(handle)}…")
        try:
            from persona import learn_from_account
            reader = engine.build_reader()
            cfg["persona"] = learn_from_account(reader, handle)
            _save(cfg)
            persona_menu(chat)
        except Exception as e:
            panel(chat, f"⚠️ learn failed: <code>{html.escape(str(e)[:160])}</code>",
                  buttons=[[_btn("« back", "menu:persona")]])
        return
    if field in ("parse_count", "replies_context_count"):   # numeric UI-mode settings
        import re as _re
        m = _re.search(r"\d+", text)
        if m:
            cfg["reply"][field] = max(1, min(50, int(m.group())))
            _save(cfg)
        targets_menu(chat); return
    if field == "listids":                       # X List IDs (accept bare ids or full URLs)
        import re as _re
        ids = []
        for x in _re.split(r"[\s,]+", text):
            m = _re.search(r"(\d{5,})", x.strip())
            if m:
                ids.append(m.group(1))
        cfg["reply"]["list_ids"] = ids
        _save(cfg); targets_menu(chat); return
    items = [x.strip().lstrip("@") for x in text.replace("\n", ",").split(",") if x.strip()]
    dest = {"keywords": ("reply", "keywords"), "accounts": ("reply", "accounts"),
            "banlist": ("lists", "banlist"), "allowlist": ("lists", "allowlist"),
            "seeds": ("follow", "seed_accounts")}[field]
    cfg[dest[0]][dest[1]] = items
    _save(cfg)
    {"keywords": targets_menu, "accounts": targets_menu, "banlist": lists_menu,
     "allowlist": lists_menu, "seeds": follow_menu}[field](chat)


# ── campaign runner (threaded) ────────────────────────────────────────────────
def _camp_head(chat, c):
    if c.get("continuous"):
        return t(chat, "camp_cont")
    return t(chat, "camp_live") if c.get("live") else t(chat, "camp_dry")


def _render_camp(chat):
    c = _CAMP.get(chat) or {}
    head = _camp_head(chat, c)
    body = "\n".join(c.get("lines", [])[-16:])
    foot = "" if c.get("running") else f"\n\n<b>{t(chat, 'finished')}</b>"
    btns = ([[_btn(t(chat, "btn_stop"), "run:stop")]] if c.get("running")
            else [[_btn(t(chat, "btn_menu"), "menu:main")]])
    edit(chat, c["mid"], f"{head}\n{DIV}\n{body}{foot}", btns)


def start_campaign(chat, live, continuous=False):
    if (_CAMP.get(chat) or {}).get("running"):
        answer_cb_safe(chat); return
    new_panel(chat)
    c0 = {"live": live, "continuous": continuous}
    r = send(chat, _camp_head(chat, c0) + f"\n{DIV}\n{t(chat, 'starting')}")
    mid = (r.get("result") or {}).get("message_id")
    c = {"live": live, "continuous": continuous, "lines": [], "mid": mid,
         "running": True, "stop": False, "last": 0.0}
    _CAMP[chat] = c

    def on_event(kind, message, data=None):
        icon = {"phase": "⏳", "info": "ℹ️", "reply_planned": "💬", "replied": "✅",
                "follow_planned": "👤", "followed": "✅", "unfollow_planned": "👋",
                "unfollowed": "➖", "skip": "▫️", "error": "⚠️",
                "wait": "💤", "done": "🏁"}.get(kind, "·")
        c["lines"].append(f"{icon} {html.escape(message)[:180]}")
        now = time.time()
        if kind in ("phase", "done", "replied", "followed", "unfollowed", "error") or now - c["last"] > 1.5:
            c["last"] = now
            try:
                _render_camp(chat)
            except Exception:
                pass

    def worker():
        try:
            runner = engine.run_continuous if continuous else engine.run_campaign
            runner(_cfg(), on_event=on_event, dry_run=not live,
                   post_label=_active_account(), stop=lambda: c["stop"])
        except Exception as e:
            c["lines"].append(f"⚠️ {html.escape(str(e)[:180])}")
        c["running"] = False
        try:
            _render_camp(chat)
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()


def answer_cb_safe(chat):
    pass


# ── dispatch ──────────────────────────────────────────────────────────────────
def _allowed(uid):
    return not ALLOWED or str(uid) in ALLOWED


def handle_message(msg):
    chat = msg["chat"]["id"]
    if not _allowed((msg.get("from") or {}).get("id")):
        return
    text = (msg.get("text") or "").strip()
    if text in ("/start", "/menu"):
        _STATE[chat] = {}; new_panel(chat); main_menu(chat); return
    awaiting = _STATE.get(chat, {}).get("awaiting")
    if awaiting and text:
        _STATE[chat]["awaiting"] = None
        _apply_input(chat, awaiting, text)
        return
    if text:
        send(chat, t(chat, "send_start"))


_MENUS = {"main": main_menu, "settings": settings_menu, "persona": persona_menu,
          "targets": targets_menu, "lists": lists_menu, "follow": follow_menu,
          "stats": stats_menu, "accounts": account_menu}


def handle_callback(cb):
    chat = cb["message"]["chat"]["id"]
    if not _allowed((cb.get("from") or {}).get("id")):
        answer_cb(cb["id"]); return
    data = cb.get("data", "")
    answer_cb(cb["id"])
    if data.startswith("menu:"):
        _MENUS[data.split(":", 1)[1]](chat)
    elif data == "lang:toggle":
        _set_lang(chat, "ru" if _lang(chat) == "en" else "en")
        main_menu(chat)
    elif data.startswith("ask:"):
        field = data.split(":", 1)[1]
        _STATE.setdefault(chat, {})["awaiting"] = field
        panel(chat, t(chat, "ask_" + field), buttons=[[_btn(t(chat, "btn_cancel"), "menu:settings")]])
    elif data == "run:dry":
        start_campaign(chat, live=False)
    elif data == "run:live":
        start_campaign(chat, live=True)
    elif data == "run:cont":
        start_campaign(chat, live=True, continuous=True)
    elif data == "run:stop":
        if _CAMP.get(chat):
            _CAMP[chat]["stop"] = True
            answer_cb(cb["id"], "stopping…")
    elif data.startswith("acct:set:"):
        _set_account(data.split(":", 2)[2]); main_menu(chat)
    elif data == "acct:add":
        _STATE.setdefault(chat, {})["awaiting"] = "acct_add"
        panel(chat, t(chat, "acct_add_prompt"),
              buttons=[[_btn(t(chat, "btn_cancel"), "menu:accounts")]])
    elif data.startswith("acct:del:"):
        accounts_store.remove(data.split(":", 2)[2]); account_menu(chat)
    elif data.startswith("set:"):
        _toggle(chat, data.split(":", 1)[1])


def _toggle(chat, what):
    cfg = _cfg()
    if what == "backend":
        cfg["actions"]["backend"] = "cloak" if cfg["actions"]["backend"] == "api" else "api"
        _save(cfg); settings_menu(chat)
    elif what == "headful":
        cfg["actions"]["headful"] = not cfg["actions"].get("headful", True)
        _save(cfg); settings_menu(chat)
    elif what == "dry":
        cfg["dry_run"] = not cfg.get("dry_run", True); _save(cfg); settings_menu(chat)
    elif what == "reply_enabled":
        cfg["reply"]["enabled"] = not cfg["reply"].get("enabled", True); _save(cfg); targets_menu(chat)
    elif what == "follow_enabled":
        cfg["follow"]["enabled"] = not cfg["follow"].get("enabled", True); _save(cfg); follow_menu(chat)
    elif what == "prefer_verified":
        cfg["follow"]["prefer_verified"] = not cfg["follow"].get("prefer_verified", True); _save(cfg); follow_menu(chat)
    elif what == "rage_mode":
        cfg["follow"]["rage_mode"] = not cfg["follow"].get("rage_mode", False); _save(cfg); follow_menu(chat)
    elif what == "auto_unfollow":
        cfg["follow"]["auto_unfollow"] = not cfg["follow"].get("auto_unfollow", True); _save(cfg); follow_menu(chat)


def main():
    if not BOT_TOKEN:
        print("[TG] no TG_BOT_TOKEN set"); return
    print(f"[TG] reply-bot connecting via {('proxy ' + _PROXY) if _PROXY else 'direct'}…", flush=True)
    while True:
        me = _api("getMe")
        if me.get("ok"):
            print(f"[TG] reply-bot @{me['result'].get('username')} up. allowed: {', '.join(sorted(ALLOWED)) or 'ANY'}", flush=True)
            _api("setMyCommands", commands=[
                {"command": "start", "description": "🤖 Control panel"},
            ])
            break
        print("[TG] can't reach Telegram (proxy/VPN?) — retry 15s…", flush=True)
        time.sleep(15)
    offset = None
    while True:
        try:
            r = _TG.get(f"{API}/getUpdates", params={"offset": offset, "timeout": 25}, timeout=35)
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                try:
                    if "message" in upd:
                        handle_message(upd["message"])
                    elif "callback_query" in upd:
                        handle_callback(upd["callback_query"])
                except Exception as e:
                    print(f"[TG] handler error: {e}", flush=True)
        except Exception:
            _reset(); time.sleep(3)


if __name__ == "__main__":
    main()
