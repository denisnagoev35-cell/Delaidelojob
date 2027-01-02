#!/usr/bin/env python3
"""Бот-приманка «Зарплаты HoReCa» для канала @delaidelojob.

Работает на чистом Python 3.10+ без сторонних библиотек: long polling Bot API,
данные в SQLite. Настройки берутся из файла окружения (см. ddbot.env.example).
"""
import html
import hashlib
import secrets
import http.client
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.parse

import max_dialogs as MX
import threading
from contextvars import ContextVar
import anketa as AN
import digest as DG
import invite as IV
import podbor as PB
import posting as PO
import remind as RM
import zp as ZP
import salary_compare as RC
import schools as SC
import school_demo as SD
import graduate as GR
import texts as T
import ymconv as YM
import membership as MB
import retention as RT
import weekly as WK
import channel_analytics as CA
import mail_audit as MA
import delivery as DL
import reposts as RP

log = logging.getLogger("ddbot")

TOKEN = os.environ.get("BOT_TOKEN", "")
CHANNEL = os.environ.get("CHANNEL", "@delaidelojob")
CHANNEL_INVITE = os.environ.get("CHANNEL_INVITE", T.CHANNEL_URL_FALLBACK)
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DB_PATH = os.environ.get("DB_PATH", "ddbot.sqlite3")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "delaidelo24bot")  # уточняется через getMe при старте

HASHTAG_RE = re.compile(r"#[0-9A-Za-zА-Яа-яЁё_]+")
# «Вакансия закрыта», «ЗАКРЫТО», «неактуально». Не «после закрытия» и не просто ❌ — его ставят для красоты
CLOSED_RE = re.compile(r"\bзакрыт[аоы]?\b|неактуальн|набор (?:закрыт|заверш)", re.IGNORECASE)


def is_closed(text):
    return 1 if CLOSED_RE.search((text or "")[:200]) else 0
SOURCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# С сайта /zarplata/: к метке источника дописаны профессия и опыт — «ya_123-kalyan-1to3», «vk_ads_bot-bar-none».
# Бот не спрашивает их заново: остаётся выбрать район, и сразу результат.
PRESET_RE = re.compile(r"^(.*)-([a-z]+)-(none|lt1|1to3|gt3)$")
SITE_ENTRY_RE = re.compile(r"^(site_(?:geo|salary)_[a-z0-9_]{1,39})(?:-(podbor|salary))?$")
SITE_PLACES = {"site_geo_klin": "Клин", "site_geo_vysokovsk": "Высоковск",
               "site_geo_vidnoe": "Видное", "site_geo_moskva": "msk",
               **{"site_geo_moskva_" + district: "msk" for district in
                  "cao nao sao svao szao tao vao yuao yuvao yuzao zao zelao".split()}}


# ---------- Telegram API ----------

class TgError(Exception):
    pass


class TgBlocked(TgError):
    """Telegram explicitly reports that the recipient blocked the bot."""
    pass


class TgUncertain(TgError):
    """Telegram may have accepted a non-idempotent request, but no reply was confirmed."""
    pass


# Подключение к api.telegram.org: перебираем адреса (IPv6 и IPv4) с коротким таймаутом
# и запоминаем тот, что ответил. Так один «висящий» адрес не тормозит бота.
CONNECT_TIMEOUT = float(os.environ.get("CONNECT_TIMEOUT", "4"))
PREFER = os.environ.get("PREFER_IP", "")  # "4" или "6" — если нужно жёстко
_good = {"family": None}


class FastHTTPS(http.client.HTTPSConnection):
    def connect(self):
        infos = socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_STREAM)
        fam_pref = {"4": socket.AF_INET, "6": socket.AF_INET6}.get(PREFER) or _good["family"]
        if fam_pref:
            infos.sort(key=lambda i: 0 if i[0] == fam_pref else 1)
        last = None
        for fam, typ, proto, _, sa in infos:
            sock = socket.socket(fam, typ, proto)
            sock.settimeout(CONNECT_TIMEOUT)
            try:
                sock.connect(sa)
            except OSError as e:
                last = e
                sock.close()
                continue
            if _good["family"] != fam:
                log.info("connected via %s", "IPv6" if fam == socket.AF_INET6 else "IPv4")
                _good["family"] = fam
            sock.settimeout(self.timeout)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            return
        raise last or OSError("no address")


_conns = {}


def _conn(kind, timeout):
    kind = (threading.get_ident(), kind)
    c = _conns.get(kind)
    if c is None:
        c = FastHTTPS("api.telegram.org", timeout=timeout)
        _conns[kind] = c
    c.timeout = timeout
    if c.sock is not None:
        c.sock.settimeout(timeout)
    return c


def tg(method, **params):
    """Вызов Bot API по постоянному соединению (без нового TLS на каждый запрос)."""
    body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
    kind = "poll" if method == "getUpdates" else "api"
    timeout = params.get("timeout", 0) + 15
    path = f"/bot{TOKEN}/{method}"
    attempts = 4
    non_idempotent = method.startswith(("send", "forward", "copy")) or method == "createChatInviteLink"
    for attempt in range(1, attempts + 1):
        c = _conn(kind, timeout)
        started = False
        try:
            # Connection failure before a request is sent is safe to retry.
            if c.sock is None:
                c.connect()
            started = True
            c.request("POST", path, body=body, headers={"Content-Type": "application/json"})
            r = c.getresponse()
            raw = r.read()
            break
        except (OSError, http.client.HTTPException) as e:
            c.close()
            _conns.pop((threading.get_ident(), kind), None)
            # Sending another request after a lost response can make a duplicate.
            if non_idempotent and started:
                raise TgUncertain(f"{method}: confirmation lost ({e.__class__.__name__})") from e
            if attempt == attempts:
                raise TgError(f"{method}: {e.__class__.__name__}: {e}") from e
            log.warning("%s: %s, повтор %s", method, e.__class__.__name__, attempt)
            time.sleep(min(attempt, 3))
    try:
        res = json.loads(raw.decode())
        if not isinstance(res,dict) or "ok" not in res:
            raise ValueError("unexpected response")
    except (ValueError, UnicodeError) as e:
        cls = TgUncertain if non_idempotent else TgError
        raise cls(f"{method}: bad response") from e
    if not res.get("ok"):
        description = res.get("description") or ""
        cls = TgBlocked if (res.get("error_code") == 403 and method.startswith("send")
                            and "bot was blocked by the user" in description.lower()) else TgError
        raise cls(f"{method}: {description}")
    if "result" not in res:
        cls = TgUncertain if non_idempotent else TgError
        raise cls(f"{method}: missing result")
    return res["result"]


def kb(rows):
    """rows: [[(text, 'cb:...') | (text, 'https://...')], ...]"""
    out = []
    for row in rows:
        line = []
        for text, target in row:
            if target.startswith("http"):
                line.append({"text": text, "url": target})
            else:
                line.append({"text": text, "callback_data": target})
        out.append(line)
    return {"inline_keyboard": out}


def send(chat_id, text, markup=None):
    return tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
              disable_web_page_preview=True, reply_markup=markup)


_menu_input = ContextVar("menu_input", default=None)


def after_input(msg, fn, *args):
    """Move only the current interactive prompt, never unrelated broadcasts."""
    uid = msg["from"]["id"]
    marker = _menu_input.set((uid, msg.get("message_id")) if msg["chat"]["id"] == uid else None)
    try:
        return fn(*args)
    finally:
        _menu_input.reset(marker)


def remove_prompt(uid, mid):
    if not mid or uid <= 0:
        return
    try:
        tg("deleteMessage",chat_id=uid,message_id=mid)
    except TgError:
        log.info("Could not remove old private prompt")


def edit(chat_id, message_id, text, markup=None, *, strict=False):
    if not message_id:
        return send(chat_id, text, markup)
    entry = _menu_input.get()
    if entry and entry[0] == chat_id and entry[1] and message_id < entry[1] and markup:
        sent = send(chat_id,text,markup)
        if isinstance(sent,dict) and sent.get("message_id",0)>entry[1]:
            remove_prompt(chat_id,message_id)
        return sent
    try:
        return tg("editMessageText", chat_id=chat_id, message_id=message_id, text=text,
                  parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup)
    except TgError as e:
        if "message is not modified" in str(e):
            return None
        if strict and not any(reason in str(e).lower() for reason in
                              ("message to edit not found", "message can't be edited", "message can not be edited")):
            raise
        # сообщение слишком старое или удалено — пришлём новое
        return send(chat_id, text, markup)


# ---------- база ----------

def db_connect(path=None):
    con = sqlite3.connect(path or DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY, source TEXT, first_seen INTEGER, last_seen INTEGER,
      profession TEXT, region TEXT, exp TEXT, subscribed INTEGER DEFAULT 0, sub_at INTEGER);
    CREATE TABLE IF NOT EXISTS events(
      ts INTEGER, user_id INTEGER, type TEXT, data TEXT);
    CREATE TABLE IF NOT EXISTS posts(
      message_id INTEGER PRIMARY KEY, date INTEGER, text TEXT, tags TEXT, closed INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
    """)
    con.commit()
    PB.db_init(con)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS subs(
      user_id INTEGER PRIMARY KEY, query TEXT, active INTEGER DEFAULT 1, created INTEGER,
      day TEXT, sent_today INTEGER DEFAULT 0, ping_at INTEGER);
    CREATE TABLE IF NOT EXISTS sub_queue(user_id INTEGER, message_id INTEGER, ts INTEGER,
      PRIMARY KEY(user_id, message_id));
    """)
    for tbl, col in (("subs", "paused_at INTEGER"), ("users", "member INTEGER"), ("users", "member_at INTEGER")):
        try:
            con.execute(f"ALTER TABLE {tbl} ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass   # колонка уже есть
    con.executescript(AN.SCHEMA)
    con.executescript(YM.SCHEMA)
    con.executescript(RM.SCHEMA)
    con.executescript(PO.SCHEMA)
    con.executescript(IV.SCHEMA)
    IV.migrate_rewards(con)
    con.executescript(MB.SCHEMA)
    con.executescript(SC.SCHEMA)
    con.executescript(SD.SCHEMA)
    con.executescript(GR.SCHEMA)
    # Keep channel-only events out of referral and reminder eligibility queries.
    con.execute("""CREATE TABLE IF NOT EXISTS channel_only_events(
        ts INTEGER, user_id INTEGER, member INTEGER, PRIMARY KEY(ts,user_id,member))""")
    con.execute("INSERT OR IGNORE INTO state(key,value) VALUES('channel_stats_since',?)",
                (str(int(time.time())),))
    con.executescript(DL.SCHEMA)
    con.executescript(WK.SCHEMA)
    MB.migrate(con)
    DL.recover(con)
    AN.recover_publications(con)
    PO.recover_publications(con)
    RM.recover(con)
    con.commit()
    return con


def touch_user(con, uid, source=None):
    now = int(time.time())
    row = con.execute("SELECT id, source FROM users WHERE id=?", (uid,)).fetchone()
    if row is None:
        con.execute("INSERT INTO users(id, source, first_seen, last_seen) VALUES(?,?,?,?)",
                    (uid, source or "direct", now, now))
    else:
        # источник запоминаем по первому заходу, чтобы не перебивать статистику
        if source and row["source"] == "direct" and not con.execute("SELECT 1 FROM membership WHERE user_id=? AND baseline_at IS NOT NULL", (uid,)).fetchone():
            con.execute("UPDATE users SET source=? WHERE id=?", (source, uid))
        con.execute("UPDATE users SET last_seen=? WHERE id=?", (now, uid))
    con.commit()


def event(con, uid, kind, data=""):
    con.execute("INSERT INTO events VALUES(?,?,?,?)", (int(time.time()), uid, kind, data))
    con.commit()


def set_user(con, uid, **fields):
    for k, v in fields.items():
        con.execute(f"UPDATE users SET {k}=? WHERE id=?", (v, uid))
    con.commit()


def get_user(con, uid):
    return con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


def save_post(con, post):
    text = post.get("text") or post.get("caption") or ""
    if not text.strip():   # диагностика: что прислал Telegram вместо текста
        log.warning("post %s без текста, поля: %s", post.get("message_id"),
                    ", ".join(sorted(k for k in post if k not in ("chat", "sender_chat", "date", "message_id"))))
    tags = " ".join(sorted({t.lower() for t in HASHTAG_RE.findall(text)}))
    closed = is_closed(text)
    con.execute("INSERT INTO posts(message_id, date, text, tags, closed) VALUES(?,?,?,?,?) "
                "ON CONFLICT(message_id) DO UPDATE SET text=excluded.text, tags=excluded.tags, "
                "closed=excluded.closed",
                (post["message_id"], post.get("date", int(time.time())), text, tags, closed))
    # Both scheduled and incoming channel posts are analysed before the next gh_tick.
    con.execute("INSERT OR REPLACE INTO state(key,value) VALUES('zp_pending','1')")
    con.commit()


# Дополнительные хэштеги профессии (основной — в texts.py, поле tag)
ALT_TAGS = {"hostess": ["#администратор", "#админ"], "kalyan": ["#км", "#пкм"]}


def fresh_vacancies(con, tag, limit=3, max_age_days=21, alt=()):
    since = int(time.time()) - max_age_days * 86400
    rows = con.execute("""SELECT p.message_id,p.text,p.tags,p.date,v.* FROM posts p
                       LEFT JOIN vac v USING(message_id) WHERE p.closed=0 AND p.date>=?
                       ORDER BY p.date DESC,p.message_id DESC""", (since,))
    out, seen = [], set()
    for r in rows:
        if PB.offer_expired(r):
            continue
        tags = (r["tags"] or "").split()
        if tag.lower() in tags or any(a in tags for a in alt):
            key = RP.key(r)
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        if len(out) >= limit:
            break
    return out


# ---------- логика ----------

def channel_username():
    return CHANNEL[1:] if CHANNEL.startswith("@") else None


def warn_no_text(post):
    """Фото без подписи — чаще всего подпись длиннее 1024 знаков (Premium): бот её не получает.
    Альбомы и видео (ролики) не трогаем — у них подпись часто и правда пустая."""
    if (post.get("text") or post.get("caption") or "").strip():
        return
    if "photo" not in post or post.get("media_group_id"):
        return
    n = post["message_id"]
    for a in ADMIN_IDS:
        try:
            send(a, f"⚠️ <a href=\"{post_link(n)}\">Пост №{n}</a> пришёл как фото без текста — бот его не разберёт.\n"
                    "Если это вакансия, скорее всего подпись длиннее 1024 знаков (так можно с Premium). "
                    "Перевыложите: подпись короче или текст отдельным постом.")
        except TgError as e:
            log.warning("warn_no_text %s: %s", n, e)


def post_link(message_id):
    u = channel_username()
    return f"https://t.me/{u}/{message_id}" if u else CHANNEL_INVITE


def vac_title(text, limit=60, title=None):
    """Заголовок вакансии для списков: название заведения (от нейросети) или первая содержательная строка."""
    t = PB.clean_title(title) if title else None
    if t:
        return t
    line = "Вакансия"
    for raw in (text or "").splitlines():
        cand = HASHTAG_RE.sub("", raw).strip(" •-—*_!.,")
        cand = re.split(r"\s+[|•·]\s+|\s+[—–-]\s+(?=\d|от\s|до\s)|,\s+(?=м\.|метро|\d|от\s|до\s)", cand)[0]
        if PB.clean_title(cand):  # пропускаем «Привет!», «Срочно!», пустые и эмодзи
            first = re.split(r"(?<![\s(]м)(?<![\s(]г)(?<!ст)(?<!ул)[.!?](?:\s|$)", " " + cand)[0].strip()
            line = PB.clean_title(first) or cand
            break
    head = re.split(r"\s+[|•·]\s+|\s+[—–-]\s+(?=\d|от\s|до\s)|,\s+(?=м\.|метро|\d|от\s|до\s)", line)[0]
    head = head.strip(" ,.;:—–-")
    if len(head) >= 6:
        line = head
    if len(line) > limit:
        line = line[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:—–-(") + "…"
    return line


def first_line(text, limit=70):
    for line in text.splitlines():
        line = HASHTAG_RE.sub("", line).strip(" •-—*_")
        if line:
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return "Вакансия"


def is_subscribed(uid):
    try:
        return MB.status(tg("getChatMember", chat_id=CHANNEL, user_id=uid))
    except TgError as e:
        log.warning("getChatMember failed: %s", e)
        return None


def member(con, uid, max_age=1800, initial=False):
    r = con.execute("SELECT current, observed_at, attempted_at FROM membership WHERE user_id=?", (uid,)).fetchone()
    now = int(time.time())
    if not initial and r and r["observed_at"] and now - r["observed_at"] < max_age and (r["attempted_at"] or 0) <= r["observed_at"]:
        return bool(r["current"])
    ok = is_subscribed(uid)
    con.execute("INSERT INTO membership(user_id,attempted_at) SELECT id,? FROM users WHERE id=? ON CONFLICT(user_id) DO UPDATE SET attempted_at=excluded.attempted_at", (now, uid))
    con.commit()
    if MB.observe(con, uid, ok, initial=initial):
        YM.on_subscribed(con, uid)
    return ok


def pending_blocked(con, uid):
    return con.execute("SELECT 1 FROM state WHERE key=?", (f"pending_blocked:{uid}",)).fetchone() is not None


def set_pending_blocked(con, uid, blocked):
    key = f"pending_blocked:{uid}"
    if blocked:
        con.execute("UPDATE subs SET paused_at=coalesce(paused_at,?),ping_at=NULL "
                    "WHERE user_id=? AND active=1", (int(time.time()),uid))
        con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?, '1')", (key,))
    else:
        con.execute("DELETE FROM state WHERE key=?", (key,))
    con.commit()


def complete_pending(con, uid):
    if pending_blocked(con, uid):
        return
    try:
        _complete_pending(con, uid)
        RC.resume(sys.modules[__name__], con, uid)
    except TgBlocked:
        set_pending_blocked(con, uid, True)
        log.info("pending membership %s: paused until bot is unblocked", uid)


def _complete_pending(con, uid):
    pending = con.execute("SELECT * FROM pending_full WHERE user_id=?", (uid,)).fetchone()
    failure = None
    if pending and pending["profession"] in T.PROFESSIONS:
        key=f"full_sending:{uid}"
        if con.execute("SELECT 1 FROM state WHERE key=?",(key,)).fetchone():
            # The previous process stopped during the send; the user may already
            # have received it. A deliberate request via the result button still works.
            con.execute("DELETE FROM pending_full WHERE user_id=?",(uid,))
            con.execute("DELETE FROM state WHERE key=?",(key,))
            con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"full_uncertain",pending["profession"]))
            con.commit()
        else:
            body=full_text(con,pending["profession"])
            markup=final_kb(uid, con, pending["profession"])
            con.execute("INSERT INTO state(key,value) VALUES(?,?)",(key,pending["profession"]))
            con.commit()
            try:
                send(pending["chat_id"],body,markup)
            except TgUncertain:
                con.execute("DELETE FROM pending_full WHERE user_id=?",(uid,))
                con.execute("DELETE FROM state WHERE key=?",(key,))
                con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"full_uncertain",pending["profession"]))
                con.commit()
                log.warning("full result confirmation lost for %s",uid)
            except TgError as exc:
                con.execute("DELETE FROM state WHERE key=?",(key,))
                con.commit()
                if isinstance(exc, TgBlocked):
                    raise
                failure=exc
            else:
                con.execute("DELETE FROM pending_full WHERE user_id=?",(uid,))
                con.execute("DELETE FROM state WHERE key IN (?,?)",(key,f"rm_pending:{uid}"))
                con.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (f"full_auto:{uid}",pending["profession"]))
                con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"full",pending["profession"]))
                con.commit()
    sub = con.execute("SELECT * FROM subs WHERE user_id=? AND active=1 AND paused_at IS NOT NULL", (uid,)).fetchone()
    if sub:
        resume_sub(con, uid, confirm=True)
    if failure is not None:
        raise failure


