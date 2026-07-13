"""Lightweight EN/RU i18n for the reply-bot Telegram UI (mirrors the post bot's
tg_i18n). `t(chat, key, **kw)` returns the localized string with {div} auto-filled;
per-chat language persists to lang.json. Toggle via the 🌐 button (lang:toggle)."""
from __future__ import annotations

import json
import os

_DIR = os.path.dirname(os.path.abspath(__file__))
_LANG_FILE = os.path.join(_DIR, "lang.json")
_DIV = "━━━━━━━━━━━━━━━"
_DEFAULT = (os.getenv("TG_LANG", "en") or "en").strip().lower()

LANGS = {
    "en": {
        # main
        "main_title": "🤖 <b>X REPLY &amp; FOLLOW BOT</b>",
        "main_status": "backend: <b>{backend}</b>  ·  dry-run: <b>{dry}</b>",
        "main_persona": "persona: <b>{persona}</b>",
        "main_life": "lifetime: {replied} replies · {followed} follows",
        "main_hint": "▶️ Dry-run = plan only · 🚀 Live = actually act",
        "btn_dry": "▶️ Run dry-run", "btn_live": "🚀 Run live",
        "btn_cont": "🔁 Continuous (live, 1 browser)",
        "btn_account": "🔑 Account: {acct}", "btn_settings": "⚙️ Settings",
        "btn_stats": "📊 Stats", "btn_lang": "🌐 RU",
        # account
        "acct_title": "🔑 <b>Acting account</b>\n{div}\nWhich account replies/follows on X? 👇\n🌐 = has its own proxy",
        "btn_acct_add": "➕ Add profile",
        "acct_add_prompt": ("➕ <b>Add a profile</b>\n{div}\nSend one message:\n"
                            "<code>name | auth_token | proxy</code>\n\nproxy is optional (blank = global)."),
        "acct_added": "✅ Profile <b>{name}</b> added (proxy: {proxy}) and selected.",
        "acct_add_bad": "⚠️ Need at least an auth_token.",
        # settings
        "settings_title": "⚙️ <b>Settings</b>\n{div}\nTap to edit 👇",
        "btn_backend": "🔧 Backend: {b}", "btn_dryrun": "🧪 Dry-run: {s}",
        "btn_headful": "🖥 Visible browser (cloak): {s}",
        "btn_persona": "✍️ Persona", "btn_targets": "🎯 Reply targets",
        "btn_lists": "🚫 Ban / ✅ Allow lists", "btn_follow_menu": "👥 Follow seeds",
        # persona
        "persona_title": "✍️ <b>Persona</b>\n{div}\nname: <b>{name}</b>{learned}\ntone: <i>{tone}</i>\n\n"
                         "Note: replies use the built-in proven voice. Learning sets samples/tone for future tuning.",
        "persona_learned": " (learned from @{h})",
        "btn_learn": "🎓 Learn from an account",
        # targets
        "targets_title": ("🎯 <b>Reply targets</b>\n{div}\nkeywords: <code>{kw}</code>\n"
                          "accounts: <code>{ac}</code>\nX lists: <code>{li}</code>\n"
                          "UI mode: parse {pc}/list · {rc} replies as context\n"
                          "min views: {mv} · min faves: {mf} · max/run: {mr}\n"
                          "reply enabled: {en}"),
        "btn_keywords": "✏️ Keywords", "btn_accounts": "✏️ Accounts",
        "btn_listids": "📋 X Lists (ids)",
        "btn_parsecount": "📋 Parse N/list", "btn_repliesctx": "💬 Replies ctx",
        "btn_reply_toggle": "reply: {s}",
        # lists
        "lists_title": ("🚫 <b>Ban</b> / ✅ <b>Allow</b>\n{div}\nbanlist (never): <code>{ban}</code>\n"
                        "allowlist (always, positive): <code>{allow}</code>"),
        "btn_banlist": "✏️ Banlist", "btn_allowlist": "✏️ Allowlist",
        # follow
        "follow_title": ("👥 <b>Follow</b>\n{div}\nseed accounts (follow their followers):\n<code>{seeds}</code>\n"
                         "prefer verified: {ver} · max/run: {mr}\nmode: <b>{mode}</b> · auto-unfollow: {auto}\n"
                         "active cap: {cap} ±{tol}%\nfollow enabled: {en}"),
        "follow_mode_rage": "🔥 RAGE", "follow_mode_norm": "normal (cooldown batches)",
        "btn_seeds": "✏️ Seed accounts", "btn_verified": "verified-only: {s}",
        "btn_rage": "🔥 RAGE mode: {s}", "btn_unfollow": "auto-unfollow: {s}",
        "btn_follow_toggle": "follow: {s}",
        # stats
        "stats_title": ("📊 <b>Stats</b>\n{div}\nlifetime replies: <b>{replied}</b>\n"
                        "lifetime follows: <b>{followed}</b>\nbackend: {backend} · dry-run: {dry}"),
        # ask prompts
        "ask_learn": "🎓 Send an @account to learn its reply voice from:",
        "ask_keywords": "✏️ Send keywords, comma-separated (e.g. <code>AI agents, Claude Code</code>):",
        "ask_accounts": "✏️ Send target @accounts, comma-separated:",
        "ask_listids": ("📋 Send X List IDs (the digits from <code>x.com/i/lists/&lt;id&gt;</code>), "
                        "comma-separated. Full URLs are fine too — we extract the id."),
        "ask_parse_count": "📋 How many tweets to parse per list (UI mode)? Send a number (1–50):",
        "ask_replies_context_count": "💬 How many replies to scrape as context (UI mode)? Send a number (0–50):",
        "ask_banlist": "🚫 Send @handles to NEVER reply to, comma-separated:",
        "ask_allowlist": "✅ Send @handles to ALWAYS reply to (positive), comma-separated:",
        "ask_seeds": "👥 Send seed @accounts (we follow their followers), comma-separated:",
        # campaign / common
        "camp_dry": "▶️ <b>Dry-run</b>", "camp_live": "🚀 <b>LIVE campaign</b>",
        "camp_cont": "🔁 <b>Continuous campaign</b>", "starting": "starting…",
        "finished": "— finished —", "btn_stop": "⏹ Stop", "btn_menu": "« menu",
        "btn_back": "« back", "btn_cancel": "« cancel",
        "send_start": "Send /start for the control panel.",
        "yn_on": "✅ on", "yn_off": "▫️ off", "on": "on", "off": "OFF (live)", "off_short": "OFF",
    },
    "ru": {
        "main_title": "🤖 <b>X РЕПЛАИ И ПОДПИСКИ</b>",
        "main_status": "бэкенд: <b>{backend}</b>  ·  dry-run: <b>{dry}</b>",
        "main_persona": "персона: <b>{persona}</b>",
        "main_life": "всего: {replied} реплаев · {followed} подписок",
        "main_hint": "▶️ Dry-run = только план · 🚀 Live = реально действовать",
        "btn_dry": "▶️ Прогон (план)", "btn_live": "🚀 Запуск live",
        "btn_cont": "🔁 Непрерывно (live, 1 браузер)",
        "btn_account": "🔑 Аккаунт: {acct}", "btn_settings": "⚙️ Настройки",
        "btn_stats": "📊 Статы", "btn_lang": "🌐 EN",
        "acct_title": "🔑 <b>Рабочий аккаунт</b>\n{div}\nС какого аккаунта реплаить/подписываться? 👇\n🌐 = свой прокси",
        "btn_acct_add": "➕ Добавить профиль",
        "acct_add_prompt": ("➕ <b>Добавить профиль</b>\n{div}\nОтправь одним сообщением:\n"
                            "<code>имя | auth_token | прокси</code>\n\nпрокси опционально (пусто = общий)."),
        "acct_added": "✅ Профиль <b>{name}</b> добавлен (прокси: {proxy}) и выбран.",
        "acct_add_bad": "⚠️ Нужен хотя бы auth_token.",
        "settings_title": "⚙️ <b>Настройки</b>\n{div}\nЖми для изменения 👇",
        "btn_backend": "🔧 Бэкенд: {b}", "btn_dryrun": "🧪 Dry-run: {s}",
        "btn_headful": "🖥 Видимый браузер (cloak): {s}",
        "btn_persona": "✍️ Персона", "btn_targets": "🎯 Цели реплаев",
        "btn_lists": "🚫 Бан / ✅ Аллоу списки", "btn_follow_menu": "👥 Сиды подписок",
        "persona_title": "✍️ <b>Персона</b>\n{div}\nимя: <b>{name}</b>{learned}\nтон: <i>{tone}</i>\n\n"
                         "Прим.: реплаи используют встроенный проверенный голос. Обучение задаёт примеры/тон на будущее.",
        "persona_learned": " (выучена с @{h})",
        "btn_learn": "🎓 Выучить с аккаунта",
        "targets_title": ("🎯 <b>Цели реплаев</b>\n{div}\nключевые слова: <code>{kw}</code>\n"
                          "аккаунты: <code>{ac}</code>\nX-листы: <code>{li}</code>\n"
                          "UI-режим: парсить {pc}/лист · {rc} реплаев в контекст\n"
                          "мин. просмотров: {mv} · мин. лайков: {mf} · макс/прогон: {mr}\n"
                          "реплаи включены: {en}"),
        "btn_keywords": "✏️ Ключевые слова", "btn_accounts": "✏️ Аккаунты",
        "btn_listids": "📋 X-листы (id)",
        "btn_parsecount": "📋 Парсить N/лист", "btn_repliesctx": "💬 Реплаи в контекст",
        "btn_reply_toggle": "реплаи: {s}",
        "lists_title": ("🚫 <b>Бан</b> / ✅ <b>Аллоу</b>\n{div}\nбанлист (никогда): <code>{ban}</code>\n"
                        "аллоулист (всегда, позитив): <code>{allow}</code>"),
        "btn_banlist": "✏️ Банлист", "btn_allowlist": "✏️ Аллоулист",
        "follow_title": ("👥 <b>Подписки</b>\n{div}\nсид-аккаунты (фоллоу их подписчиков):\n<code>{seeds}</code>\n"
                         "только verified: {ver} · макс/прогон: {mr}\nрежим: <b>{mode}</b> · авто-анфоллоу: {auto}\n"
                         "активный кап: {cap} ±{tol}%\nподписки включены: {en}"),
        "follow_mode_rage": "🔥 RAGE", "follow_mode_norm": "обычный (батчи по кулдауну)",
        "btn_seeds": "✏️ Сид-аккаунты", "btn_verified": "только verified: {s}",
        "btn_rage": "🔥 RAGE-режим: {s}", "btn_unfollow": "авто-анфоллоу: {s}",
        "btn_follow_toggle": "подписки: {s}",
        "stats_title": ("📊 <b>Статистика</b>\n{div}\nвсего реплаев: <b>{replied}</b>\n"
                        "всего подписок: <b>{followed}</b>\nбэкенд: {backend} · dry-run: {dry}"),
        "ask_learn": "🎓 Пришли @аккаунт, с которого выучить голос реплаев:",
        "ask_keywords": "✏️ Пришли ключевые слова через запятую (напр. <code>AI agents, Claude Code</code>):",
        "ask_accounts": "✏️ Пришли целевые @аккаунты через запятую:",
        "ask_listids": ("📋 Пришли ID X-листов (цифры из <code>x.com/i/lists/&lt;id&gt;</code>) через запятую. "
                        "Можно и полными ссылками — id вытащу сам."),
        "ask_parse_count": "📋 Сколько твитов парсить с листа (UI-режим)? Пришли число (1–50):",
        "ask_replies_context_count": "💬 Сколько реплаев брать в контекст (UI-режим)? Пришли число (0–50):",
        "ask_banlist": "🚫 Пришли @хэндлы, которым НИКОГДА не реплаить, через запятую:",
        "ask_allowlist": "✅ Пришли @хэндлы, которым ВСЕГДА реплаить (позитив), через запятую:",
        "ask_seeds": "👥 Пришли сид-@аккаунты (фоллоу их подписчиков), через запятую:",
        "camp_dry": "▶️ <b>Прогон (план)</b>", "camp_live": "🚀 <b>LIVE кампания</b>",
        "camp_cont": "🔁 <b>Непрерывная кампания</b>", "starting": "запуск…",
        "finished": "— завершено —", "btn_stop": "⏹ Стоп", "btn_menu": "« меню",
        "btn_back": "« назад", "btn_cancel": "« отмена",
        "send_start": "Отправь /start для панели управления.",
        "yn_on": "✅ вкл", "yn_off": "▫️ выкл", "on": "вкл", "off": "ВЫКЛ (live)", "off_short": "ВЫКЛ",
    },
}


def _load() -> dict:
    try:
        with open(_LANG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def lang(chat) -> str:
    v = _load().get(str(chat), _DEFAULT)
    return v if v in LANGS else "en"


def set_lang(chat, lng) -> None:
    d = _load()
    d[str(chat)] = lng if lng in LANGS else "en"
    try:
        with open(_LANG_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f)
    except Exception:
        pass


def t(chat, key, **kw) -> str:
    s = LANGS.get(lang(chat), LANGS["en"]).get(key) or LANGS["en"].get(key, key)
    kw.setdefault("div", _DIV)
    try:
        return s.format(**kw)
    except Exception:
        return s