def membership_update(con, cm):
    chat = cm.get("chat", {})
    if not (str(chat.get("id")) == str(CHANNEL) or
            channel_username() and (chat.get("username") or "").lower() == channel_username().lower()):
        return
    new = cm.get("new_chat_member", {})
    user = new.get("user", {})
    uid = user.get("id")
    if not uid or user.get("is_bot"):
        return
    old, state = MB.status(cm.get("old_chat_member", {})), MB.status(new)
    if old is None or state is None or old == state:
        return
    if not get_user(con, uid):
        con.execute("INSERT OR IGNORE INTO channel_only_events VALUES(?,?,?)",
                    (cm.get("date") or int(time.time()), uid, int(state)))
        con.commit()
        return
    if MB.observe(con, uid, state, cm.get("date"), previous=old):
        YM.on_subscribed(con, uid)
    latest = con.execute("SELECT current, observed_at FROM membership WHERE user_id=?", (uid,)).fetchone()
    if state and latest and latest["current"] == 1:
        complete_pending(con, uid)
    elif not state and latest and latest["current"] == 0:
        RC.clear(uid)


_next_membership = 0

def membership_tick(con):
    global _next_membership
    if time.time() < _next_membership:
        return
    _next_membership = time.time() + 60
    pending = """((EXISTS(SELECT 1 FROM pending_full p WHERE p.user_id=u.id)
                 OR EXISTS(SELECT 1 FROM subs s WHERE s.user_id=u.id AND s.active=1 AND s.paused_at IS NOT NULL))
                 AND NOT EXISTS(SELECT 1 FROM state WHERE key='pending_blocked:' || u.id))"""
    for condition, count in ((pending, 20), ("NOT " + pending, 10)):
        rows = con.execute(f"""SELECT u.id FROM users u LEFT JOIN membership m ON m.user_id=u.id
            WHERE {condition} ORDER BY COALESCE(m.attempted_at,0), u.id LIMIT ?""", (count,)).fetchall()
        for r in rows:
            uid = r["id"]
            try:
                if member(con, uid, 0) is True:
                    complete_pending(con, uid)
            except TgError as e:
                log.warning("pending membership %s: %s", uid, e)




# Вход в подборку для обычного пользователя — кнопкой, без команд.
# Пока тест: кнопку видят только админы. Открыть всем — PODBOR_FOR_ALL=1 в /etc/ddbot.env.
PODBOR_FOR_ALL = os.environ.get("PODBOR_FOR_ALL", "") == "1"
PODBOR_BTN = ("🔎 Подобрать вакансии", "pb:start")


# Тестировщики: видят подборку и рассылку как обычные пользователи, без команд админа и служебных вопросов.
TESTER_IDS = {int(x) for x in os.environ.get("TESTER_IDS", "").replace(" ", "").split(",") if x}


def podbor_allowed(uid):
    return PODBOR_FOR_ALL or uid in ADMIN_IDS or uid in TESTER_IDS


def anketa_menu_btn(con, uid):
    if uid is None or not AN.allowed(uid):
        return None
    title = "📝 Моя анкета" if con is not None and AN.my_anketa(con, uid) else "📝 Создать анкету соискателя"
    if con is not None and AN.st_get(con, f"an:{uid}").get("_paused"):
        title = "📝 Продолжить анкету"
    return (title, "an:start")


def home_kb(con, uid):
    rows = GR.return_rows(con,uid) + RC.menu(sys.modules[__name__], con, uid)
    if podbor_allowed(uid):
        rows.append([PODBOR_BTN])
    rows.append([("💰 Узнать свою зарплату", "salary:start")])
    if WK.active(con,uid):
        rows.append([("📈 Моя недельная сводка","wk:manage")])
    anketa = anketa_menu_btn(con, uid)
    if anketa:
        rows.append([anketa])
    if IV.enabled() and IV.allowed(uid, con, home=True):
        rows.append([IV.menu_btn(uid, con)])
    rows.append([("🏪 Я работодатель", "emp")])
    if uid in ADMIN_IDS and PO.enabled():
        rows.append([("📊 Аналитика канала", "ca")])
    return kb(rows)


def nav_row(back=None):
    return ([("⬅️ Назад", back)] if back else []) + [("🏠 В меню", "home:start")]


def parent_screen(con, uid, mid, section, target=None):
    """Keep only navigation destinations for the last few private menu messages."""
    if not mid:
        return None
    key = f"menu_routes:{uid}"
    routes = AN.st_get(con, key)
    msg = str(mid)
    if target is not None:
        screen = routes.pop(msg, {})
        screen[section] = target
        routes[msg] = screen
        AN.st_set(con, key, dict(list(routes.items())[-8:]))
    return routes.get(msg, {}).get(section) or None


def source_screen(actions):
    if any(a.startswith("pb:c:") for a in actions):
        return "nav:jobs"
    if any(a.startswith("p:") for a in actions):
        return "salary:start"
    for a in actions:
        if a.startswith("pb:quick:full:"):
            prof = a.split(":")[3]
            if prof in T.PROFESSIONS:
                return "nav:full:" + prof
        if a.startswith("nav:result:") and a.split(":")[2] in T.PROFESSIONS:
            return "nav:full:" + a.split(":")[2]
    return ""


def salary_region_kb(prof, exp=None):
    return kb([[(name, f"e:{prof}:{reg}:{exp}" if exp in T.EXPERIENCE else f"r:{prof}:{reg}")
                for reg, name in T.REGIONS.items()], nav_row("salary:start")])


def salary_exp_kb(prof, reg):
    return kb([[(name, f"e:{prof}:{reg}:{k}")] for k, name in T.EXPERIENCE.items()]
              + [nav_row("nav:region:" + prof)])


def salary_preview(con, uid, chat_id, mid, prof, reg, exp):
    rows = [[("🔓 Открыть полный разбор", f"f:{prof}")]]
    rows += RC.button(sys.modules[__name__], uid, prof, reg, exp)
    rows += [[("🔁 Другая профессия", "restart")], nav_row(f"nav:exp:{prof}:{reg}")]
    edit(chat_id, mid, result_text(prof, reg, exp, con, uid), kb(rows))


def report_nav(user, prof):
    if user and user["profession"] == prof and user["region"] in T.REGIONS and user["exp"] in T.EXPERIENCE:
        return nav_row(f"nav:result:{prof}:{user['region']}:{user['exp']}")
    return nav_row("salary:start")


def professions_kb(uid=None, con=None, back=False, mid=None):
    keys = list(T.PROFESSIONS)
    rows = RC.menu(sys.modules[__name__], con, uid)
    for i in range(0, len(keys), 2):
        rows.append([(f"{T.PROFESSIONS[k]['emoji']} {T.PROFESSIONS[k]['name']}", f"p:{k}")
                     for k in keys[i:i + 2]])
    # Реклама зарплат ведёт сразу к выбору профессии; другие возможности остаются доступны.
    if uid is not None and podbor_allowed(uid):
        rows.append([PODBOR_BTN])
    anketa = anketa_menu_btn(con, uid)
    if anketa:
        rows.append([anketa])
    if uid is not None and IV.enabled() and IV.allowed(uid, con):
        rows.append([IV.menu_btn(uid, con)])
    rows.append([("🏪 Я работодатель", "emp")])
    if back:
        rows.append(nav_row(parent_screen(con, uid, mid, "salary") if con is not None else None))
    return kb(rows)


def salary_source(source):
    """Only known salary campaigns bypass the general screen; ordinary channel links don't."""
    return bool(source and (source.startswith(("tgton_", "vk_", "salary_", "zarplata_"))
                            or source in YM.DIRECT_LABELS or source in {"share", "salary", "zarplata"}))


SHARE_TEXT = ("Узнай, сколько платят в HoReCa в Москве и МО за смену — "
              "бот считает за 10 секунд и присылает свежие вакансии 👇")


def share_url():
    """«Отправить другу»: Telegram откроет выбор чата с готовым текстом и ссылкой (метка share)."""
    link = f"https://t.me/{BOT_USERNAME}?start=share"
    return "https://t.me/share/url?" + urllib.parse.urlencode({"url": link, "text": SHARE_TEXT})


def search_button(source, prof, reg, exp):
    return (PODBOR_BTN[0], f"pb:quick:{source}:{prof}:{reg}:{exp}")


def final_kb(uid=None, con=None, prof=None, mid=None):
    user = get_user(con, uid) if con is not None else None
    known = (user and user["profession"] == prof and user["region"] in T.REGIONS
             and user["exp"] in T.EXPERIENCE and prof in T.PROFESSIONS)
    rows = []
    if uid is not None and podbor_allowed(uid):
        rows.append([search_button("full", prof, user["region"], user["exp"]) if known else PODBOR_BTN])
    back = parent_screen(con, uid, mid, "full") if con is not None else None
    if known:
        if not (back or "").startswith("rc:result:"):
            rows += RC.button(sys.modules[__name__], uid, prof, user["region"], user["exp"])
        rows += WK.offer(con, uid, prof, user["region"])
    if uid is not None and AN.allowed(uid):
        rows.append([anketa_menu_btn(con, uid)])
    else:
        rows.append([("📝 Оставить анкету", T.ANKETA_URL)])
    rows += [[("📢 Все вакансии в канале", CHANNEL_INVITE)], nav_row(back) if back else report_nav(user, prof)]
    return kb(rows)


def result_text(prof_key, region_key, exp_key, con=None, uid=None):
    p = T.PROFESSIONS[prof_key]
    note = p["exp"].get(exp_key) or T.EXP_NOTE[exp_key]
    rng = p.get("range_by_exp", {}).get(exp_key) or p["range"]
    source = p["source"]
    if con is not None and ZP.live_for(uid):   # вилка по живым вакансиям канала, если их хватает
        try:
            live = ZP.pick(con, prof_key, region_key, exp_key)
        except Exception:
            log.exception("zp pick failed")
            live = None
        if live:
            rng, source = live
            if prof_key != "staff":
                note = ZP.NOTES[exp_key]
                source = f"{T.EXPERIENCE[exp_key]} · {source}"
    text = T.RESULT.format(emoji=p["emoji"], name=p["name"], region=T.REGIONS[region_key],
                           range=html.escape(rng), source=html.escape(source), exp_note=note)
    if RC.button(sys.modules[__name__], uid, prof_key, region_key, exp_key):
        text = text.removesuffix(" — открыт для подписчиков канала.").rstrip(".")
        text += (".\n\n📊 Мне недоплачивают? — узнай, сколько предлагают за такую же работу в выбранном регионе."
                 "\n\n⭐ Обе функции доступны подписчикам канала.")
    return text


def full_text(con, prof_key):
    p = T.PROFESSIONS[prof_key]
    vac = fresh_vacancies(con, p["tag"], alt=ALT_TAGS.get(prof_key, ()))
    if vac:
        lines = [T.VACANCIES_HEAD]
        for r in vac:
            lines.append(f"• <a href=\"{post_link(r['message_id'])}\">{html.escape(first_line(r['text']))}</a>")
        vac_block = "\n".join(lines)
    else:
        vac_block = T.NO_VACANCIES.format(tag=p["tag"])
    return T.FULL.format(emoji=p["emoji"], name=p["name"],
                         breakdown="\n".join("• " + b for b in p["breakdown"]),
                         tips="\n".join("• " + t for t in p["tips"]),
                         vacancies=vac_block)


def welcome(con, uid):
    return T.WELCOME.format(privacy=T.PRIVACY_URL)


def salary_welcome():
    return T.SALARY_WELCOME.format(privacy=T.PRIVACY_URL)


def on_start(con, msg):
    uid = msg["from"]["id"]
    parts = (msg.get("text") or "").split(maxsplit=1)
    payload = parts[1] if len(parts) > 1 else ""
    if payload.startswith("demo_"):
        return SD.start(sys.modules[__name__],con,msg,payload)
    pb_leave_city(con, uid)
    school = None
    if payload.startswith("sch_"):
        school = SC.claim(con, payload, uid)
        if not school:
            send(msg["chat"]["id"], "Эта ссылка больше не действует. Попроси новую у школы или нажми /start.")
            return
        # Never put the private invitation token in general analytics.
        payload = "school_partner"
    site_entry = SITE_ENTRY_RE.fullmatch(payload)
    if site_entry:
        payload = site_entry[1]
    preset = None
    m = PRESET_RE.match(payload)
    if m and m.group(2) == "courier":
        payload = m.group(1)
    if m and m.group(2) in T.PROFESSIONS:
        payload, preset = m.group(1), (m.group(2), m.group(3))
    src, ym_cid = YM.parse(payload)
    source = src if SOURCE_RE.match(src or "") else None
    new_user = get_user(con, uid) is None
    touch_user(con, uid, source)
    if school:
        SC.record(con, school["id"], uid, new_user)
    if new_user:
        member(con, uid, 0, initial=True)
    event(con, uid, "start", source or "")
    RM.record_flow(con, uid, "other")
    if ym_cid:
        try:
            YM.on_start(con, uid, ym_cid)
        except Exception:
            log.exception("ym on_start failed")
    chat = msg["chat"]["id"]
    if school or not payload:
        if GR.enter(sys.modules[__name__], con, uid, school):
            return
    if payload and GR.active(con,uid):
        GR.leave(con,uid)
    if IV.start_from_post(con, uid, chat, payload):
        return
    if AN.enabled():
        if payload == "anketa":
            AN.start(con, uid, chat)
            return
        if payload.startswith("c_") and payload[2:].isdigit():
            AN.req_start(con, uid, chat, int(payload[2:]))
            return
        if payload == "kandidaty" and AN.emp_allowed(uid):
            AN.emp_start(con, uid, chat)
            return
        if not AN.st_get(con, f"an:{uid}").get("_paused"):
            AN.st_set(con, f"an:{uid}", None)
        AN.st_set(con, f"ac:{uid}", None)
    if site_entry and site_entry[2] == "podbor":
        if podbor_allowed(uid):
            event(con, uid, "pb_start")
            RM.record_flow(con, uid, "podbor")
            place = SITE_PLACES.get(site_entry[1])
            if place and chat == uid:
                previous = pb_get(con, uid)
                state = dict(step="p", place=place, site_place=True)
                if previous:
                    state["_previous"] = previous
                pb_set(con, uid, state)
            pb_open(con, uid, chat)
        else:
            send(chat, "Свежие вакансии Москвы и МО доступны в канале.",
                 kb([[("📢 Смотреть вакансии", CHANNEL_INVITE)]]))
        return
    if preset:   # профессия и опыт уже выбраны на сайте — один вопрос про район
        prof, exp = preset
        p = T.PROFESSIONS[prof]
        set_user(con, uid, profession=prof, exp=exp)
        event(con, uid, "profession", prof)
        event(con, uid, "salary_experience", exp)
        event(con, uid, "preset", f"{prof}:{exp}")
        RM.record_flow(con, uid, "salary_preset", prof=prof, exp=exp)
        exp_txt = "" if prof == "staff" else f" · опыт: {T.EXPERIENCE[exp].lower()}"   # хозу опыт на сайте не спрашиваем
        send(chat, f"{p['emoji']} <b>{p['name']}</b>{exp_txt}\n\n"
                   f"Осталось одно — {T.ASK_REGION[2:].lower()}",
             salary_region_kb(prof, exp))
        return
    if salary_source(source) or (site_entry and site_entry[2] == "salary"):
        RM.record_flow(con, uid, "salary_begin")
        send(chat, salary_welcome(), professions_kb(uid, con, back=True))
    else:
        RM.record_flow(con, uid, "home")
        send(chat, welcome(con, uid), home_kb(con, uid))


def pct(n, d):
    return f"{100*n/d:.1f}%" if d else "—"


def funnel(con, stages, since=0):
    # Unique users at each recorded stage, in the selected reporting period.
    return " → ".join(f"{label} {con.execute('SELECT COUNT(DISTINCT user_id) FROM events WHERE type=? AND ts>=?', (kind, since)).fetchone()[0]}"
                      for kind, label in stages)


def anketa_funnel(con, since=0):
    # Count people who opened a new application in the reporting period.
    # Subsequent stages must have actually been recorded in order.
    row = con.execute("""WITH opened AS (
        SELECT user_id, MIN(rowid) AS step FROM events
        WHERE type='anketa_open' AND ts>=? GROUP BY user_id
    ), begun AS (
        SELECT o.user_id, MIN(e.rowid) AS step FROM opened o
        JOIN events e ON e.user_id=o.user_id AND e.rowid>o.step
        WHERE e.type='anketa_consent' GROUP BY o.user_id
    ), filled AS (
        SELECT b.user_id, MIN(e.rowid) AS step FROM begun b
        JOIN events e ON e.user_id=b.user_id AND e.rowid>b.step
        WHERE e.type='anketa_preview' GROUP BY b.user_id
    ), published AS (
        SELECT f.user_id FROM filled f
        JOIN events e ON e.user_id=f.user_id AND e.rowid>f.step
        WHERE e.type='anketa_created' GROUP BY f.user_id
    ) SELECT (SELECT COUNT(*) FROM opened), (SELECT COUNT(*) FROM begun),
             (SELECT COUNT(*) FROM filled), (SELECT COUNT(*) FROM published)""", (since,)).fetchone()
    return " → ".join(f"{label} {count}" for label, count in zip(
        ("Открыли", "начали", "заполнили", "опубликовали"), row))


def stats_period(text, now=None):
    now = int(time.time()) if now is None else now
    args = set((text or "").lower().split()[1:])
    if args & {"день", "day", "today", "сегодня"}:
        return now - (now + 3 * 3600) % 86400, "за сегодня (МСК)", True
    if args & {"неделя", "week", "7д"}:
        return now - 7 * 86400, "за 7 дней", True
    return 0, "за всё время", "все" in args or "all" in args


def on_stats(con, msg):
    if msg["from"]["id"] not in ADMIN_IDS:
        return
    q = lambda sql, *a: con.execute(sql, a).fetchall()
    now = int(time.time())
    since, title, full = stats_period(msg.get("text"), now)
    by_src = q("""SELECT u.source, COUNT(*) c, COALESCE(SUM(u.subscribed),0) s, MAX(u.first_seen) last,
                  SUM(CASE WHEN m.joined_at IS NOT NULL OR (m.baseline=0 AND u.subscribed=1 AND m.inferred=1) THEN 1 ELSE 0 END) joined,
                  SUM(CASE WHEN m.baseline=1 THEN 1 ELSE 0 END) already,
                  SUM(CASE WHEN m.current=1 AND COALESCE(m.attempted_at,0)<=m.observed_at THEN 1 ELSE 0 END) current,
                  SUM(CASE WHEN m.current=0 AND COALESCE(m.attempted_at,0)<=m.observed_at AND
                    (m.joined_at IS NOT NULL OR (m.baseline=0 AND m.inferred=1)) THEN 1 ELSE 0 END) departed,
                  SUM(CASE WHEN m.current IS NULL OR COALESCE(m.attempted_at,0)>m.observed_at THEN 1 ELSE 0 END) unknown
                  FROM users u LEFT JOIN membership m ON u.id=m.user_id
                  WHERE u.first_seen>=? GROUP BY u.source ORDER BY c DESC""", since)
    sums = lambda key: sum(r[key] or 0 for r in by_src)
    total, subs, joined = sums("c"), sums("s"), sums("joined")
    fresh = now - 14 * 86400
    live = [r for r in by_src if full or r["source"] in YM.DIRECT_LABELS or (r["last"] or 0) >= fresh]
    dead = [r for r in by_src if r not in live]
    lines = [f"📊 <b>Статистика — {title}</b>"]
    if since:
        # Count transitions (join, leave, rejoin nets +1). Deduplicate replays
        # even if a channel-only user started the bot between deliveries.
        entered, exited = q("""SELECT COUNT(CASE WHEN member=1 THEN 1 END),
            COUNT(CASE WHEN member=0 THEN 1 END)
            FROM (SELECT user_id, ts, member FROM membership_events WHERE ts>=?
                  UNION SELECT user_id, ts, member FROM channel_only_events WHERE ts>=?)""",
            since, since)[0]
        delta = entered - exited
        lines += ["", "<b>📢 Канал</b>", f"Вступили: {entered} · вышли: {exited}",
                  f"Прирост: {delta:+d}" if delta else "Прирост: 0"]
        start = int(q("SELECT value FROM state WHERE key='channel_stats_since'")[0][0])
        if since < start:
            stamp = time.strftime("%d.%m %H:%M", time.gmtime(start + 3 * 3600))
            lines.append(f"До {stamp} МСК данные по каналу неполные.")
    lines += ["", "<b>🤖 Бот</b>",
             f"Впервые запустили бота: {total}" + (f" · за 7 дней: {q('SELECT COUNT(*) FROM users WHERE first_seen>=?', now-7*86400)[0][0]}" if not since else ""),
             "<b>Подписки пользователей бота</b>",
             f"Вступили{' из новых пользователей бота' if since else ''}: {joined} · конверсия: {pct(joined,total)}",
             f"Всего учтено подписок: {subs}",
             f"Уже были в канале: {sums('already')}",
             f"В канале сейчас (из пользователей бота): {sums('current')} · отписались: {sums('departed')} · не проверены: {sums('unknown')}"]
    for d in (3, 7):
        k, n, uncertain = MB.retention(con, d, now=now, since=since)
        lines.append(f"Остались через {d} дн.: {pct(k,n)}" + (f" ({k}/{n})" if n else "") + (f" · не проверены {uncertain}" if uncertain else ""))
    lines += ["", "<b>Источники</b> (пришли / вступили / конверсия)"]
    if not live:
        lines.append("—")
    for r in live:
        src = r["source"]
        label = YM.DIRECT_LABELS.get(src, src or "—")
        lines.append(f"• {html.escape(label)}: {r['c']} / {r['joined']} / {pct(r['joined'],r['c'])}"
                     + (f" · учтено {r['s']}" if r['s'] != r['joined'] else ""))
        if src in ("ya_old", "ya_master"):
            kept = []
            for days in (3, 7):
                yes, eligible, unknown = MB.retention(con, days, now=now, since=since, source=src)
                value = f"{yes}/{eligible}" if eligible else "—"
                kept.append(f"{days} дн. {value}" + (f" (не проверены {unknown})" if unknown else ""))
            lines.append("   Остались через " + " · ".join(kept))
    if dead:
        c, j, s = sum(r["c"] for r in dead), sum(r["joined"] for r in dead), sum(r["s"] for r in dead)
        lines.append(f"• архив ({html.escape(', '.join(r['source'] or '—' for r in dead))}): {c} / {j} / {pct(j,c)}" + (f" · учтено {s}" if s != j else "") + " · /stats все")
    lines += ["", "<b>💰 Воронка зарплаты</b>",
              funnel(con, [("profession","профессия"),("salary_region","район"),("salary_experience","опыт"),
                           ("result","результат"),("salary_open","открыть"),("need_sub","нужна подписка"),("full","полный разбор")], since),
              "", "<b>🔎 Воронка подбора вакансий</b>",
              funnel(con, [("pb_start","старт"),("pb_p","профессия"),("pb_w","место"),("pb_e","опыт"),
                           ("pb_s","ставка"),("pb_g","график"),("podbor","подборка"),("mail_click","нажали 🔔"),("sub_on","запрос рассылки"),("sub_ready","рассылка включена")], since),
              "", "<b>📝 Воронка анкет</b>", anketa_funnel(con, since)]
    lines += ["", "<b>Профессии</b>:"]
    by_prof = q("SELECT profession, COUNT(*) c FROM users WHERE profession IS NOT NULL AND first_seen>=? "
                "GROUP BY profession ORDER BY c DESC", since)
    lines += [f"• {T.PROFESSIONS.get(r['profession'], {}).get('name', r['profession'])}: {r['c']}"
              for r in by_prof] or ["—"]
    history = list(RP.history(con,now+1))
    new = sum(first>=since for first,_,_ in history)
    published = q("""SELECT count(*) FROM vac v JOIN posts USING(message_id) WHERE v.date BETWEEN ? AND ?
                     AND coalesce(v.kind,'vacancy')='vacancy'""",since,now)[0][0]
    lines += ["",f"Новые вакансии — {new} · повторные публикации — {published-new}",
              f"Вакансий в базе без повторов — {len(history)}"]
    lines += [YM.stats_line(con, since), RM.stats_line(con, since), IV.stats_line(con, since)]
    lines += MX.summary(con,since)
    lines += ["", "/stats · /stats день · /stats неделя"]
    chunk = ""
    for line in lines:
        if chunk and len(chunk) + len(line) + 1 > 3900:
            send(msg["chat"]["id"], chunk)
            chunk = ""
        chunk += ("\n" if chunk else "") + line
    if chunk:
        send(msg["chat"]["id"], chunk)


def bottom_menu(con,uid):
    draft=AN.st_get(con,f"an:{uid}")
    AN.pause_form(con,uid,uid,draft.get("_mid"))
    AN.st_set(con,f"ac:{uid}",None)
    pb_leave_city(con,uid)
    RC.clear(uid)
    return send(uid,welcome(con,uid),home_kb(con,uid))


def on_callback(con, cq):
    uid = cq["from"]["id"]
    data = cq.get("data", "")
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id", uid)
    mid = msg.get("message_id")
    actions = [item.get("callback_data", "")
               for row in (msg.get("reply_markup") or {}).get("inline_keyboard", []) for item in row]
    from_full = any(a.startswith("pb:quick:full:") for a in actions)
    if data=="bottom:menu":
        _answer(cq["id"])
        if chat_id==uid:
            return bottom_menu(con,uid)
        return
    if data.startswith("mxcheck:"):
        import max_check
        return max_check.contact(sys.modules[__name__],con,cq)
    if data == "ca" or data.startswith("ca:"):
        _answer(cq["id"])
        if mid and msg.get("chat", {}).get("type") == "private":
            return CA.show(sys.modules[__name__], con, uid, chat_id, mid, data.split(":")[1:])
        return
    if data.startswith("wk:"):
        _answer(cq["id"])
        if chat_id == uid and msg.get("chat",{}).get("type") == "private":
            if from_full and data.startswith("wk:ask:"):
                event(con, uid, "from_full_weekly")
            return WK.callback(sys.modules[__name__],con,uid,mid,data,
                               back=next((a for a in actions if a.startswith("nav:full:")), None))
        return
    if data.startswith("sd:"):
        return SD.callback(sys.modules[__name__],con,cq)
    if data.startswith("gr:"):
        return GR.callback(sys.modules[__name__], con, cq)
    if data.startswith("sc:"):
        return SC.callback(sys.modules[__name__], con, cq)
    # Never replace separate notifications, shared posts or media with a menu.
    menu_mid = mid if chat_id == uid and msg.get("text") and any(
        a.startswith(("rc:", "p:", "pb:c:", "salary:", "home:")) or a in ("emp", "restart")
        for a in actions) else None
    new_user = get_user(con, uid) is None
    touch_user(con, uid)
    if new_user:
        member(con, uid, 0, initial=True)
    source = source_screen(actions)
    if chat_id == uid and mid:
        if data.startswith("f:"):
            rev = next((a[10:] for a in actions if re.fullmatch(r"rc:forget:[0-9a-f]{16}", a)), None)
            parent_screen(con, uid, mid, "full", "rc:result:" + rev if rev else "")
        if data in ("iv:wallet","iv:open","iv:open:jobs","iv:open:salary") and (source or "salary:start" in actions):
            parent_screen(con, uid, mid, "invite", source)
        if data == "emp" and not any(a.startswith("ae:p:") for a in actions):
            parent_screen(con, uid, mid, "employer", source)
        if data == "pb:start" and (source or "salary:start" in actions):
            parent_screen(con, uid, mid, "search", source)
        if data == "restart" and any(a.startswith("nav:exp:") for a in actions):
            user = get_user(con, uid)
            if user and user["profession"] in T.PROFESSIONS and user["region"] in T.REGIONS and user["exp"] in T.EXPERIENCE:
                parent_screen(con, uid, mid, "salary", f"nav:result:{user['profession']}:{user['region']}:{user['exp']}")
        elif data == "salary:start" and not source and "emp" in actions:
            parent_screen(con, uid, mid, "salary", "")
        if data.startswith("rc:start:") or data == "rc:last":
            if not any(a.startswith("rc:") and a.endswith(":back") for a in actions):
                if not source and data in actions and data.startswith("rc:start:") and any(a.startswith("f:") for a in actions):
                    source = "nav:result:" + data[len("rc:start:"):]
                if not msg.get("text", "").startswith(("🔒","Telegram пока")):
                    parent_screen(con, uid, mid, "rate", source)
    if data.startswith("rc:start:") and chat_id == uid:
        if from_full:
            event(con, uid, "from_full_compare")
        elif any(a.startswith("f:") for a in actions):
            event(con, uid, "from_preview_compare")
    if data in ("sb:on", "rm:mail"):
        event(con, uid, "mail_click", data)
    if data in ("home:start", "restart", "salary:start") or data.startswith(("nav:", "p:", "r:", "e:")):
        pb_leave_city(con, uid)
    if not data.startswith("rc:"):
        RC.clear(uid)
        RM.record_action(con, uid, data)
    if data in ("p:courier", "f:courier") or data.startswith(("r:courier:", "e:courier:")):
        # Also handle region, experience and full-report buttons on older cards.
        _answer(cq["id"])
        return edit(chat_id, mid, salary_welcome(), professions_kb(uid, con, back=True, mid=mid))
    if data.startswith("f:") and data[2:] in T.PROFESSIONS:
        con.execute("DELETE FROM state WHERE key IN (?,?)", (f"rm_pending:{uid}",f"full_sending:{uid}"))
        con.commit()
    answer_text = None
    answered = False
    if not data.startswith("f:"):
        # сразу гасим «часики» на кнопке, а потом уже меняем сообщение
        _answer(cq["id"])
        answered = True

    if data.startswith("rc:"):
        RC.callback(sys.modules[__name__], con, uid, chat_id, data, mid)
        return
    if data.startswith("po:"):
        PO.callback(con, uid, chat_id, mid, data)
        return
    if data.startswith("iv:"):
        IV.callback(con, uid, chat_id, mid, data)
        return
    if data == "an:start":
        if from_full and chat_id == uid:
            event(con, uid, "from_full_form")
        AN.start(con, uid, chat_id, menu_mid, back=source or None)
    elif data.startswith("an:req:"):
        AN.req_callback(con, uid, chat_id, mid, data)
    elif data.startswith("ae:") and AN.emp_allowed(uid):
        AN.emp_callback(con, uid, chat_id, mid, data)
    elif data.startswith("an:") and AN.allowed(uid):
        AN.callback(con, cq, uid, chat_id, mid, data)
    elif data.startswith("rm:"):
        RM.callback(con, uid, chat_id, mid, data)
    elif data.startswith("sb:") and podbor_allowed(uid):
        sub_callback(con, uid, chat_id, mid, data, menu=bool(menu_mid))
    elif data == "pb:start" and podbor_allowed(uid):
        event(con, uid, "pb_start")
        pb_open(con, uid, chat_id, menu_mid)
    elif data.startswith("pb:") and podbor_allowed(uid):
        pb_callback(con, uid, chat_id, mid, data)
    elif data.startswith("pm:") and uid in ADMIN_IDS:
        _, n, city = (data.split(":") + ["", "", ""])[:3]
        if n.isdigit():
            if city == "skip":
                PB.set_field(con, int(n), asked=2)
                edit(chat_id, mid, f"Пост №{n}: пропущен, в подборку по месту не попадёт.")
            else:
                correct_vacancy(con, int(n), city=PB.MOSCOW)
                edit(chat_id, mid, vac_card(con, int(n)))
    elif data in ("restart", "salary:start"):
        edit(chat_id, mid, salary_welcome(), professions_kb(uid, con, back=True, mid=mid))
    elif data == "home:start":
        AN.pause_form(con, uid, chat_id, mid)
        g=GR.active(con,uid)
        if g and chat_id == uid:
            return GR.home(sys.modules[__name__],con,uid,mid,g)
        edit(chat_id, mid, welcome(con, uid), home_kb(con, uid))
    elif data == "emp":
        event(con, uid, "employer")
        rows = [[("📢 Разместить вакансию", "https://t.me/delaidelojob?direct")]]
        if AN.emp_allowed(uid):
            rows += [[("🔎 Найти сотрудника", "ae:start")],
                     [("🔔 Мои подписки", "ae:subs")],
                     [("📋 Все анкеты", "ae:all")]]
        rows.append(nav_row(parent_screen(con, uid, mid, "employer")))
        edit(chat_id, menu_mid, T.EMPLOYER, kb(rows))
    elif data == "nav:jobs" and chat_id == uid and podbor_allowed(uid):
        st = pb_get(con, uid)
        if st.get("_previous") and not st.get("done"):
            st = st["_previous"]
        st.pop("confirm", None)
        st.pop("wait", None)
        st.pop("city_mid", None)
        if st.get("done"):
            st.pop("step", None)
            RM.record_flow(con, uid, "podbor")
            pb_set(con, uid, st)
            return pb_show(con, uid, chat_id, mid, st, returning=True)
        edit(chat_id, mid, welcome(con, uid), home_kb(con, uid))
    elif data.startswith("nav:"):
        parts = data.split(":")
        if len(parts) < 3 or parts[2] not in T.PROFESSIONS:
            return
        prof = parts[2]
        if parts[1] == "full" and len(parts) == 3 and chat_id == uid:
            if member(con, uid, 0) is True:
                return edit(chat_id, mid, full_text(con, prof), final_kb(uid, con, prof, mid))
            return edit(chat_id, mid, T.NEED_SUB, kb([[("📢 Подписаться на канал", CHANNEL_INVITE)],
                        [("🔓 Открыть полный разбор", "f:" + prof)], nav_row()]))
        if parts[1] == "region" and len(parts) == 3:
            RM.record_flow(con, uid, "salary_region", prof=prof)
            edit(chat_id, mid, T.ASK_REGION, salary_region_kb(prof))
        elif parts[1] == "exp" and len(parts) == 4 and parts[3] in T.REGIONS:
            RM.record_flow(con, uid, "salary_exp", prof=prof, region=parts[3])
            edit(chat_id, mid, T.ASK_EXP, salary_exp_kb(prof, parts[3]))
        elif parts[1] == "result" and len(parts) == 5 and parts[3] in T.REGIONS and parts[4] in T.EXPERIENCE:
            reg, exp = parts[3:]
            RM.record_flow(con, uid, "salary_result", prof=prof, region=reg, exp=exp)
            salary_preview(con, uid, chat_id, mid, prof, reg, exp)
    elif data.startswith("p:") and data[2:] in T.PROFESSIONS:
        set_user(con, uid, profession=data[2:])
        event(con, uid, "profession", data[2:])
        edit(chat_id, mid, T.ASK_REGION,
             salary_region_kb(data[2:]))
    elif data.startswith("r:"):
        _, prof, reg = (data.split(":") + ["", "", ""])[:3]
        if prof in T.PROFESSIONS and reg in T.REGIONS:
            set_user(con, uid, region=reg)
            event(con, uid, "salary_region", reg)
            edit(chat_id, mid, T.ASK_EXP, salary_exp_kb(prof, reg))
    elif data.startswith("e:"):
        _, prof, reg, exp = (data.split(":") + ["", "", "", ""])[:4]
        if prof in T.PROFESSIONS and reg in T.REGIONS and exp in T.EXPERIENCE:
            set_user(con, uid, profession=prof, exp=exp, region=reg)
            event(con, uid, "salary_region", reg)
            event(con, uid, "salary_experience", exp)
            event(con, uid, "result", f"{prof}:{reg}:{exp}")
            salary_preview(con, uid, chat_id, mid, prof, reg, exp)
    elif data.startswith("f:") and data[2:] in T.PROFESSIONS:
        prof = data[2:]
        # Leave separate reminders and automatic deliveries untouched.
        def show_full(text, markup):
            if menu_mid:
                return edit(chat_id, menu_mid, text, markup, strict=True)
            return send(chat_id, text, markup)
        event(con, uid, "salary_open", prof)
        if member(con, uid, 0) is True:
            pending = con.execute("SELECT * FROM pending_full WHERE user_id=?", (uid,)).fetchone()
            if pending and pending["profession"] == prof:
                complete_pending(con, uid)
            elif not ((msg.get("text") or "").startswith(("🔒", "👋")) and
                      con.execute("SELECT 1 FROM state WHERE key=? AND value=?", (f"full_auto:{uid}", prof)).fetchone()):
                show_full(full_text(con, prof), final_kb(uid, con, prof, mid))
                con.execute("DELETE FROM pending_full WHERE user_id=?", (uid,))
                con.commit()
                event(con, uid, "full", prof)
        else:
            con.execute("INSERT INTO pending_full VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id, profession=excluded.profession", (uid, chat_id, prof))
            con.commit()
            event(con, uid, "need_sub", prof)
            if mid and (msg.get("text") or "").startswith(("🔒", "👋")):
                answer_text = T.NOT_SUBSCRIBED_YET
            else:
                show_full(T.NEED_SUB,
                     kb([[("📢 Подписаться на канал", CHANNEL_INVITE)], report_nav(get_user(con, uid), prof)]))
    if not answered:
        _answer(cq["id"], answer_text)


# ---------- подборка вакансий (тест: только ADMIN_IDS) ----------

PROF_TAGS = {k: v["tag"] for k, v in T.PROFESSIONS.items()}
PROF_NAMES = {k: v["name"] for k, v in T.PROFESSIONS.items()}


def post_tags(text):
    return sorted({t.lower() for t in HASHTAG_RE.findall(text or "")})


def analyze_post(con, message_id, notify=False, use_gpt=True, force=False):
    if con.execute("SELECT 1 FROM state WHERE key=?", (f"editorial:{message_id}",)).fetchone():
        return None
    row = con.execute("SELECT * FROM posts WHERE message_id=?", (message_id,)).fetchone()
    if not row or not (force or PB.needs_parse(con, message_id, row["text"])):
        return None
    if not row["text"].strip():
        return None
    fields, by = PB.parse_post(row["text"], post_tags(row["text"]), PROF_TAGS, use_gpt=use_gpt)
    prior = PB.get_vac(con, message_id)
    if fields.get("prof") and not (prior and prior["geo_source"]=="manual"):
        PB.resolve_address(con, row["text"], fields, online=use_gpt and notify)
    PB.store(con, message_id, row["date"], row["text"], fields, by)
    r = PB.get_vac(con, message_id)
    if r:
        fields.update(city=r["city"], cities=PB.row_cities(r), unit=r["unit"])
    if notify and fields.get("prof") in T.PROFESSIONS and r and not r["asked"]:
        missing = [n for f, n in (("city", "место"), ("unit", "ставку")) if not fields.get(f)]
        if missing:
            ask_admins(con, message_id, missing)
    return fields


def vac_card(con, n):
    r = con.execute("SELECT v.*, p.text FROM vac v JOIN posts p ON p.message_id=v.message_id "
                    "WHERE v.message_id=?", (n,)).fetchone()
    if not r:
        return f"Пост №{n} в базе подборки не найден."
    rows = [PB.for_query(r, {"prof":prof}) for prof in PB.row_profs(r)] if PB.structured_offers(r["text"]) else [r]
    if not rows:
        rows = [r]
    # Admin inspection uses the same role-specific fields as selection.
    descriptions = list(dict.fromkeys(PB.describe(offer, PROF_NAMES) for offer in rows))
    return (f"Пост <a href=\"{post_link(n)}\">№{n}</a> (разобрал: {r['parsed_by']}):\n"
            + "\n".join(html.escape(x) for x in descriptions))


def ask_admins(con, n, missing):
    PB.set_field(con, n, asked=1)
    # только то, чего не хватает; цифры и город — образец, вписать свои
    how = []
    if "место" in missing:
        how.append(f"Место: <code>/mesto {n} Город</code>. Несколько городов укажи через запятую.")
    if "ставку" in missing:
        how.append(f"Ставка из поста (если есть): <code>/stavka {n} 4000-6000 смена</code> — цифры замени на свои")
    text = (vac_card(con, n) + f"\n\n❓ Не нашёл {' и '.join(missing)} — без этого пост не попадёт "
            f"в подборку с фильтром, в дайджест и /zp.\n" + "\n".join(how) +
            ("\nВ посте ставки нет — жми «Пропустить»." if "ставку" in missing else ""))
    btns = ([("📍 Москва", f"pm:{n}:msk")] if "место" in missing else []) + [("Пропустить", f"pm:{n}:skip")]
    for aid in ADMIN_IDS:
        try:
            send(aid, text, kb([btns]))
        except TgError as e:
            log.warning("ask_admins: %s", e)


UNIT_WORDS = {"смена": "shift", "смену": "shift", "выход": "shift", "час": "hour", "ч": "hour",
              "мес": "month", "месяц": "month"}


ADMIN_HELP = (
    "🛠 <b>Команды админа</b>\n\n"
    "📝 <b>Посты</b>\n"
    "Перешли вакансию или вставь текст — бот соберёт пост, в канал только по кнопке.\n"
    "/post — как работают посты через бота\n"
    "/ochered — запланированные посты: перенести, выпустить, убрать\n"
    "/raw N — что бот сохранил под постом №N\n"
    "/delpost N — убрать из базы пост, удалённый из канала\n"
    "/obrazcy [дни] — файл с образцами постов для проверки правок (переслать Claude)\n\n"
    "💰 <b>Зарплаты</b>\n"
    "/zp — таблица зарплат по живым вакансиям\n"
    "/rate_stats — сравнение ставок, выборки и статистика\n"
    "/zp_why проф ступень — из каких постов зарплата (<code>/zp_why kalyan 1to3</code>)\n"
    "/zp_post — индекс зарплат: превью, в канал по кнопке\n"
    "/zp_push — отправить zp.json для сайта сейчас\n"
    "<i>проф: kalyan bar waiter cook hostess barista staff · ступень: none lt1 1to3 gt3</i>\n\n"
    "🔎 <b>Разбор вакансий</b>\n"
    "/vac N — как бот разобрал пост №N\n"
    "/mesto N Город — поправить место (<code>/mesto 65 Химки</code>)\n"
    "/stavka N сумма ед — поправить ставку (<code>/stavka 65 4000-6000 смена</code>)\n"
    "/mesto N авто — восстановить место по списку станций\n"
    "/reparse [дни] — переразобрать посты за 14 дней (или за указанные)\n\n"
    "🔔 <b>Подборка и рассылка</b>\n"
    "/podbor — подборка вакансий\n"
    "/rass — рассылка и очередь · /rass ID — детали запроса\n"
    "/testrass — показать себе рассылку, как её видит соискатель\n\n"
    "📰 <b>Дайджест</b>\n"
    "/digest — превью дайджеста (сам выходит по понедельникам в 15:00)\n"
    "/digest N — просмотр замены подписи закреплённого дайджеста №N\n"
    "/digest_pin N — записать закреплённый дайджест (бот открепит его при выходе следующего)\n\n"
    "📋 <b>Анкеты</b>\n"
    "/anketa — пройти анкету соискателя\n"
    "/anketas — последние анкеты\n"
    "/anketa_recover — проверка неподтверждённых публикаций\n"
    "/anketa_pin — сообщение с кнопкой для закрепа в чате\n"
    "/anketa_zavtra — прислать себе сейчас письмо «за сутки вышли новые вакансии» (тест)\n"
    "/kandidaty — анкеты глазами работодателя\n"
    "/empsubs — подписки работодателей\n\n"
    "🤝 <b>Позови друзей</b> (тест)\n"
    "/priglas_help — команды приглашений: экран, анонс, демо, выплата, /ref\n\n"
    "📊 /weekly — проверка данных за две недели\n"
    "📈 /retention — удержание · /retention неделя · /retention месяц\n"
    "📊 /stats — статистика · /stats день · /stats неделя · /stats все\n"
    "📊 /maxstats — статистика MAX · /maxstats день · /maxstats неделя\n"
    "🔗 /maxlinks — ссылки MAX для рекламы и закрепа\n"
    "❓ /help — этот список"
)


def on_admin(con, msg, text):
    chat = msg["chat"]["id"]
    cmd, *args = text.split()
    cmd = cmd.split("@")[0].lower()
    if cmd == "/help":
        send(chat, ADMIN_HELP + ("\n🎓 /schools — приглашения выпускников" if SC.owner(sys.modules[__name__], msg) else ""))
        return
    if cmd in IV.CMDS:
        IV.on_admin(con, chat, msg["from"]["id"], cmd, args)
        return
    if cmd == "/delpost":   # пост удалили из канала — убираем из базы (подборка, дайджест, /zp, рассылка)
        n = int(args[0]) if args and args[0].isdigit() else 0
        c1 = con.execute("DELETE FROM posts WHERE message_id=?", (n,)).rowcount
        con.execute("DELETE FROM vac WHERE message_id=?", (n,))
        con.execute("DELETE FROM sub_queue WHERE message_id=?", (n,))
        con.commit()
        send(chat, f"🗑 Пост №{n} убран из базы бота." if c1 else f"Поста №{n} в базе нет.")
        return
    if cmd == "/raw":   # что лежит в базе под номером поста: время и начало текста
        n = int(args[0]) if args and args[0].isdigit() else 0
        r = con.execute("SELECT * FROM posts WHERE message_id=?", (n,)).fetchone()
        if not r:
            send(chat, f"Поста №{n} в базе нет.")
        else:
            t = time.strftime("%d.%m %H:%M", time.gmtime(r["date"] + 3 * 3600))
            own = con.execute("SELECT 1 FROM state WHERE key=?", (f"own_post:{n}",)).fetchone()
            send(chat, f"Пост №{n} · {t} МСК · {'через бота' if own else 'вручную/из канала'}\n\n"
                       f"{html.escape((r['text'] or '')[:900])}")
        return
    if cmd == "/rate_stats":
        send(chat, RC.stats(con))
        return
    if cmd == "/zp":
        send(chat, ZP.table(con))
        return
    if cmd == "/zp_push":   # отправить zp.json на GitHub сейчас (не ждать суток)
        try:
            ok = ZP.gh_push(ZP.export_data(con))
            if ok:
                ZP.mark_pushed(con)
            send(chat, "✅ zp.json отправлен на GitHub. Через 1–2 минуты будет на Pages." if ok else
                       "⚠️ Не заданы GH_ZP_REPO / GH_ZP_TOKEN в /etc/ddbot.env.")
        except Exception as e:
            send(chat, f"❌ {html.escape(str(e))}\n403 — у ключа нет права Contents: Read and write на этот репозиторий; "
                       f"401 — ключ неверный или отозван; 404 — неверное имя репозитория.")
        return
    if cmd == "/zp_why":   # /zp_why kalyan 1to3 — из каких вакансий посчитана вилка
        send(chat, ZP.why(con, args[0] if args else "kalyan", args[1] if len(args) > 1 else "1to3"))
        return
    if cmd == "/podbor":
        uid = msg["from"]["id"]
        pb_open(con, uid, chat)
    elif cmd == "/anketa_pin":
        AN.admin_pin(con, chat)
    elif cmd == "/anketas":
        AN.admin_list(con, chat)
    elif cmd == "/anketa_recover":
        AN.recover_admin(con,chat,args)
    elif cmd == "/anketa_zavtra":
        if not AN.followup_tick(con, force_uid=msg["from"]["id"]):
            send(chat, "Письма «на завтра» нет: опубликуй свою анкету (/anketa) — или под неё нет вакансий за 7 дней. "
                       "Письмо можно получить один раз на одну публикацию.")
    elif cmd == "/empsubs":
        AN.admin_empsubs(con, chat)
    elif cmd == "/kandidaty":
        AN.emp_start(con, msg["from"]["id"], chat)
    elif cmd == "/digest":
        if args and chat == msg["from"]["id"]:
            DG.update_pin(con, chat, args)
        else:
            DG.run(con, manual_chat=chat)
    elif cmd == "/digest_pin":
        DG.set_pin(con, chat, args[0] if args else "")
    elif cmd == "/testrass":
        on_testrass(con, msg)
    elif cmd == "/rass":
        if chat == msg.get("from", {}).get("id"):
            if args and args[0].isdigit() and len(args[0]) <= 18:
                MA.detail(sys.modules[__name__], con, chat, int(args[0]))
            else:
                MA.report(sys.modules[__name__], con, chat)
    elif cmd == "/vac" and args and args[0].isdigit():
        send(chat, vac_card(con, int(args[0])))
    elif cmd == "/mesto" and len(args) >= 2 and args[0].isdigit():
        if args[1:]==["авто"]:
            n=int(args[0])
            ok=correct_vacancy(con,n,restore=True)
            send(chat, vac_card(con,n) if ok else "Не удалось однозначно определить список станций. Место оставил без изменений.")
            return
        raw=" ".join(args[1:])
        if "," in raw:
            cities=list(dict.fromkeys(PB.canon_city(part.strip()) for part in raw.split(",")))
            if None in cities or len(cities)<2:
                return send(chat,"Укажи разные города через запятую, например Москва, Красногорск.")
            correct_vacancy(con,int(args[0]),city=cities[0],cities=cities)
            return send(chat,vac_card(con,int(args[0])))
        city = PB.canon_city(raw)
        if not city:
            send(chat, "Не знаю такой город. Пиши как на сайте: Химки, Красногорск, Москва.")
            return
        correct_vacancy(con, int(args[0]), city=city)
        send(chat, vac_card(con, int(args[0])))
    elif cmd == "/stavka" and len(args) >= 2 and args[0].isdigit():
        nums = [int(x) for x in re.findall(r"\d+", args[1])]
        unit = UNIT_WORDS.get((args[2] if len(args) > 2 else "смена").lower().strip("."), "shift")
        if not nums:
            send(chat, "Формат: /stavka 65 4000-6000 смена")
            return
        correct_vacancy(con, int(args[0]), sal_min=nums[0], sal_max=nums[1] if len(nums) > 1 else None, unit=unit)
        send(chat, vac_card(con, int(args[0])))
    elif cmd == "/reparse":
        days = int(args[0]) if args and args[0].isdigit() else 14
        since = int(time.time()) - days * 86400
        ids = [r["message_id"] for r in con.execute(
            "SELECT message_id FROM posts WHERE date>=? ORDER BY date", (since,)).fetchall()]
        send(chat, f"Разбираю {len(ids)} постов за {days} дн… (ручные правки сохраняю)")
        for n in ids:   # «закрыто» пересчитываем по текущему правилу
            row = con.execute("SELECT text FROM posts WHERE message_id=?", (n,)).fetchone()
            con.execute("UPDATE posts SET closed=? WHERE message_id=?", (is_closed(row["text"]), n))
        con.commit()
        ok = gpt = media = 0
        no_city, no_sal, not_vac, digests = [], [], [], []
        for n in ids:
            row = con.execute("SELECT text FROM posts WHERE message_id=?", (n,)).fetchone()
            if not row or not (row["text"] or "").strip():
                media += 1  # фото/видео без текста
                continue
            f = analyze_post(con, n, force=True) or {}
            r = PB.get_vac(con, n)
            if r and r["parsed_by"] == "gpt":
                gpt += 1
            if f.get("kind") == "digest":
                digests.append(n)
                continue
            if not f.get("prof"):
                not_vac.append(n)
                continue
            if not f.get("city"):
                no_city.append(n)
            if not f.get("unit"):
                no_sal.append(n)
            if f.get("city") and f.get("unit"):
                ok += 1
        vac_total = len(ids) - media - len(not_vac) - len(digests)
        lines = [f"✅ Готово: вакансий {vac_total}, из них полностью разобрано {ok} "
                 f"(через YandexGPT: {gpt}; фото/видео без текста: {media})."]
        if digests:
            lines.append(f"Подборки (в поиск не идут): {', '.join(map(str, digests))}")
        if not_vac:
            lines.append(f"Не вакансии (промо, анонсы): {', '.join(map(str, not_vac))}")
        if no_city:
            lines.append(f"Нет места: {', '.join(map(str, no_city))}")
        if no_sal:
            lines.append(f"Нет ставки: {', '.join(map(str, no_sal))}")
        lines.append("Посмотреть пост: /vac 65 · поправить: /mesto 65 Химки, /stavka 65 4000-6000 смена")
        send(chat, "\n".join(lines))
    else:
        send(chat, "Не знаю такую команду. Все команды — /help")


def pb_get(con, uid):
    r = con.execute("SELECT value FROM state WHERE key=?", (f"pb:{uid}",)).fetchone()
    try:
        return json.loads(r["value"]) if r else {}
    except ValueError:
        return {}


def pb_set(con, uid, d):
    con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"pb:{uid}", json.dumps(d, ensure_ascii=False)))
    con.commit()


def pb_leave_city(con, uid):
    st = pb_get(con, uid)
    if st.pop("confirm", None):
        pb_set(con, uid, st)
    if "_previous" in st:
        pb_set(con, uid, st["_previous"])
        return
    if st.get("wait") == "city":
        st.pop("wait")
        st.pop("city_mid", None)
        if st.get("done"):
            st.pop("step", None)
        else:
            st["step"] = "w"
        pb_set(con, uid, st)


def pb_prof_kb(back=None):
    keys = list(T.PROFESSIONS)
    return kb([[(f"{T.PROFESSIONS[k]['emoji']} {T.PROFESSIONS[k]['name']}", f"pb:p:{k}") for k in keys[i:i + 2]]
               for i in range(0, len(keys), 2)] + [nav_row(back)])


PB_SALARY = [0, 3000, 4000, 5000, 6000, 7000]
PB_SCHED = [("Сменный 2/2, 3/3", "shift"), ("Пятидневка 5/2", "52"),
            ("Подработка, пара смен", "part"), ("Не важно", "any")]
PB_SCHED_NAMES = {k: n for n, k in PB_SCHED}


def pb_q_prof(chat_id, mid, back=None, place=None):
    if place:
        city = "Москва" if place == "msk" else place
        return edit(chat_id, mid, f"📍 <b>{html.escape(city)}</b> · город уже выбран\n\n"
                    "Кем хочешь работать? Подберу вакансии по опыту, ставке и графику.", pb_prof_kb(back))
    edit(chat_id, mid, "🔎 <b>Подборка вакансий</b>\n\nОтветь на 5 коротких вопросов — покажу вакансии "
         "из канала за неделю, которые тебе подходят.\n\n1/5 · Кем хочешь работать?", pb_prof_kb(back))


def pb_q_place(chat_id, mid):
    edit(chat_id, mid, "2/5 · 📍 Где удобно работать?",
         kb([[("Москва", "pb:w:msk"), ("Подмосковье", "pb:w:mo")], [("Не важно", "pb:w:any")],
             nav_row("pb:b:p")]))


def pb_q_exp(chat_id, mid, prefix=""):
    edit(chat_id, mid, prefix + "3/5 · 🧑‍🍳 Какой у тебя опыт?",
         kb([[(name, f"pb:e:{k}")] for k, name in T.EXPERIENCE.items()] + [nav_row("pb:b:w")]))


def pb_back(st, default):
    if st and st.get("route") and "_previous" in st and not st.get("done"):
        return "pb:prev:" + st["route"]
    return default


def pb_q_salary(chat_id, mid, st=None):
    title = "4/5 · 💰 Сколько хочешь за смену (минимум)?"
    if st and st.get("origin"):
        summary = MA.title(sys.modules[__name__], dict(st, salary=0, schedule="any"))
        title = f"🔎 <b>Подберём вакансии под тебя</b>\n{summary}\n\n💰 Сколько хочешь получать за смену минимум?"
    edit(chat_id, mid, title,
         kb([[(f"от {PB.money(v)} ₽" if v else "Не важно", f"pb:s:{v}") for v in PB_SALARY[i:i + 2]]
             for i in range(0, len(PB_SALARY), 2)] + [nav_row(pb_back(st, "pb:b:e"))]))


def pb_q_sched(chat_id, mid, st=None):
    title = "5/5 · 🕒 Какой график нужен?"
    if st and st.get("origin"):
        title = MA.title(sys.modules[__name__], dict(st, schedule="any")) + "\n\n🕒 Какой график нужен?"
    edit(chat_id, mid, title,
         kb([[(n, f"pb:g:{k}")] for n, k in PB_SCHED] + [nav_row("pb:b:s")]))


def pb_city_prompt(con, uid, chat_id, mid, st, error=False):
    text = ("Не нашёл такой город в МО 🙈 Напиши как на карте, например Красногорск"
            if error else "2/5 · 🏙 Напиши город, например Химки")
    if not error and st.get("origin"):
        text = ("📍 В каком городе Подмосковья ищешь работу?\n"
                "Напиши название, например Химки.")
    sent = edit(chat_id, mid, text, kb([nav_row(pb_back(st, "pb:b:w"))]), strict=True)
    if chat_id == uid:
        st["city_mid"] = sent["message_id"] if isinstance(sent, dict) else mid
    pb_set(con, uid, st)


PB_ASK = {"p": pb_q_prof, "w": pb_q_place,
          "e": pb_q_exp, "s": pb_q_salary, "g": pb_q_sched}
PB_STEPS = (("p", "prof"), ("w", "place"), ("e", "exp"), ("s", "salary"), ("g", "schedule"))


def pb_question(chat_id, mid, st, step):
    if step in ("s", "g") and st.get("origin") and all(st.get(k) for k in ("prof","place","exp")):
        return PB_ASK[step](chat_id, mid, st)
    return PB_ASK.get(step, pb_q_prof)(chat_id, mid)


def transition(con, uid, st, step):
    if st.get("route") and st.get("origin") in ("full", "rate"):
        event(con, uid, "search_route", f"{st['origin']}:{st['route']}:{step}")


def pb_quick(con, uid, chat_id, mid, data):
    parts = data.split(":")
    if chat_id != uid or len(parts) != 6:
        return
    source, prof, reg, exp = parts[2:]
    if (source not in ("full","rate") or prof not in T.PROFESSIONS
            or reg not in T.REGIONS or exp not in T.EXPERIENCE):
        return
    pb_leave_city(con, uid)
    previous = pb_get(con, uid)
    parent_screen(con, uid, mid, "search", "nav:full:" + prof if source == "full" else "")
    st = dict(prof=prof, exp=exp, origin=source, _previous=previous, route=secrets.token_hex(8))
    transition(con, uid, st, "start")
    event(con, uid, "pb_start", source)
    if source == "rate":
        saved = RC.last(con, uid)
        if saved and (saved["prof"], saved["reg"], saved["exp"]) == (prof, reg, exp):
            st["return_revision"] = saved["revision"]
            parent_screen(con, uid, mid, "search", "rc:jobs:" + saved["revision"])
    if reg == "mo":
        st.update(step="city", wait="city", city_first=True)
        return pb_city_prompt(con, uid, chat_id, mid, st)
    st.update(step="s", place="msk")
    pb_set(con, uid, st)
    pb_question(chat_id, mid, st, "s")


def pb_open(con, uid, chat_id, mid=None):
    pb_continue(con, uid, chat_id, mid)


def pb_continue(con, uid, chat_id, mid):
    st = pb_get(con, uid)
    if st.get("prof") and st["prof"] not in T.PROFESSIONS:
        pb_set(con, uid, {"step": "p"})
        return pb_q_prof(chat_id, mid)
    if st.get("done"):
        if st.get("prof") in T.PROFESSIONS and not st.get("step"):
            pb_show(con, uid, chat_id, mid, st)
            return
    step = st.get("step") or ("city" if st.get("wait") == "city" else
                              next((step for step, key in PB_STEPS if key not in st), "g"))
    if step == "p":
        back = "nav:jobs" if st.get("_previous") else parent_screen(con, uid, mid, "search")
        if st.get("site_place"):
            return pb_q_prof(chat_id, mid, back, st["place"])
        return pb_q_prof(chat_id, mid, back)
    if step == "city":
        return pb_city_prompt(con, uid, chat_id, mid, st)
    pb_question(chat_id, mid, st, step)


def query_id(q):
    return hashlib.sha256(json.dumps(pb_query(q), sort_keys=True).encode()).hexdigest()[:16]


def pb_result_kb(sub_state="none", uid=None, offer_anketa=False, query=None, back=None):
    """sub_state: none — не подписан; same — подписан на этот запрос; other — подписан на другой."""
    action = "sb:want:" + query_id(query) if query else "sb:on"
    bell = {"none": ("🔔 Получать такие вакансии", action),
            "same": ("🔕 Отписаться", "sb:off"),
            "pending": ("📢 Подписаться на канал", CHANNEL_INVITE),
            "other": ("🔔 Изменить условия рассылки", action)}[sub_state]
    return kb([
        [bell],
        *([[("🔕 Отменить рассылку", "sb:off")]] if sub_state == "pending" else []),
        *([[("📝 Создать анкету соискателя", "an:start")]] if offer_anketa else []),
        [("📍 Место", "pb:c:w"), ("💰 Ставка", "pb:c:s")],
        [("🕒 График", "pb:c:g"), ("🧑‍🍳 Опыт", "pb:c:e")],
        [("🆕 Новый поиск", "pb:again")],
        [("📢 Все вакансии", CHANNEL_INVITE)],
    ] + ([[IV.menu_btn(uid, source="jobs")]] if uid is not None and IV.enabled() and IV.allowed(uid) else []) + [nav_row(back)])


def sub_state(con, uid, st):
    r = con.execute("SELECT query, active, paused_at FROM subs WHERE user_id=?", (uid,)).fetchone()
    if not r or not r["active"]:
        return "none"
    if json.loads(r["query"]) != pb_query(st):
        return "other"
    return "pending" if r["paused_at"] is not None else "same"


def mail_offer(st):
    return ("🔔 <b>Не пропусти новые предложения</b>\n" + MA.title(sys.modules[__name__], st)
            + "\nВключи персональную рассылку, и я пришлю сюда новые вакансии по этим условиям.")


def pb_show(con, uid, chat_id, mid, st, returning=False):
    if st.get("prof") not in T.PROFESSIONS:
        pb_set(con, uid, {"step": "p"})
        pb_q_prof(chat_id, mid)
        return
    text = pb_result(con, st)
    state = sub_state(con, uid, st)
    if state == "same":
        text += "\n\n🔔 <i>Ты подписан: новые вакансии под этот запрос бот пришлёт сам.</i>"
    elif state == "pending":
        text += "\n\n🔔 <i>Запрос сохранён. Рассылка включится автоматически после подтверждения подписки на канал.</i>"
    else:
        text += "\n\n" + mail_offer(st)
        if state == "other":
            text += "\nСейчас у тебя другая рассылка. Для замены попрошу подтверждение."
    offer_anketa = AN.allowed(uid) and not AN.my_anketa(con, uid)
    if offer_anketa:
        text += "\n\n📝 Создай анкету, чтобы работодатели сами могли с тобой связаться."
    back = parent_screen(con, uid, mid, "search")
    edit(chat_id, mid, text, pb_result_kb(state, uid, offer_anketa, st, back))
    if returning:
        return
    event(con, uid, "podbor", json.dumps(st, ensure_ascii=False))
    transition(con, uid, st, "shown")


# порядок вопросов; после первой выдачи (done) меняется только один параметр и сразу новая выдача
PB_NEXT = {"p": "w", "w": "e", "e": "s", "s": "g"}


def pb_after(con, uid, chat_id, mid, st, step):
    event(con, uid, "pb_" + step)
    if st.get("done") or step == "g":
        st["done"] = True
        st.pop("_previous", None)
        st.pop("return_revision", None)
        st.pop("city_first", None)
        st.setdefault("place", "any")
        st.pop("step", None)
        st.pop("wait", None)
        pb_set(con, uid, st)
        pb_show(con, uid, chat_id, mid, st)
    else:
        if step == "p" and st.pop("site_place", False):
            st["step"] = "e"
            pb_set(con, uid, st)
            city = "Москва" if st["place"] == "msk" else st["place"]
            return pb_q_exp(chat_id, mid, f"📍 {html.escape(city)} · «Назад» для смены города\n\n")
        st["step"] = "s" if step == "w" and st.get("origin") and st.get("exp") else PB_NEXT[step]
        pb_set(con, uid, st)
        pb_question(chat_id, mid, st, st["step"])


def pb_quick_back(con, uid, chat_id, mid, st):
    if chat_id != uid or "_previous" not in st or st.get("done"):
        return
    if st.get("step") == "s" and st.get("city_first"):
        st.update(step="city", wait="city")
        return pb_city_prompt(con, uid, chat_id, mid, st)
    pb_set(con, uid, st["_previous"])
    RM.record_flow(con, uid, "other")
    if st.get("origin") == "rate":
        rev = st.get("return_revision")
        if rev and RC.allowed(sys.modules[__name__], uid):
            return RC.callback(sys.modules[__name__], con, uid, chat_id, "rc:jobs:" + rev, mid)
        return edit(chat_id, mid, welcome(con, uid), home_kb(con, uid))
    prof = st["prof"]
    if member(con, uid, 0) is True:
        return edit(chat_id, mid, full_text(con, prof), final_kb(uid, con, prof, mid))
    return edit(chat_id, mid, T.NEED_SUB, kb([[("📢 Подписаться на канал", CHANNEL_INVITE)],
                                             [("🔓 Открыть полный разбор", "f:" + prof)], nav_row()]))


def pb_callback(con, uid, chat_id, mid, data):
    st = pb_get(con, uid)
    st.pop("city_mid", None)
    st.pop("confirm", None)
    _, step, val = (data.split(":", 2) + ["", "", ""])[:3]
    if step == "prev":
        if st.get("route") == val:
            return pb_quick_back(con, uid, chat_id, mid, st)
        return
    # Already sent salary/city prompts used the five-question flow's callbacks.
    if "_previous" in st and st.get("origin") and step == "b" and (
            (val == "e" and st.get("step") == "s") or
            (val == "w" and st.get("step") == "city")):
        return pb_quick_back(con, uid, chat_id, mid, st)
    if step == "quick":
        return pb_quick(con, uid, chat_id, mid, data)
    if step in ("c", "b"):  # изменить фильтр либо вернуться к предыдущему вопросу
        choosing_city = st.get("wait") == "city"
        st.pop("wait", None)
        if step == "b" and st.get("done") and not choosing_city:
            st.pop("step", None)
            pb_show(con, uid, chat_id, mid, st, returning=True)
        elif val in PB_ASK and val != "city":
            st["step"] = val
            pb_set(con, uid, st)
            if val == "p":
                return pb_continue(con, uid, chat_id, mid)
            pb_question(chat_id, mid, st, val)
    elif step == "again" and st.get("done"):
        st.pop("step", None)
        pb_set(con, uid, dict(step="p", _previous=st))
        event(con, uid, "pb_start")
        return pb_q_prof(chat_id, mid, "nav:jobs")
    elif step == "new":
        st = {"step": "p"}
        event(con, uid, "pb_start")
        pb_set(con, uid, st)
        pb_q_prof(chat_id, mid)
    elif step == "p" and val not in T.PROFESSIONS:
        st = {"step": "p"}
        pb_q_prof(chat_id, mid)
    elif step == "p" and val in T.PROFESSIONS:
        if st.get("prof") != val:
            st.pop("origin", None)
            st.pop("route", None)
        st["prof"] = val
        st.pop("wait", None)
        pb_after(con, uid, chat_id, mid, st, "p")
    elif "prof" not in st:
        edit(chat_id, mid, "Давай начнём заново 🙂", kb([[PODBOR_BTN], nav_row()]))
    elif step == "w" and val in ("msk", "mo", "any"):
        if val == "mo":
            st["wait"] = "city"
            st["step"] = "city"
            return pb_city_prompt(con, uid, chat_id, mid, st)
        else:
            st.pop("wait", None)
            st["place"] = val
            pb_after(con, uid, chat_id, mid, st, "w")
    elif step == "e" and val in T.EXPERIENCE:
        st["exp"] = val
        pb_after(con, uid, chat_id, mid, st, "e")
    elif step == "s" and val.isdigit():
        st["salary"] = int(val)
        pb_after(con, uid, chat_id, mid, st, "s")
    elif step == "g" and val in PB_SCHED_NAMES:
        if not st.get("done") and any(key not in st for key in ("prof", "place", "exp", "salary")):
            missing = next(step for step, key in PB_STEPS if key not in st)
            st["step"] = missing
            pb_set(con, uid, st)
            pb_question(chat_id, mid, st, missing)
            return
        st["schedule"] = val
        pb_after(con, uid, chat_id, mid, st, "g")
    pb_set(con, uid, st)


def pb_city_text(con, msg, text):
    uid = msg["from"]["id"]
    chat = msg["chat"]["id"]
    touch_user(con, uid)
    RM.record_flow(con, uid, "podbor")
    st = pb_get(con, uid)
    city = PB.canon_city(text)
    mid = st.pop("city_mid", None) if chat == uid else None
    if not city:
        return pb_city_prompt(con, uid, chat, mid, st, error=True)
    st.pop("wait", None)
    st["place"] = "msk" if city == PB.MOSCOW else city
    pb_after(con, uid, chat, mid, st, "w")
    pb_set(con, uid, st)


PB_MAX = 8    # сколько подходящих показываем
PB_NEAR = 3   # сколько похожих добавляем, если подходящих мало


def plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    return {1: one, 2: few, 3: few, 4: few}.get(n % 10, many)


def pb_result(con, st):
    exact, near = PB.match(con, st)
    p = T.PROFESSIONS[st["prof"]]
    place = {"msk": "Москва", "any": "Москва и МО"}.get(st.get("place"), st.get("place"))
    head = f"🔎 <b>{p['emoji']} {p['name']} · {html.escape(place)}</b>"
    if st.get("salary"):
        head += f" · от {PB.money(st['salary'])} ₽/смена"
    extra = [T.EXPERIENCE.get(st.get("exp"), "")]
    if st.get("schedule") not in (None, "any"):
        extra.append(PB_SCHED_NAMES.get(st["schedule"], ""))
    lines = [head, "<i>" + html.escape(" · ".join(x for x in extra if x)) + "</i>", ""]
    def item(r, diffs=None):
        s = f"• <a href=\"{post_link(r['message_id'])}\">{html.escape(vac_title(r['text'], title=r['title']))}</a>\n" \
            f"   {html.escape(PB.place_str(r))} · {html.escape(PB.salary_str(r))}"
        if diffs:
            s += f"\n   <i>{html.escape('; '.join(diffs))}</i>"
        return s
    show_exact = exact[:PB_MAX]
    show_near = near[:max(PB_NEAR, PB_MAX - len(show_exact))] if len(show_exact) < PB_MAX else []
    if exact:
        lines.append(f"✅ <b>{plural(len(exact), 'Нашлась', 'Нашлись', 'Нашлись')} {len(exact)} "
                     f"{plural(len(exact), 'вакансия', 'вакансии', 'вакансий')}</b> — "
                     f"это {'единственная подходящая' if len(exact) == 1 else 'все подходящие'} за 7 дней"
                     + (f", показаны первые {len(show_exact)}:" if len(exact) > len(show_exact) else ":"))
        lines += [item(r) for r, _ in show_exact]
    else:
        lines.append("Пока за 7 дней нет вакансий, полностью подходящих под твой запрос.")
    if show_near:
        lines += ["", "🔸 <b>Похожие вакансии — условия отличаются или требуют уточнения:</b>"]
        lines += [item(r, d) for r, d in show_near]
        if len(near) > len(show_near):
            rest = len(near) - len(show_near)
            lines.append(f"<i>…и ещё {rest} {plural(rest, 'похожая', 'похожие', 'похожих')}.</i>")
    if not exact:
        lines += ["", "Попробуй изменить место, ставку или график кнопками ниже. "
                      f"Новые вакансии выходят в канале каждый день — хэштег {p['tag']}."]
    return "\n".join(lines)


# ---------- рассылка новых вакансий (тест: только ADMIN_IDS) ----------

SUB_DAILY_MAX = 3          # не больше 3 отдельных сообщений в день, остальное — вечерней сводкой
QUIET_FROM, QUIET_TO = 22, 10   # с 22:00 до 10:00 по Москве не пишем — копим до утра
DIGEST_HOURS = (10, 20)    # когда отправляем накопленное: утром и вечером
INACTIVE_DAYS = 30         # не заходил в бота месяц — спрашиваем, нужна ли рассылка
PING_WAIT_DAYS = 3         # не ответил — выключаем


def msk_now():
    return time.gmtime(time.time() + 3 * 3600)


def pb_query(st):
    return {k: st.get(k) for k in ("prof", "place", "exp", "salary", "schedule")}


def query_title(q):
    p = T.PROFESSIONS.get(q.get("prof"), {})
    place = {"msk": "Москва", "any": "Москва и МО"}.get(q.get("place"), q.get("place") or "Москва и МО")
    parts = [f"{p.get('emoji', '')} {p.get('name', '')}".strip(), place]
    if q.get("salary"):
        parts.append(f"от {PB.money(q['salary'])} ₽/смена")
    if q.get("schedule") not in (None, "any"):
        parts.append(PB_SCHED_NAMES.get(q["schedule"], ""))
    return " · ".join(x for x in parts if x)


def vac_line(r):
    s = f"<a href=\"{post_link(r['message_id'])}\">{html.escape(vac_title(r['text'], title=r['title']))}</a>\n" \
        f"📍 {html.escape(PB.place_str(r))} · 💰 {html.escape(PB.salary_str(r))}"
    if PB.schedule_str(r):
        s += f" · 🕒 {html.escape(PB.schedule_str(r))}"
    if r["noexp"] == 1:
        s += " · без опыта"
    return s


def sub_kb(menu=False):
    return kb([[("⚙️ Изменить запрос", "sb:edit"), ("🔕 Отписаться", "sb:off")],
               [("📢 Все вакансии", CHANNEL_INVITE)]] + ([nav_row("nav:jobs")] if menu else [[("🏠 В меню","bottom:menu")]]))


def sub_callback(con, uid, chat_id, mid, data, *, menu=False):
    def respond(text, markup):
        if menu:
            return edit(chat_id, mid, text, markup)
        return send(chat_id, text, markup)

    st = pb_get(con, uid)
    if data in ("sb:exp_off","sb:exp_on") and chat_id == uid:
        return MA.toggle_experience(sys.modules[__name__],con,uid,mid,data=="sb:exp_on")
    if data.startswith(("sb:near:", "sb:filters:", "sb:unchanged:", "sb:stop:")):
        _, action, token = data.split(":",2)
        sub = con.execute("SELECT * FROM subs WHERE user_id=?", (uid,)).fetchone()
        if chat_id != uid or not token.isdigit():
            return
        if not sub or not sub["active"]:
            return edit(chat_id,mid,"🔕 Рассылка уже выключена.",kb([[PODBOR_BTN], nav_row()]))
        if (MA.requested(con,sub) > int(token) or sub["paused_at"] is not None
                or not DL.seen(con,"no_match",uid,int(token))):
            return edit(chat_id,mid,"Условия или статус рассылки изменились.",sub_kb())
        if action == "unchanged":
            return edit(chat_id,mid,"✅ Условия рассылки остались прежними.",sub_kb())
        if action == "filters":
            query = json.loads(sub["query"])
            pb_set(con,uid,dict(query,done=True))
            return send(chat_id,"⚙️ <b>Что изменить?</b>\n" + MA.title(sys.modules[__name__],query)
                        + "\n\nЧтобы сохранить изменения, включи рассылку под новой подборкой.",
                        kb([[("📍 Место","pb:c:w"),("💰 Ставка","pb:c:s")],
                            [("🕒 График","pb:c:g"),("🧑‍🍳 Опыт","pb:c:e")],
                            [("🆕 Новый поиск","pb:new")]]))
        data = "sb:off" if action == "stop" else "sb:edit"
    if data.startswith(("sb:want:", "sb:replace:", "sb:keepold:")):
        if chat_id != uid:
            return
        _, action, token = data.split(":", 2)
        if action == "keepold":
            if st.get("confirm") == token:
                st.pop("confirm")
                pb_set(con, uid, st)
            return edit(chat_id, mid, "Рассылку оставил без изменений.", kb([nav_row("nav:jobs")]))
        if token.split(":")[0] != query_id(st):
            return edit(chat_id, mid, "Условия поиска изменились. Открой актуальную подборку.", kb([[PODBOR_BTN], nav_row()]))
        if action == "want":
            event(con, uid, "mail_click", st.get("origin", "search"))
            transition(con, uid, st, "click")
            RM.record_action(con, uid, "sb:on")
            data = "sb:on"
    if data == "sb:on" or data.startswith("sb:replace:"):
        if not (st.get("done") and not st.get("step") and st.get("prof") in T.PROFESSIONS):
            event(con, uid, "mail_stale")
            send(chat_id, "Открой актуальную подборку, чтобы включить рассылку.", kb([[PODBOR_BTN], nav_row()]))
            return
        q = pb_query(st)
        previous = con.execute("SELECT query, active, paused_at FROM subs WHERE user_id=?", (uid,)).fetchone()
        same = bool(previous and previous["active"] and json.loads(previous["query"]) == q)
        replacing = previous and previous["active"] and not same
        if replacing:
            old = json.loads(previous["query"])
            token = query_id(q) + ":" + query_id(old)
            if data == "sb:on":
                st["confirm"] = token
                pb_set(con, uid, st)
                return edit(chat_id, mid, "🔔 <b>Заменить текущую рассылку?</b>\n\nСейчас\n"
                            + MA.title(sys.modules[__name__], old) + "\n\nНовые условия\n"
                            + MA.title(sys.modules[__name__], q),
                            kb([[("Да, заменить", "sb:replace:" + token)],
                                [("Оставить прежнюю", "sb:keepold:" + token)], nav_row()]))
            if data != "sb:replace:" + token or st.get("confirm") != token:
                return edit(chat_id, mid, "Подтверждение устарело. Рассылка не изменилась.", kb([[PODBOR_BTN], nav_row()]))
            st.pop("confirm")
            pb_set(con, uid, st)
        elif data.startswith("sb:replace:"):
            return edit(chat_id, mid, "Статус рассылки изменился. Открой подборку заново.", kb([[PODBOR_BTN], nav_row()]))
        checked = True if uid in ADMIN_IDS else member(con, uid, 0)
        paused = None if checked is True else (previous["paused_at"] if same and previous["paused_at"] is not None else int(time.time()))
        con.execute("INSERT INTO subs(user_id, query, active, created, day, sent_today, ping_at, paused_at) "
                    "VALUES(?,?,1,?,?,0,NULL,?) ON CONFLICT(user_id) DO UPDATE SET query=excluded.query, "
                    "active=1, ping_at=NULL, paused_at=excluded.paused_at",
                    (uid, json.dumps(q, ensure_ascii=False), int(time.time()), "", paused))
        con.commit()
        if not same:
            event(con, uid, "sub_on", json.dumps(q, ensure_ascii=False))
            transition(con, uid, st, "requested")
        if checked is True and (not same or previous["paused_at"] is not None):
            event(con, uid, "sub_ready")
        if not menu:
            pb_show(con, uid, chat_id, mid, st)
        if checked is True:
            respond("✅ <b>Персональная рассылка подключена!</b>\n\n"
                 "Как только появится подходящая вакансия, пришлю её сюда.\n\n"
                 f"<i>{html.escape(query_title(q))}</i>\n\n"
                 "До 3 отдельных вакансий в день. Остальные — в сводках. Ночью не беспокою. "
                 + MA.experience_hint(con,uid,q) +
                 "Выключить всю рассылку можно кнопкой «🔕 Отписаться» ниже.", sub_kb(menu))
        else:
            instruction = ("Подпишись на канал, и я автоматически начну присылать подходящие тебе вакансии."
                           if checked is False else
                           "Пока не удалось проверить подписку на канал. Если ты уже подписан, рассылка включится автоматически после проверки.")
            respond("🔔 <b>Твой запрос сохранён!</b>\n\n" + instruction +
                 "\nВозвращаться в бот и нажимать дополнительные кнопки не нужно.",
                 kb([[("📢 Подписаться на канал", CHANNEL_INVITE)], [("🔕 Отменить рассылку", "sb:off")], nav_row("nav:jobs" if menu else None)]))
    elif data == "sb:off":
        con.execute("UPDATE subs SET active=0 WHERE user_id=?", (uid,))
        con.execute("DELETE FROM sub_queue WHERE user_id=?", (uid,))
        con.commit()
        event(con, uid, "sub_off")
        respond("🔕 Рассылка выключена. Включить снова — кнопкой «🔔» под подборкой.",
             kb([[("🔎 Открыть подборку", "sb:edit")], nav_row()]))
    elif data == "sb:edit":
        r = con.execute("SELECT query FROM subs WHERE user_id=?", (uid,)).fetchone()
        if r:
            st = json.loads(r["query"])
            st["done"] = True
            st.pop("step", None)
            st.pop("wait", None)
            pb_set(con, uid, st)
        if st.get("done"):
            pb_show(con, uid, chat_id, mid if menu else None, st)
        else:
            pb_open(con, uid, chat_id, mid if menu else None)
    elif data == "sb:back":
        if member(con, uid, 0) is True:
            complete_pending(con, uid)
        else:
            send(chat_id, "Пока не вижу тебя в канале. Подпишись — рассылка включится автоматически 👇",
                 kb([[("📢 Подписаться на канал", CHANNEL_INVITE)]]))
    elif data == "sb:keep":
        con.execute("UPDATE subs SET ping_at=NULL WHERE user_id=?", (uid,))
        con.commit()
        touch_user(con, uid)
        edit(chat_id, mid, "👍 Оставил рассылку. Пришлю, как появятся новые вакансии.", sub_kb())


def correct_vacancy(con, message_id, restore=False, **fields):
    before = con.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id) "
                         "WHERE v.message_id=? AND p.closed=0", (message_id,)).fetchone()
    if restore:
        if not PB.restore_station_list(con, message_id):
            return False
    else:
        PB.set_field(con, message_id, manual=True, **fields)
    if before and (before["date"] or 0) >= int(time.time()) - MA.WEEK:
        try:
            _route_vacancy(con, message_id, before)
        except Exception:
            log.exception("rechecking corrected vacancy %s", message_id)
    return True


def notify_subscribers(con, message_id):
    _route_vacancy(con, message_id, None)


def _route_vacancy(con, message_id, before):
    r = con.execute("SELECT v.*, p.text FROM vac v JOIN posts p ON p.message_id=v.message_id "
                    "WHERE v.message_id=? AND p.closed=0", (message_id,)).fetchone()
    if not r or (r["kind"] or "vacancy") != "vacancy":
        return
    if before is None:
        try:
            GR.enqueue(sys.modules[__name__],con,r)
        except Exception:
            log.exception("Graduate queue failed")
    targets=[]
    for sub in con.execute("SELECT * FROM subs WHERE active=1").fetchall():
        uid=sub["user_id"]
        if not podbor_allowed(uid) or DL.seen(con,"vac",uid,message_id):
            continue
        try:
            q=json.loads(sub["query"])
            if before is not None:
                if r["date"] < MA.requested(con, sub):
                    continue
                old = PB.for_query(before,q)
                if not PB.offer_expired(old) and not PB.compare(old,q):
                    continue
            offer=PB.for_query(r,q)
            if PB.offer_expired(offer) or PB.compare(offer,q):
                continue
        except Exception:
            log.exception("matching vacancy %s for subscriber %s",message_id,uid)
            continue
        if not RP.replace_queued(con,"sub_queue",uid,r):
            continue
        targets.append((sub,offer))
        con.execute("INSERT OR IGNORE INTO sub_queue VALUES(?,?,?)",(uid,message_id,int(time.time())))
    # All recipients' items are durable before the first network call.
    con.commit()
    for sub,offer in targets:
        try:
            if before is not None and sub["paused_at"] is not None:
                continue  # queued, will be rechecked on resume
            deliver(con,sub,offer)
        except Exception:
            log.exception("vacancy delivery %s to %s; queued",message_id,sub["user_id"])


def deliver(con, sub, r, force=False):
    """Сразу, если день и лимит не исчерпан; иначе — в очередь до сводки.
    Рассылка — только подписчикам канала: отписался → пауза, копим вакансии за последние 7 дней."""
    uid = sub["user_id"]
    mid = r["message_id"]
    if DL.seen(con,"vac",uid,mid):
        return "duplicate"
    # Persist the item before attempting any network send.
    con.execute("INSERT OR IGNORE INTO sub_queue VALUES(?,?,?)",(uid,mid,int(time.time())))
    con.commit()
    if not force and pending_blocked(con,uid):
        return "paused"
    if not force and uid not in ADMIN_IDS:
        state = member(con, uid)
        if state is not True:
            con.execute("INSERT OR IGNORE INTO sub_queue VALUES(?,?,?)", (uid, r["message_id"], int(time.time())))
            con.commit()
            if state is False:
                pause_sub(con, sub)
            return "paused"
        if sub["paused_at"]:   # вернулся в канал — снимаем паузу и отдаём накопленное одной сводкой
            con.execute("INSERT OR IGNORE INTO sub_queue VALUES(?,?,?)", (uid, r["message_id"], int(time.time())))
            resume_sub(con, uid)
            return "resumed"
    now = msk_now()
    today = time.strftime("%Y-%m-%d", now)
    sent = sub["sent_today"] if sub["day"] == today else 0
    quiet = now.tm_hour >= QUIET_FROM or now.tm_hour < QUIET_TO
    if not force and (quiet or sent >= SUB_DAILY_MAX):
        con.execute("INSERT OR IGNORE INTO sub_queue VALUES(?,?,?)",
                    (sub["user_id"], r["message_id"], int(time.time())))
        con.commit()
        return "queued"
    q = json.loads(sub["query"])
    text = (f"🔔 <b>Новая вакансия под твой запрос</b>\n<i>{html.escape(query_title(q))}</i>\n\n" + vac_line(r))
    markup=sub_kb()
    ids=DL.claim(con,"vac",uid,[mid])
    if not ids:
        return "duplicate"
    try:
        send(uid,text,markup)
    except TgUncertain:
        DL.record_uncertain(con,"vac",uid,ids)
        return "uncertain"
    except TgError as e:
        DL.release(con,"vac",uid,ids)
        log.warning("deliver %s: %s", uid, e)
        if isinstance(e,TgBlocked):
            set_pending_blocked(con,uid,True)
        elif DL.terminal(e):
            con.execute("UPDATE subs SET active=0 WHERE user_id=?", (uid,))
            con.commit()
        return "error"
    DL.finish(con,"vac",uid,ids,"sent")
    con.execute("DELETE FROM sub_queue WHERE user_id=? AND message_id=?",(uid,mid))
    con.execute("UPDATE subs SET day=?, sent_today=? WHERE user_id=?", (today, sent + 1, uid))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"sub_sent",str(mid)))
    con.commit()
    return "sent"


PAUSE_TEXT = ("⏸ <b>Рассылка вакансий на паузе</b>\n\n"
              "Она работает для подписчиков канала — а тебя там сейчас нет. "
              "Когда вернёшься, я проверю накопившиеся вакансии за последние 7 дней и пришлю те, что ещё открыты и подходят тебе.")


def pause_sub(con, sub):
    if sub["paused_at"]:
        return   # уже предупредили — второй раз не пишем
    uid = sub["user_id"]
    con.execute("UPDATE subs SET paused_at=? WHERE user_id=?", (int(time.time()), uid))
    con.commit()
    event(con, uid, "sub_pause")
    try:
        send(uid, PAUSE_TEXT, kb([[("📢 Вернуться в канал", CHANNEL_INVITE)],
                                  [("🔕 Выключить", "sb:off")]]))
    except TgBlocked:
        set_pending_blocked(con,uid,True)
    except TgError as e:
        log.warning("pause %s: %s", uid, e)


def resume_sub(con, uid, confirm=False):
    if pending_blocked(con, uid):
        return 0
    sub = con.execute("SELECT active, paused_at FROM subs WHERE user_id=?", (uid,)).fetchone()
    if not sub or not sub["active"] or sub["paused_at"] is None:
        return 0
    if con.execute("SELECT 1 FROM sub_queue WHERE user_id=?", (uid,)).fetchone():
        if not QUIET_TO <= msk_now().tm_hour < QUIET_FROM:
            return 0
    try:
        n = send_digest(con, uid, force=True)
    except TgBlocked:
        set_pending_blocked(con, uid, True)
        return 0
    if not n and confirm:
        ids=DL.claim(con,"resume",uid,[sub["paused_at"]])
        if ids:
            try:
                send(uid, "✅ <b>Персональная рассылка подключена!</b>\n\n"
                     "Как только появится подходящая вакансия, пришлю её сюда.", sub_kb())
            except TgUncertain:
                DL.record_uncertain(con,"resume",uid,ids)
            except TgBlocked:
                DL.release(con,"resume",uid,ids)
                set_pending_blocked(con, uid, True)
                return 0
            except TgError:
                DL.release(con,"resume",uid,ids)
                raise
            else:
                DL.finish(con,"resume",uid,ids,"sent")
    con.execute("UPDATE subs SET paused_at=NULL WHERE user_id=?", (uid,))
    con.commit()
    event(con, uid, "sub_resume")
    event(con, uid, "sub_ready")
    return n


def send_digest(con, uid, force=False):
    sub0 = con.execute("SELECT * FROM subs WHERE user_id=?", (uid,)).fetchone()
    if not sub0 or not sub0["active"] or (not force and pending_blocked(con,uid)):
        return 0
    if not force and uid not in ADMIN_IDS:
        state = member(con, uid)
        if state is None:
            raise TgError("membership check unavailable; digest retained")
        if state is False:
            pause_sub(con, sub0)
            return 0
        if sub0["paused_at"]:
            return resume_sub(con, uid)
    rows = con.execute(
        "SELECT v.*, p.text FROM sub_queue q JOIN vac v ON v.message_id=q.message_id "
        "JOIN posts p ON p.message_id=q.message_id WHERE q.user_id=? AND p.closed=0 AND v.date>=? ORDER BY v.date DESC, v.message_id DESC",
        (uid,int(time.time())-MA.WEEK)).fetchall()
    # Re-evaluate queued posts against the current query: filters could have changed
    # or the post could have been edited/closed since it entered the queue.
    q = json.loads(sub0["query"])
    rows = PB.matching_unique([r for r in rows if not DL.seen(con,"vac",uid,r["message_id"])], q)
    if not rows:
        con.execute("DELETE FROM sub_queue WHERE user_id=?", (uid,))
        con.commit()
        return 0
    shown,remaining=rows[:10],rows[10:]
    text=digest_text(q,shown)
    if remaining:
        text+=f"\n<i>Ещё {len(remaining)} — в следующей сводке.</i>"
    markup=sub_kb()
    ids=DL.claim(con,"vac",uid,[r["message_id"] for r in shown])
    if not ids: return 0
    n=len(ids)
    try:
        send(uid,text,markup)
    except TgUncertain:
        DL.record_uncertain(con,"vac",uid,ids)
        return 0
    except TgError as e:
        DL.release(con,"vac",uid,ids)
        if isinstance(e, TgBlocked):
            set_pending_blocked(con,uid,True)
            if force:
                raise
            return 0
        if DL.terminal(e):
            con.execute("UPDATE subs SET active=0 WHERE user_id=?",(uid,))
            con.commit()
            return 0
        raise
    DL.finish(con,"vac",uid,ids,"sent")
    retain=[r["message_id"] for r in remaining]
    if retain:
        con.execute("DELETE FROM sub_queue WHERE user_id=? AND message_id NOT IN ("+",".join("?" for _ in retain)+")",(uid,*retain))
    else:
        con.execute("DELETE FROM sub_queue WHERE user_id=?", (uid,))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"sub_digest",str(n)))
    con.commit()
    return n


def digest_text(q,rows):
    n=len(rows)
    lines = [f"🔔 <b>{n} {plural(n, 'новая вакансия', 'новые вакансии', 'новых вакансий')} под твой запрос</b>",
             f"<i>{html.escape(query_title(q))}</i>", ""]
    lines += [vac_line(r) + "\n" for r in rows[:10]]
    if n > 10:
        lines.append(f"<i>…и ещё {n - 10} — все в подборке.</i>")
    return "\n".join(lines)


def ping_inactive(con, uid):
    send(uid, "👋 Ты давно не заглядывал. <b>Рассылка вакансий ещё нужна?</b>\n\n"
              "Если не ответишь за 3 дня — выключу, чтобы не беспокоить.",
         kb([[("✅ Да, оставить", "sb:keep"), ("🔕 Выключить", "sb:off")]]))
    con.execute("UPDATE subs SET ping_at=? WHERE user_id=?", (int(time.time()), uid))
    con.commit()


def subs_tick(con):
    """Раз в цикл: сводки утром и вечером, проверка неактивных."""
    now = msk_now()
    slot = time.strftime("%Y-%m-%d ", now) + str(now.tm_hour)
    if now.tm_hour in DIGEST_HOURS:
        DL.run_slot(con,"vac",slot,"digest_slot","sub_queue","subs",send_digest)
    if now.tm_hour == 20:
        DL.run_slot(con,"exp_summary",slot,"exp_summary_slot","subs","subs",
                    lambda db,uid: MA.experience_summary(sys.modules[__name__],db,uid))
    MA.tick(sys.modules[__name__], con, now.tm_hour)
    if now.tm_hour == 12:
        old = int(time.time()) - INACTIVE_DAYS * 86400
        for r in con.execute("SELECT s.user_id, s.ping_at FROM subs s JOIN users u ON u.id=s.user_id "
                             "WHERE s.active=1 AND u.last_seen<?", (old,)).fetchall():
            if pending_blocked(con,r["user_id"]):
                continue
            if r["ping_at"] is None:
                try:
                    ping_inactive(con, r["user_id"])
                except TgBlocked:
                    set_pending_blocked(con,r["user_id"],True)
            elif r["ping_at"] < time.time() - PING_WAIT_DAYS * 86400:
                con.execute("UPDATE subs SET active=0 WHERE user_id=?", (r["user_id"],))
                con.commit()
                send(r["user_id"], "🔕 Выключил рассылку вакансий. Вернуть — кнопкой «🔔» под подборкой.",
                     kb([[PODBOR_BTN], nav_row()]))


def on_testrass(con, msg):
    """Показать админу все сообщения рассылки так, как их увидит соискатель."""
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    sub = con.execute("SELECT * FROM subs WHERE user_id=? AND active=1", (uid,)).fetchone()
    if not sub:
        send(chat, "Сначала подпишись: /start → «🔎 Подобрать вакансии» → «🔔 Сообщать о новых под запрос».")
        return
    q = json.loads(sub["query"])
    exact, near = PB.match(con, q, days=30)
    rows = [r for r, _ in exact] or [r for r, _ in near]
    if not rows:
        send(chat, "За 30 дней нет вакансий даже похожих на запрос — показать нечего. Поменяй запрос в /podbor.")
        return
    note = "" if exact else " (точных нет — для показа беру похожие)"
    send(chat, f"🧪 <b>Тест рассылки</b>{note}. Ниже 3 сообщения — ровно как их увидит соискатель.")
    send(chat, "<b>1. Новая вакансия</b> — приходит сразу после выхода поста (днём, до 3 в день):")
    send(chat, f"🔔 <b>Новая вакансия под твой запрос</b>\n<i>{html.escape(query_title(q))}</i>\n\n" + vac_line(rows[0]), sub_kb())
    send(chat, "<b>2. Сводка</b> — если вакансий больше 3 в день или они вышли ночью, "
               "приходят одним сообщением в 10:00 и 20:00:")
    send(chat,digest_text(q,rows[:4]),sub_kb())
    send(chat, "<b>3. Проверка активности</b> — если человек месяц не открывал бота:")
    send(chat, "👋 Ты давно не заглядывал. <b>Рассылка вакансий ещё нужна?</b>\n\n"
               "Если не ответишь за 3 дня — выключу, чтобы не беспокоить.",
         kb([[("✅ Да, оставить","sb:keep"),("🔕 Выключить","sb:off")]]))


def _answer(cq_id, text=None):
    try:
        tg("answerCallbackQuery", callback_query_id=cq_id, text=text, show_alert=bool(text))
    except TgError as e:
        log.warning("answerCallbackQuery: %s", e)


def handle(con, upd):
    msg = upd.get("message") or {}
    text = msg.get("text") or ""
    if text.startswith("/max") and MX.admin(sys.modules[__name__],con,msg):
        return
    if text.startswith("/") and text.split(maxsplit=1)[0].split("@")[0].lower()=="/weekly":
        return WK.send_report(sys.modules[__name__],con,msg)
    if text.startswith("/") and text.split(maxsplit=1)[0].split("@")[0].lower()=="/retention":
        return RT.send_report(sys.modules[__name__],con,msg,text)
    if SD.intercept(sys.modules[__name__],con,upd):
        return
    kind = next((k for k in upd if k != "update_id"), "?")
    if kind == "callback_query":
        log.info("update %s callback %s", upd.get("update_id"), upd["callback_query"].get("data"))
    elif kind == "message":
        log.info("update %s message", upd.get("update_id"))
    else:
        log.info("update %s %s", upd.get("update_id"), kind)
    if "channel_post" in upd or "edited_channel_post" in upd:
        post = upd.get("channel_post") or upd.get("edited_channel_post")
        uname = (post.get("chat", {}).get("username") or "").lower()
        if channel_username() and uname == channel_username().lower():
            save_post(con, post)
            if "channel_post" in upd:
                warn_no_text(post)
            try:
                fields = analyze_post(con, post["message_id"], notify=True)
                if fields and "channel_post" in upd and not PO.is_own(con, post["message_id"]):
                    # только новые посты, не правки; опубликованные ботом уже разосланы
                    notify_subscribers(con, post["message_id"])
            except Exception:
                log.exception("analyze_post %s failed", post.get("message_id"))
        return
    if "my_chat_member" in upd:
        change = upd["my_chat_member"]
        chat = change.get("chat", {})
        if chat.get("type") == "private" and get_user(con, chat["id"]):
            state = change.get("new_chat_member", {}).get("status")
            if state == "kicked":
                set_pending_blocked(con, chat["id"], True)
            elif state == "member":
                set_pending_blocked(con, chat["id"], False)
        return
    if "chat_member" in upd:
        IV.on_chat_member(con, upd["chat_member"])
        membership_update(con, upd["chat_member"])
        return
    if "callback_query" in upd:
        cq = upd["callback_query"]
        if (cq.get("message") or {}).get("chat", {}).get("type") == "private":
            if pending_blocked(con, cq["from"]["id"]):
                set_pending_blocked(con, cq["from"]["id"], False)
        on_callback(con, cq)
        return
    msg = upd.get("message")
    if not msg or msg.get("chat", {}).get("type") != "private":
        return
    text = msg.get("text") or ""
    uid = msg["from"]["id"]
    if SC.message(sys.modules[__name__], con, msg):
        return
    if pending_blocked(con, uid):
        set_pending_blocked(con, uid, False)
    if text.startswith("/"):
        RC.clear(uid)
    if text=="/start":
        draft = AN.st_get(con,f"an:{uid}")
        AN.pause_form(con,uid,uid,draft.get("_mid"))
        AN.st_set(con,f"ac:{uid}",None)
    if text == "/menu":
        bottom_menu(con,uid)
    elif text.startswith("/start"):
        on_start(con, msg)
    elif text.split()[:1] == ["/anketa"] and AN.enabled():
        if get_user(con, uid):
            touch_user(con, uid)
            RM.record_flow(con, uid, "other")
        AN.start(con, uid, msg["chat"]["id"])
    elif AN.enabled() and AN.waiting(con, uid) and not text.startswith("/") and after_input(msg, AN.on_message, con, msg):
        if get_user(con, uid):
            touch_user(con, uid)
            RM.record_flow(con, uid, "other")
    elif IV.waiting(con, uid) and not text.startswith("/") and IV.on_message(con, msg):
        pass
    elif after_input(msg, RC.message, sys.modules[__name__], con, uid, text, msg.get("message_id")):
        pass
    elif PO.allowed(uid) and PO.on_message(con, msg):
        pass
    elif text.startswith("/stats"):
        on_stats(con, msg)
    elif msg["from"]["id"] in ADMIN_IDS and text.startswith("/"):
        on_admin(con, msg, text)
    elif podbor_allowed(msg["from"]["id"]) and pb_get(con, msg["from"]["id"]).get("wait") == "city":
        after_input(msg, pb_city_text, con, msg, text)
    else:
        new_user = get_user(con, uid) is None
        touch_user(con, uid)
        if new_user:
            member(con, uid, 0, initial=True)
        RM.record_flow(con, uid, "home")
        send(msg["chat"]["id"], welcome(con, uid), home_kb(con, uid))


def configure_commands(con):
    public=[{"command":"menu","description":"Главное меню"}]
    profile={"command":"anketa","description":"Создать или изменить анкету"}
    if AN.MODE=="on":
        public.append(profile)
    try:
        tg("setMyCommands",commands=public)
    except TgError as exc:
        log.warning("Telegram default commands: %s",exc)

    # Per-chat commands override the default list, so include user actions too.
    common=public.copy()
    if AN.test_mode():
        common.append(profile)
    private=common+[
        {"command":cmd,"description":label} for cmd,label in (
            ("stats","Статистика Telegram"),
            ("maxstats","Статистика MAX"),
            ("retention","Удержание подписчиков"),
            ("ochered","Запланированные публикации"),
            ("post","Подготовить вакансию"),
            ("anketas","Последние анкеты соискателей"),
            ("digest","Предпросмотр дайджеста"),
            ("maxlinks","Ссылки MAX для рекламы и закрепа"),
            ("help","Справка для администратора"),
        )
    ]
    key="tg:command_chats"
    row=con.execute("SELECT value FROM state WHERE key=?",(key,)).fetchone()
    previous=set(json.loads(row[0])) if row else set()
    admins={uid for uid in ADMIN_IDS if uid>0}
    testers={uid for uid in TESTER_IDS if uid>0} if AN.test_mode() else set()
    active=admins|testers
    tracked=previous|active
    for uid in sorted(previous|active):
        scope={"type":"chat","chat_id":uid}
        try:
            if uid in active:
                tg("setMyCommands",scope=scope,commands=private if uid in admins else common)
            else:
                tg("deleteMyCommands",scope=scope)
                tracked.discard(uid)
        except TgError as exc:
            log.warning("Telegram private commands: %s",exc)
    with con:
        con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)",(key,json.dumps(sorted(tracked))))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not TOKEN:
        raise SystemExit("BOT_TOKEN не задан — проверь файл окружения")
    con = db_connect()
    me = tg("getMe")
    global BOT_USERNAME
    BOT_USERNAME = me.get("username") or BOT_USERNAME
    AN.init(sys.modules[__name__])
    DG.init(sys.modules[__name__])
    YM.init(sys.modules[__name__])
    RM.init(sys.modules[__name__])
    ZP.init(sys.modules[__name__])
    PO.init(sys.modules[__name__])
    IV.init(sys.modules[__name__])
    IV.start_immediate(con)
    PB.backfill_locations(con)
    RC.bootstrap(con)
    MX.start(sys.modules[__name__],con)
    configure_commands(con)
    log.info("started as @%s, анкеты: %s, работодатели: %s, дайджест: %s", me.get("username"), AN.MODE or "выкл",
             AN.EMP_MODE or "выкл", DG.MODE)
    row = con.execute("SELECT value FROM state WHERE key='offset'").fetchone()
    offset = int(row["value"]) if row else None
    allowed = ["message", "callback_query", "channel_post", "edited_channel_post", "chat_member", "my_chat_member"]
    while True:
        try:
            RC.expire()
            SD.expire()
            # 25 с: запланированные посты выходят не позже чем через ~25 с после своей минуты
            updates = tg("getUpdates", offset=offset, timeout=25, allowed_updates=allowed)
        except TgError as e:
            log.warning("getUpdates: %s", e)
            time.sleep(5)
            continue
        for upd in updates:
            offset = upd["update_id"] + 1
            try:
                handle(con, upd)
            except Exception:
                log.exception("update %s failed", upd.get("update_id"))
            con.execute("INSERT INTO state(key, value) VALUES('offset', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(offset),))
            con.commit()
        try:
            subs_tick(con)
        except Exception:
            log.exception("subs_tick failed")
        try:
            CA.tick(sys.modules[__name__], con)
        except Exception:
            log.exception("Channel analytics reminder failed")
        try:
            WK.tick(sys.modules[__name__],con)
        except Exception:
            log.exception("weekly tick failed")
        try:
            GR.tick(sys.modules[__name__],con)
        except Exception:
            log.exception("Graduate tick failed")
        try:
            AN.emp_tick(con)
        except Exception:
            log.exception("emp_tick failed")
        try:
            DG.tick(con)
        except Exception:
            log.exception("digest tick failed")
        try:
            YM.tick(con)
        except Exception:
            log.exception("ym tick failed")
        try:
            RM.tick(con)
        except Exception:
            log.exception("remind tick failed")
        try:
            PO.tick(con)
        except Exception:
            log.exception("posting tick failed")
        try:
            IV.tick(con)
        except Exception:
            log.exception("invite tick failed")
        try:
            ZP.export_tick(con)
        except Exception:
            log.exception("zp export failed")
        try:
            ZP.gh_tick(con)
        except Exception:
            log.exception("zp github push failed")
        try:
            membership_tick(con)
        except Exception:
            log.exception("membership tick failed")


if __name__ == "__main__":
    main()
