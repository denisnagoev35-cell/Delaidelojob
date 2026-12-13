"""«🤝 Позови своих» — личные ссылки-приглашения в канал, 50 ₽ за живого вступившего.

Как работает:
- человек получает личную ссылку на канал (createChatInviteLink, имя inv<id>);
- Telegram присылает боту chat_member: кто вступил и по какой ссылке — засчитываем хозяину ссылки;
- через 7 дней проверяем, остался ли вступивший в канале; остался — +50 ₽ к выплате;
- по понедельникам (от 150 ₽) бот спрашивает у человека телефон и банк для СБП и шлёт админу карточку
  с «✅ Выплачено» / «❌ Отклонить»; переводит админ сам, телефон после выплаты стирается;
- анонс кнопки — один раз, днём, тем, кто в канале 3+ дня; «Не интересно» убирает кнопку.

Режим в /etc/ddbot.env: INVITE_MODE=test (по умолчанию) — всё видят только ADMIN_IDS, анонсов нет;
on — для всех; off — выключено. Боту в канале нужно право «Приглашение пользователей».
Команды админа: /priglas, /priglas_anons, /priglas_demo, /priglas_vyplata, /priglas_sbros,
/ref Имя [цена] [потолок], /ref_limit ID N, /ref_list.
"""
import calendar
import html
import logging
import os
import re
import time
import urllib.parse
from datetime import date, datetime

log = logging.getLogger("invite")
MODE = os.environ.get("INVITE_MODE", "test").strip().lower()

PRICE = 50              # ₽ за живого вступившего
CAP = 30                # человек на одну ссылку по умолчанию (30 × 50 = 1 500 ₽)
MONTH_CAP = 200         # засчитанных вступлений на всех за календарный месяц (200 × 50 = 10 000 ₽)
HOLD_DAYS = 7           # через сколько дней проверяем, остался ли
MIN_PAY = 150           # выплата от
PAY_WEEKDAY = 0         # понедельник
ELIGIBLE_DAYS = 3       # кнопка — тем, кто знаком с ботом 3+ дня и сейчас в канале
WINDOW_MSK = (12, 20)   # анонсы и запросы реквизитов — только днём
ANN_PER_TICK = 5        # анонсов за заход (раз в 10 минут → ~30 в час)
EVERY_SEC = 600
DEMO_BASE = -900000     # id «демо-вступивших» для /priglas_demo

SCHEMA = """
CREATE TABLE IF NOT EXISTS inv_links(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, label TEXT,
  link TEXT UNIQUE, name TEXT, price INTEGER, cap INTEGER, created INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS inv_joins(user_id INTEGER PRIMARY KEY, link_id INTEGER, joined_at INTEGER,
  status TEXT, checked_at INTEGER, pay_id INTEGER, has_un INTEGER, demo INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS inv_pay(id INTEGER PRIMARY KEY AUTOINCREMENT, link_id INTEGER, owner INTEGER,
  amount INTEGER, n INTEGER, phone TEXT, bank TEXT, status TEXT, created INTEGER, done_at INTEGER);
CREATE TABLE IF NOT EXISTS inv_ann(user_id INTEGER PRIMARY KEY, status TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS inv_ban(user_id INTEGER PRIMARY KEY, ts INTEGER, pay_id INTEGER, removed INTEGER);
"""
# inv_joins.status: month — набор месяца закрыт (сверх MONTH_CAP); wait — ждёт 7 дней; ok — остался, к выплате; left — вышел; over — сверх потолка;
#   repeat — уже был в канале раньше; self — своя ссылка; rejected — отклонён при выплате
# inv_pay.status: ask — ждём реквизиты; wait — у админа; paid; rejected
# inv_ann.status: old — старый, ждёт анонса (/priglas_starye); sent; more — нажал «Подробнее»; no — «Не интересно»; nm — не был в канале (повтор через 7 дн.)
# inv_ban: забанен админом из карточки выплаты — ссылка отозвана, кнопки нет, из канала удалён

B = None
_con = None
_next = 0
IN_CHANNEL = ("creator", "administrator", "member")


def init(bot_module):
    global B
    B = bot_module


def enabled():
    return MODE in ("on", "test")


def _now():
    return int(time.time())


def _st_get(con, key):
    r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def _st_set(con, key, value):
    if value is None:
        con.execute("DELETE FROM state WHERE key=?", (key,))
    else:
        con.execute("INSERT INTO state(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    con.commit()


CONTACT = "@de1aide1o"     # куда писать по выплатам и потолку


def _rub(n):
    return f"{n:,}".replace(",", " ") + " ₽"


# ---------- лимит на месяц ----------

def month_start(now=None):
    t = time.gmtime((now or _now()) + 3 * 3600)          # МСК
    return calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0)) - 3 * 3600


def month_used(con, now=None):
    return con.execute("SELECT COUNT(*) c FROM inv_joins WHERE demo=0 AND status IN ('wait','ok') AND joined_at>=?",
                       (month_start(now),)).fetchone()["c"]


def month_closed(con, now=None):
    return month_used(con, now) >= MONTH_CAP


CLOSED_TEXT = ("🤝 <b>Позови друзей</b>\n\nНабор на этот месяц закрыт — все места разобрали. "
               "Загляни в начале следующего месяца: ссылка и счётчики сохранятся, а новые вступления снова "
               "начнут засчитываться.")


# ---------- кому видна кнопка ----------

def launch_ts(con):
    """Когда включили INVITE_MODE=on. Кнопка и анонс — только тем, кто пришёл в бота после этого."""
    v = _st_get(con, "iv:launch")
    if v is None:
        v = _now()
        _st_set(con, "iv:launch", v)
    return int(v)


def eligible(con, uid):
    if not con:
        return False
    a = con.execute("SELECT status FROM inv_ann WHERE user_id=?", (uid,)).fetchone()
    if a and a["status"] == "no":
        return False
    if con.execute("SELECT 1 FROM inv_links WHERE owner=? AND active=1", (uid,)).fetchone():
        return True     # ссылка уже есть — кнопку не прячем, даже если вышел (увидит свои цифры)
    u = B.get_user(con, uid)
    if not u or (u["first_seen"] or _now()) > _now() - ELIGIBLE_DAYS * 86400:
        return False
    if (u["first_seen"] or 0) < launch_ts(con) and not old_picked(con, uid):
        return False                       # старые — только выбранные командой /priglas_starye
    return B.member(con, uid)


def old_picked(con, uid):
    return bool(con.execute("SELECT 1 FROM events WHERE user_id=? AND type='invite_old' LIMIT 1", (uid,)).fetchone())


def old_candidates(con):
    """Старые (пришли до запуска), в канале, не отказывались от напоминаний, анонса ещё не было."""
    return con.execute(
        "SELECT u.id FROM users u LEFT JOIN inv_ann a ON a.user_id=u.id LEFT JOIN remind r ON r.user_id=u.id "
        "WHERE u.first_seen<? AND (u.subscribed=1 OR u.member=1) AND a.user_id IS NULL "
        "AND COALESCE(r.status,'') NOT IN ('optout','blocked') "
        "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.user_id=u.id AND e.type='invite_ann') "
        "AND u.id NOT IN (SELECT user_id FROM inv_ban)", (launch_ts(con),)).fetchall()


def banned(con, uid):
    return bool(con and con.execute("SELECT 1 FROM inv_ban WHERE user_id=?", (uid,)).fetchone())


def allowed(uid, con=None):
    if B is None:          # модуль не подключён (тесты отдельных частей бота)
        return False
    if banned(con or _con, uid):
        return False
    if MODE == "test":
        return uid in B.ADMIN_IDS
    if MODE != "on":
        return False
    if uid in B.ADMIN_IDS:
        return True                        # админ видит и проверяет всё сам
    return eligible(con or _con, uid)


def menu_btn():
    return (f"🤝 Позови друзей · до {_rub(PRICE * CAP)}", "iv:open")


# ---------- тексты ----------

def terms_text(price=PRICE, cap=CAP):
    return ("🤝 <b>Позови друзей</b>\n\n"
            "Знаешь, кто ищет работу в ресторане, баре или кофейне? Отправь им свою ссылку на канал.\n\n"
            f"• {price} ₽ за каждого, кто вступит по твоей ссылке и останется в канале через {HOLD_DAYS} дней\n"
            f"• до {cap} человек ({_rub(price * cap)}); если приведёшь больше — напиши {CONTACT}, поднимем лимит\n"
            "• не засчитываются пустые аккаунты, боты, вышедшие и те, кто уже был в канале\n"
            f"• выплата по понедельникам на СБП, от {_rub(MIN_PAY)}\n"
            "• число мест в месяц ограничено — когда наберётся, засчитывать начнём снова с 1-го числа\n"
            "• твою ссылку можно пересылать дальше — все, кто вступит по ней, засчитываются тебе")


SHARE_TEXT = ("Смотри, тут собирают ставки за смену в общепите Москвы и области. "
              "Раз в месяц публикуют индексацию зарплат, а каждую неделю — дайджест вакансий. "
              "Можно сравнить свою ставку с рынком, даже если пока не ищешь работу.")


def post_preview_allowed(uid, chat_id):
    if uid != chat_id or uid not in B.ADMIN_IDS:
        return False
    configured = os.environ.get("INVITE_PILOT_ID", "").strip()
    return configured == str(uid) if configured else len(B.ADMIN_IDS) == 1


def announcement(price=PRICE):
    payout = ("Выплата от трёх засчитанных приглашений." if price * 3 == MIN_PAY
              else f"Выплата от {_rub(MIN_PAY)}.")
    return (f"💸 <b>Зови друзей — получи {price} ₽ за каждого, кто останется в канале</b>\n\n"
            f"Получи {price} ₽ за каждого друга, который вступит по твоей ссылке "
            f"и останется в канале через {HOLD_DAYS} дней.\n{payout}")


def share_url(link, text=SHARE_TEXT):
    q = {"url": link}
    if text:
        q["text"] = text
    return "https://t.me/share/url?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


# ---------- ссылки ----------

def get_link(con, owner):
    return con.execute("SELECT * FROM inv_links WHERE owner=? AND active=1 ORDER BY id LIMIT 1",
                       (owner,)).fetchone()


def create_link(con, owner, label, price=PRICE, cap=CAP):
    """Новая ссылка-приглашение. owner=None — ручная ссылка админа (мастера «Кости»)."""
    name = (f"inv{owner}" if owner else f"ref {label}")[:32]
    res = B.tg("createChatInviteLink", chat_id=B.CHANNEL, name=name)
    link = res["invite_link"]
    con.execute("INSERT INTO inv_links(owner, label, link, name, price, cap, created) VALUES(?,?,?,?,?,?,?)",
                (owner, label, link, name, price, cap, _now()))
    con.commit()
    return con.execute("SELECT * FROM inv_links WHERE link=?", (link,)).fetchone()


def counts(con, link_id):
    r = {row["status"]: row["c"] for row in con.execute(
        "SELECT status, COUNT(*) c FROM inv_joins WHERE link_id=? GROUP BY status", (link_id,))}
    paid = con.execute("SELECT COALESCE(SUM(amount),0) s FROM inv_pay WHERE link_id=? AND status='paid'",
                       (link_id,)).fetchone()["s"]
    to_pay = con.execute("SELECT COUNT(*) c FROM inv_joins j WHERE link_id=? AND status='ok' AND "
                         "(pay_id IS NULL OR pay_id IN (SELECT id FROM inv_pay WHERE status IN ('ask','wait')))",
                         (link_id,)).fetchone()["c"]
    return {"joined": sum(r.values()) - r.get("self", 0) - r.get("repeat", 0), "repeat": r.get("repeat", 0), "wait": r.get("wait", 0), "ok": r.get("ok", 0),
            "left": r.get("left", 0), "over": r.get("over", 0), "to_pay": to_pay, "paid": paid,
            "counted": r.get("wait", 0) + r.get("ok", 0)}


def screen(con, ln):
    c = counts(con, ln["id"])
    lines = ["🤝 <b>Позови друзей</b>", "", f"Твоя ссылка (нажми, чтобы скопировать):\n<code>{html.escape(ln['link'])}</code>", "",
             f"👥 Вступили: {c['joined']}",
             f"⏳ На проверке: {c['wait']}",
             f"✅ К выплате: {_rub(c['to_pay'] * ln['price'])} · выплачено: {_rub(c['paid'])}"]
    if c["left"]:
        lines.append(f"🚪 Вышли до проверки: {c['left']}")
    if c["repeat"]:
        lines.append(f"↩️ Уже были в канале (не засчитаны): {c['repeat']}")
    if c["counted"] >= ln["cap"]:
        lines += ["", f"🔥 Ты дошёл до лимита {ln['cap']} человек! Напиши {CONTACT} — поднимем, если можешь привести ещё."]
    else:
        lines += ["", f"Засчитано {c['counted']} из {ln['cap']}. Деньги — через {HOLD_DAYS} дней после вступления, "
                      "если человек остался в канале."]
    lines += ["", "📤 <b>С готовым текстом</b> — Telegram предложит выбрать чат, текст про канал уже будет вставлен, "
                  "его можно поправить перед отправкой.",
              "✍️ <b>Только ссылка</b> — отправишь ссылку и напишешь своими словами. "
              "Или просто скопируй ссылку выше и вставь куда угодно."]
    return "\n".join(lines)


def screen_kb(ln, post_id=None):
    rows = [[("📤 С готовым текстом", share_url(ln["link"]))],
            [("✍️ Только ссылка", share_url(ln["link"], None))],
            [("ℹ️ Условия", f"iv:preview:terms:{post_id}" if post_id else "iv:terms")]]
    if post_id:
        rows.append([("← Назад", f"iv:preview:anons:{post_id}")])
    return B.kb(rows)


def post_announcement_kb(post_id):
    channel_id = str(B.CHANNEL)
    post_url = (f"https://t.me/c/{channel_id[4:]}/{post_id}"
                if re.fullmatch(r"-100[0-9]+", channel_id) else B.post_link(post_id))
    return B.kb([[("🤝 Подробнее", f"iv:preview:back:{post_id}")],
                 [("Просто поделиться", share_url(post_url, None))]])


def attach_post_button(con, post_id, label):
    if MODE != "on":
        return
    _st_set(con, f"iv:post:{post_id}", 1)
    url = f"https://t.me/{B.BOT_USERNAME}?start=ivpost_{post_id}"
    try:
        B.tg("editMessageReplyMarkup", chat_id=B.CHANNEL, message_id=post_id,
             reply_markup=B.kb([[(label, url)]]))
    except B.TgError as exc:
        log.warning("invite button for published post %s: %s", post_id, exc)


def published_post(con, post_id):
    return MODE == "on" and bool(_st_get(con, f"iv:post:{post_id}"))


def start_from_post(con, uid, chat_id, payload):
    match = re.fullmatch(r"ivpost_([1-9][0-9]{0,9})", payload)
    if not match or uid != chat_id or not published_post(con, int(match[1])):
        return False
    if banned(con, uid):
        B.send(chat_id, "Программа приглашений сейчас недоступна для твоего аккаунта.")
    else:
        B.send(chat_id, announcement(), post_announcement_kb(int(match[1])))
    return True


# ---------- экраны для человека ----------

def open_screen(con, uid, chat_id, mid=None, post_id=None):
    ln = get_link(con, uid)
    back = [[("← Назад", f"iv:preview:anons:{post_id}")]] if post_id else []
    if month_closed(con):
        t = CLOSED_TEXT
        if ln:
            t = screen(con, ln) + "\n\n⏸ " + CLOSED_TEXT.split("\n\n", 1)[1]
        markup = B.kb(back) if back else None
        B.edit(chat_id, mid, t, markup) if mid else B.send(chat_id, t, markup)
        return
    if ln:
        B.edit(chat_id, mid, screen(con, ln), screen_kb(ln, post_id)) if mid else B.send(chat_id, screen(con, ln), screen_kb(ln, post_id))
        return
    get_action = f"iv:preview:get:{post_id}" if post_id else "iv:get"
    t, m = terms_text(), B.kb([[("Получить ссылку", get_action)]] + back)
    B.edit(chat_id, mid, t, m) if mid else B.send(chat_id, t, m)


def callback(con, uid, chat_id, mid, data):
    post_id = None
    if data.startswith("iv:index:"):
        source = data.removeprefix("iv:index:")
        if post_preview_allowed(uid, chat_id) and re.fullmatch(r"[1-9][0-9]{0,9}", source):
            B.send(chat_id, announcement(), post_announcement_kb(int(source)))
        return
    if data == "iv:index_more":
        if post_preview_allowed(uid, chat_id):
            open_screen(con, uid, chat_id, mid)
        return
    if data.startswith("iv:preview:"):
        action = re.fullmatch(r"iv:preview:(anons|back|terms|get):([1-9][0-9]{0,9})", data)
        if not action or uid != chat_id or banned(con, uid):
            return
        post_id = int(action[2])
        if not published_post(con, post_id) and not post_preview_allowed(uid, chat_id):
            return
        if action[1] == "anons":
            B.edit(chat_id, mid, announcement(), post_announcement_kb(post_id))
            return
        data = "iv:" + action[1]
    if data in ("iv:reset", "iv:reset_no"):
        if uid in B.ADMIN_IDS:
            if data == "iv:reset_no":
                B.edit(chat_id, mid, "Отменено, ничего не трогал.")
            else:
                B.edit(chat_id, mid, reset_all(con))
        return
    if data.split(":")[1] in ("paid", "rej", "ban", "banok", "cback"):
        if uid in B.ADMIN_IDS:
            admin_pay_cb(con, chat_id, mid, data)
        return
    if data == "iv:no":
        _ann_mark(con, uid, "no")
        B.event(con, uid, "invite_ann_no")
        B.edit(chat_id, mid, "Понял, больше не напомню 👍")
        return
    if post_id is None and not allowed(uid, con) and data in ("iv:more", "iv:open", "iv:get", "iv:terms"):
        B.member(con, uid, 0)                    # мог только что подписаться — проверяем без кеша
    if post_id is None and not allowed(uid, con):
        if data in ("iv:more", "iv:open", "iv:get", "iv:terms"):     # не молчим: обычно человек вышел из канала
            B.send(chat_id, "🤝 Позвать друзей могут подписчики канала. Подпишись и нажми ещё раз 👇",
                   B.kb([[("📢 Подписаться на канал", B.CHANNEL_INVITE)], [("🤝 Подробнее", "iv:more")]]))
        return
    if data == "iv:more":
        _ann_mark(con, uid, "more")
        B.event(con, uid, "invite_ann_more")
        open_screen(con, uid, chat_id, mid)
    elif data == "iv:open":
        B.event(con, uid, "invite_open")
        open_screen(con, uid, chat_id)
    elif data == "iv:get":
        ln = get_link(con, uid)
        if not ln and month_closed(con):
            open_screen(con, uid, chat_id, mid, post_id)
            return
        if not ln and post_id and uid not in B.ADMIN_IDS:
            member = B.member(con, uid, 0)
            if member is not True:
                message = ("Не удалось проверить подписку. Попробуй ещё раз." if member is None
                           else "Подпишись на канал и нажми «Проверить подписку».")
                B.edit(chat_id, mid, message, B.kb([
                    [("Подписаться на канал", B.CHANNEL_INVITE)],
                    [("Проверить подписку", f"iv:preview:get:{post_id}")],
                    [("← Назад", f"iv:preview:back:{post_id}")],
                ]))
                return
        if not ln:
            try:
                ln = create_link(con, uid, str(uid))
            except B.TgError as e:
                log.warning("createChatInviteLink %s: %s", uid, e)
                msg = "Не получилось создать ссылку, попробуй чуть позже."
                if uid in B.ADMIN_IDS:
                    msg += (f"\n\n<i>Для админа: {html.escape(str(e))}\nПроверь, что у бота в канале есть право "
                            "«Приглашение пользователей».</i>")
                B.send(chat_id, msg)
                return
            B.event(con, uid, "invite_link")
        B.edit(chat_id, mid, screen(con, ln), screen_kb(ln, post_id))
    elif data == "iv:terms":
        ln = get_link(con, uid)
        if post_id:
            buttons = [[("← Назад", f"iv:preview:back:{post_id}")]]
        else:
            buttons = [[("← Назад", "iv:back")]] if ln else [[("Получить ссылку", "iv:get")]]
        B.edit(chat_id, mid, terms_text(ln["price"], ln["cap"]) if ln else terms_text(), B.kb(buttons))
    elif data == "iv:back":
        open_screen(con, uid, chat_id, mid, post_id)


# ---------- вступления (chat_member) ----------

def _notify(uid, text):
    if not uid or uid < 0:
        return
    try:
        B.send(uid, text)
    except B.TgError as e:
        log.warning("invite notify %s: %s", uid, e)


def on_chat_member(con, cm):
    if not enabled():
        return
    uname = (cm.get("chat", {}).get("username") or "").lower()
    if not B.channel_username() or uname != B.channel_username().lower():
        return
    old, new = cm.get("old_chat_member", {}), cm.get("new_chat_member", {})
    user = new.get("user") or {}
    uid = user.get("id")
    if not uid or user.get("is_bot"):
        return
    was_in = old.get("status") in IN_CHANNEL or (old.get("status") == "restricted" and old.get("is_member"))
    is_in = new.get("status") in IN_CHANNEL or (new.get("status") == "restricted" and new.get("is_member"))
    if was_in and not is_in:
        if con.execute("UPDATE inv_joins SET status='left', checked_at=? WHERE user_id=? AND status='wait'",
                       (_now(), uid)).rowcount:
            con.commit()
        return
    if was_in or not is_in:
        return
    il = cm.get("invite_link") or {}
    ln = None
    if il.get("invite_link"):
        ln = con.execute("SELECT * FROM inv_links WHERE link=? AND active=1", (il["invite_link"],)).fetchone()
    if not ln and il.get("name"):
        ln = con.execute("SELECT * FROM inv_links WHERE name=? AND active=1 ORDER BY id DESC LIMIT 1",
                         (il["name"],)).fetchone()
    if not ln:
        return
    register_join(con, ln, uid, bool(user.get("username")), ts=cm.get("date"))


def register_join(con, ln, uid, has_un, demo=0, ts=None):
    if con.execute("SELECT 1 FROM inv_joins WHERE user_id=?", (uid,)).fetchone():
        return "dup"                      # засчитываем только первое вступление по любой ссылке
    u = B.get_user(con, uid) if uid > 0 else None
    if ln["owner"] == uid:
        status = "self"
    elif u and (u["sub_at"] or con.execute("SELECT 1 FROM membership WHERE user_id=? AND (baseline=1 OR joined_at IS NOT NULL OR EXISTS(SELECT 1 FROM membership_events me WHERE me.user_id=membership.user_id AND me.member=0))", (uid,)).fetchone()):
        status = "repeat"                 # уже подписывался раньше через бота
    elif counts(con, ln["id"])["counted"] >= ln["cap"]:
        status = "over"
    elif not demo and month_used(con, ts) >= MONTH_CAP:
        status = "month"
    else:
        status = "wait"
    con.execute("INSERT INTO inv_joins(user_id, link_id, joined_at, status, has_un, demo) VALUES(?,?,?,?,?,?)",
                (uid, ln["id"], ts or _now(), status, int(has_un), demo))
    con.commit()
    if status == "wait" and not demo and month_used(con) == MONTH_CAP:
        for a in B.ADMIN_IDS:
            _notify(a, f"🤝 Набран лимит месяца: {MONTH_CAP} засчитанных вступлений ({_rub(MONTH_CAP * PRICE)}). "
                       "Кнопка пишет «набор закрыт» до 1-го числа, новые вступления не засчитываются.")
    if status == "month":
        key = f"iv:month_note:{ln['owner']}:{time.strftime('%Y-%m', time.gmtime(_now() + 3 * 3600))}"
        if ln["owner"] and not _st_get(con, key):
            _st_set(con, key, 1)
            _notify(ln["owner"], "По твоей ссылке вступил человек, но набор на этот месяц уже закрыт — "
                                 "его не засчитали. С 1-го числа новые вступления снова считаются.")
    if status == "wait":
        c = counts(con, ln["id"])
        _notify(ln["owner"], f"🎉 По твоей ссылке вступил новый человек. +{ln['price']} ₽ через {HOLD_DAYS} дней, "
                             f"если он останется в канале.\nЗасчитано {c['counted']} из {ln['cap']}.")
        if c["counted"] == ln["cap"]:
            _notify(ln["owner"], f"🔥 Ты дошёл до лимита {ln['cap']} человек! Напиши {CONTACT} — поднимем, если можешь привести ещё.")
    return status


def _in_channel(uid):
    try:
        m = B.tg("getChatMember", chat_id=B.CHANNEL, user_id=uid)
    except B.TgError as e:
        if any(w in str(e).lower() for w in ("not found", "participant_id_invalid", "user_id_invalid")):
            return False                   # аккаунт удалён — считаем вышедшим, иначе застрянет в очереди
        log.warning("invite getChatMember %s: %s", uid, e)
        return None
    st = m.get("status")
    return st in IN_CHANNEL or (st == "restricted" and bool(m.get("is_member")))


def check_due(con, now=None, limit=50):
    """Прошло 7 дней — остался ли в канале. Демо-вступившие считаются оставшимися."""
    now = now or _now()
    rows = con.execute("SELECT j.*, l.owner, l.price FROM inv_joins j JOIN inv_links l ON l.id=j.link_id "
                       "WHERE j.status='wait' AND j.joined_at<=? LIMIT ?", (now - HOLD_DAYS * 86400, limit)).fetchall()
    for r in rows:
        stay = True if r["demo"] else _in_channel(r["user_id"])
        if stay is None:
            continue
        con.execute("UPDATE inv_joins SET status=?, checked_at=? WHERE user_id=?",
                    ("ok" if stay else "left", now, r["user_id"]))
        con.commit()
        if stay and not r["demo"]:
            _notify(r["owner"], f"✅ Проверка прошла: +{r['price']} ₽ к выплате.")


# ---------- выплаты ----------

def flags(con, pay_id):
    js = con.execute("SELECT joined_at, has_un FROM inv_joins WHERE pay_id=? ORDER BY joined_at", (pay_id,)).fetchall()
    out = []
    ts = [j["joined_at"] for j in js]
    burst = max((sum(1 for t in ts if s <= t < s + 3600) for s in ts), default=0)
    if burst > 10:
        out.append(f"{burst} вступлений за час")
    no_un = sum(1 for j in js if not j["has_un"])
    if len(js) >= 4 and no_un * 2 > len(js):
        out.append(f"без юзернейма {no_un} из {len(js)}")
    return out


def start_payouts(con, force_owner=None):
    """Собрать выплаты: ок-вступившие без выплаты. force_owner — тест: только ему и без минимума."""
    q = ("SELECT l.id, l.owner, l.label, l.price, COUNT(*) n FROM inv_joins j JOIN inv_links l ON l.id=j.link_id "
         "WHERE j.status='ok' AND j.pay_id IS NULL GROUP BY l.id")
    made = 0
    for r in con.execute(q).fetchall():
        if force_owner is not None and r["owner"] != force_owner:
            continue
        amount = r["n"] * r["price"]
        if force_owner is None and amount < MIN_PAY:
            continue
        open_ = con.execute("SELECT * FROM inv_pay WHERE link_id=? AND status IN ('ask','wait')", (r["id"],)).fetchone()
        if open_:
            if open_["status"] == "ask" and force_owner is None:     # не прислал реквизиты — раз в неделю напомним
                _st_set(con, f"iv:wait:{r['owner']}", open_["id"])
                _notify(r["owner"], f"💸 Напоминаю: к выплате {_rub(open_['amount'])}. Напиши номер телефона и банк "
                                    "одним сообщением, например:\n<code>+7 900 123-45-67 Т-Банк</code>")
            continue
        status = "ask" if r["owner"] else "wait"     # у ручных ссылок («Кость») реквизиты у админа
        cur = con.execute("INSERT INTO inv_pay(link_id, owner, amount, n, status, created) VALUES(?,?,?,?,?,?)",
                          (r["id"], r["owner"], amount, r["n"], status, _now()))
        pid = cur.lastrowid
        con.execute("UPDATE inv_joins SET pay_id=? WHERE link_id=? AND status='ok' AND pay_id IS NULL", (pid, r["id"]))
        con.commit()
        made += 1
        if status == "ask":
            _st_set(con, f"iv:wait:{r['owner']}", pid)
            _notify(r["owner"], f"💸 <b>К выплате {_rub(amount)}</b> ({r['n']} чел.)\n\n"
                                "Напиши одним сообщением номер телефона и банк для перевода по СБП, например:\n"
                                "<code>+7 900 123-45-67 Т-Банк</code>\n\n"
                                "Номер нужен только для перевода и удаляется сразу после выплаты.\n\n"
                                f"<i>Отправляя номер, ты соглашаешься с <a href=\"{B.T.PRIVACY_URL}\">политикой "
                                "конфиденциальности</a>.</i>")
        else:
            admin_card(con, pid)
    return made


def waiting(con, uid):
    return _st_get(con, f"iv:wait:{uid}") is not None


PHONE_RE = re.compile(r"(\+?[78][\s\-()]*\d(?:[\s\-()]*\d){9})")


def on_message(con, msg):
    uid = msg["from"]["id"]
    pid = _st_get(con, f"iv:wait:{uid}")
    if pid is None:
        return False
    text = (msg.get("text") or "").strip()
    if msg.get("forward_origin") or msg.get("forward_date") or len(text) > 80:
        return False                       # пересланная/длинная — это не реквизиты (напр. вакансия админа)
    m = PHONE_RE.search(text)
    if not m:
        return False                       # без номера — пусть обработает остальной бот
    bank = (text[:m.start()] + " " + text[m.end():]).strip(" ,.;—-")
    if len(bank) < 2:
        B.send(msg["chat"]["id"], "Не разобрал. Напиши номер и банк одним сообщением, например:\n"
                                  "<code>+7 900 123-45-67 Т-Банк</code>")
        return True
    digits = re.sub(r"\D", "", m.group(1))
    phone = "+7" + digits[1:] if len(digits) == 11 else digits
    con.execute("UPDATE inv_pay SET phone=?, bank=?, status='wait' WHERE id=? AND status='ask'", (phone, bank[:40], int(pid)))
    con.commit()
    _st_set(con, f"iv:wait:{uid}", None)
    B.send(msg["chat"]["id"], "Спасибо! Переведём в ближайшее время — пришлю сообщение, когда деньги уйдут.")
    admin_card(con, int(pid))
    return True


def admin_card(con, pid):
    p = con.execute("SELECT p.*, l.label FROM inv_pay p JOIN inv_links l ON l.id=p.link_id WHERE p.id=?", (pid,)).fetchone()
    if not p:
        return
    who = f"ID {p['owner']}" if p["owner"] else f"ручная ссылка «{html.escape(p['label'] or '')}»"
    if p["owner"]:
        u = None
        try:
            u = B.tg("getChat", chat_id=p["owner"])
        except B.TgError:
            pass
        if u:
            nm = html.escape(" ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or "—")
            who = f"{nm} (@{html.escape(u['username'])})" if u.get("username") else f"{nm} · ID {p['owner']}"
    fl = flags(con, pid)
    req = f"СБП: {html.escape(p['phone'])} · {html.escape(p['bank'] or '')}" if p["phone"] else "реквизиты — у тебя"
    t = (f"💸 <b>Выплата №{pid}</b>: {who}\n{p['n']} чел. · <b>{_rub(p['amount'])}</b>\n{req}\n"
         f"⚠️ флажки: {', '.join(fl) if fl else 'нет'}")
    for a in B.ADMIN_IDS:
        try:
            B.send(a, t, card_kb(pid))
        except B.TgError as e:
            log.warning("invite admin card %s: %s", a, e)


def card_kb(pid):
    return B.kb([[("✅ Выплачено", f"iv:paid:{pid}"), ("❌ Отклонить", f"iv:rej:{pid}")],
                 [("🚫 Спамер: бан и удалить из канала", f"iv:ban:{pid}")]])


def ban_targets(con, p):
    """Кого удалим: всех приведённых по этой ссылке, кто ещё может быть в канале (кроме «уже были»), и хозяина."""
    js = [r["user_id"] for r in con.execute(
        "SELECT user_id FROM inv_joins WHERE link_id=? AND status IN ('wait','ok','over','rejected') AND demo=0",
        (p["link_id"],))]
    owner = p["owner"] if p["owner"] and p["owner"] not in B.ADMIN_IDS else None
    return js, owner


def do_ban(con, p):
    ln = con.execute("SELECT * FROM inv_links WHERE id=?", (p["link_id"],)).fetchone()
    try:
        B.tg("revokeChatInviteLink", chat_id=B.CHANNEL, invite_link=ln["link"])
    except B.TgError as e:
        log.warning("revoke %s: %s", ln["link"], e)
    con.execute("UPDATE inv_links SET active=0 WHERE id=?", (ln["id"],))
    js, owner = ban_targets(con, p)
    ok, errs = 0, set()
    for uid in js + ([owner] if owner else []):
        try:
            B.tg("banChatMember", chat_id=B.CHANNEL, user_id=uid)
            ok += 1
        except B.TgError as e:
            errs.add(str(e)[:120])
    con.execute("UPDATE inv_joins SET status='banned' WHERE link_id=? AND status IN ('wait','ok','over','rejected')",
                (ln["id"],))
    con.execute("UPDATE inv_pay SET status='rejected', done_at=?, phone=NULL, bank=NULL WHERE link_id=? "
                "AND status IN ('ask','wait')", (_now(), ln["id"]))
    if p["owner"] and p["owner"] not in B.ADMIN_IDS:
        con.execute("INSERT OR REPLACE INTO inv_ban(user_id, ts, pay_id, removed) VALUES(?,?,?,?)",
                    (p["owner"], _now(), p["id"], ok))
        _st_set(con, f"iv:wait:{p['owner']}", None)
    con.commit()
    return ok, len(js) + (1 if owner else 0), errs


def admin_pay_cb(con, chat_id, mid, data):
    _, act, pid = data.split(":")
    pid = int(pid)
    p = con.execute("SELECT * FROM inv_pay WHERE id=?", (pid,)).fetchone()
    if act == "cback" and p:
        B.edit(chat_id, mid, f"💸 Выплата №{pid} · {p['n']} чел. · {_rub(p['amount'])} — выбери действие.", card_kb(pid))
        return
    if act == "ban" and p:
        js, owner = ban_targets(con, p)
        who = "и самого человека, " if owner else ""
        B.edit(chat_id, mid, f"🚫 <b>Бан по выплате №{pid}</b>\n\nУдалю из канала {len(js)} приведённых {who}"
                             "отзову ссылку, выплату отклоню, кнопку «Позови друзей» человеку закрою.\n"
                             "Вернуть удалённых можно только вручную. Точно?",
               B.kb([[("🚫 Да, забанить", f"iv:banok:{pid}"), ("← Назад", f"iv:cback:{pid}")]]))
        return
    if act == "banok" and p:
        if p["status"] == "paid":
            B.edit(chat_id, mid, f"Выплата №{pid} уже отмечена как выплаченная — бан не делаю.")
            return
        if not con.execute("SELECT active FROM inv_links WHERE id=?", (p["link_id"],)).fetchone()["active"]:
            B.edit(chat_id, mid, f"По выплате №{pid} бан уже сделан.")
            return
        ok, total, errs = do_ban(con, p)
        t = f"🚫 Выплата №{pid}: забанено. Удалено из канала {ok} из {total}, ссылка отозвана."
        if errs:
            t += ("\n⚠️ Не удалось: " + html.escape("; ".join(sorted(errs))) +
                  "\nПроверь у бота в канале право удалять подписчиков.")
        B.edit(chat_id, mid, t)
        return
    if not p or p["status"] in ("paid", "rejected"):
        B.edit(chat_id, mid, f"Выплата №{pid} уже закрыта.")
        return
    if act == "paid":
        con.execute("UPDATE inv_pay SET status='paid', done_at=?, phone=NULL, bank=NULL WHERE id=?", (_now(), pid))
        con.commit()
        _notify(p["owner"], f"💸 Выплата {_rub(p['amount'])} отправлена. Спасибо, что зовёшь своих!")
        B.edit(chat_id, mid, f"✅ Выплата №{pid} · {_rub(p['amount'])} — отмечена, номер удалён.")
    else:
        con.execute("UPDATE inv_pay SET status='rejected', done_at=?, phone=NULL, bank=NULL WHERE id=?", (_now(), pid))
        con.execute("UPDATE inv_joins SET status='rejected' WHERE pay_id=?", (pid,))
        con.commit()
        if p["owner"]:
            _st_set(con, f"iv:wait:{p['owner']}", None)
        _notify(p["owner"], "Выплату не подтвердили: вступившие по ссылке не прошли проверку. "
                            f"Если это ошибка — напиши {CONTACT}.")
        B.edit(chat_id, mid, f"❌ Выплата №{pid} отклонена, человеку сообщили.")


def reset_all(con):
    """Обнуление статистики приглашений (кроме момента запуска iv:launch)."""
    n = 0
    for ln in con.execute("SELECT link FROM inv_links WHERE active=1").fetchall():
        try:
            B.tg("revokeChatInviteLink", chat_id=B.CHANNEL, invite_link=ln["link"])
            n += 1
        except B.TgError as e:
            log.warning("revoke %s: %s", ln["link"], e)
    for t in ("inv_links", "inv_joins", "inv_pay", "inv_ann", "inv_ban"):
        con.execute(f"DELETE FROM {t}")
    con.execute("DELETE FROM events WHERE type LIKE 'invite_%'")
    con.execute("DELETE FROM state WHERE key LIKE 'iv:%' AND key!='iv:launch'")
    con.commit()
    return f"🧹 Статистика приглашений обнулена, отозвано ссылок: {n}. Момент запуска сохранён."


# ---------- анонс ----------

def _ann_mark(con, uid, status):
    con.execute("INSERT INTO inv_ann(user_id, status, ts) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET status=excluded.status, ts=excluded.ts", (uid, status, _now()))
    con.commit()


def ann_kb():
    return B.kb([[("🤝 Подробнее", "iv:more"), ("Не интересно", "iv:no")]])


def send_ann(con, uid):
    B.send(uid, announcement(), ann_kb())
    _ann_mark(con, uid, "sent")
    B.event(con, uid, "invite_ann")


def ann_due(con, now=None):
    """Кому пора анонс: знает бота 3+ дня, подписан, не отказывался от напоминаний, сегодня ему не писали."""
    now = now or _now()
    day0 = now - (now + 3 * 3600) % 86400            # полночь МСК
    old_enabled = os.environ.get("INVITE_OLD_ANNOUNCEMENTS") == "on"
    launch = launch_ts(con)
    msk = time.gmtime(now + 3 * 3600)
    scheduled_old = (WINDOW_MSK[0] <= msk.tm_hour < WINDOW_MSK[1]
                     and _st_get(con, "iv:old_day") == time.strftime("%Y-%m-%d", msk))
    return con.execute(
        "SELECT u.id, u.first_seen < ? AS old_user "
        "FROM users u LEFT JOIN inv_ann a ON a.user_id=u.id LEFT JOIN remind r ON r.user_id=u.id "
        "WHERE ((? AND a.status='old' AND NOT EXISTS (SELECT 1 FROM events e WHERE e.user_id=u.id AND e.type='invite_ann')) "
        "OR (? AND a.user_id IS NULL AND u.first_seen<? AND (u.subscribed=1 OR u.member=1) "
        "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.user_id=u.id AND e.type='invite_ann')) "
        "OR ((a.user_id IS NULL OR (a.status='nm' AND a.ts<=?)) AND (u.subscribed=1 OR u.member=1) "
        "AND u.first_seen<=? AND u.first_seen>=?)) "
        "AND COALESCE(r.status,'') NOT IN ('optout','blocked') "
        "AND u.id NOT IN (SELECT user_id FROM events WHERE ts>=? AND type IN ('remind','invite_ann')) "
        "ORDER BY u.first_seen LIMIT ?", (launch, old_enabled or scheduled_old, scheduled_old, launch,
                                           now - 7 * 86400, now - ELIGIBLE_DAYS * 86400, launch, day0,
                                           ANN_PER_TICK * 3)).fetchall()


def ann_tick(con):
    if MODE != "on" or month_closed(con):
        return
    h = B.msk_now().tm_hour
    if not (WINDOW_MSK[0] <= h < WINDOW_MSK[1]):
        return
    sent = 0
    for r in ann_due(con):
        if sent >= ANN_PER_TICK:
            break
        uid = r["id"]
        if banned(con, uid):
            _ann_mark(con, uid, "ban")
            continue
        state = B.member(con, uid, 0) if r["old_user"] else B.member(con, uid)
        if state is None:
            continue
        if state is False:
            _ann_mark(con, uid, "nm")      # не в канале — попробуем через неделю
            continue
        if con.execute("SELECT 1 FROM sub_queue WHERE user_id=?", (uid,)).fetchone():
            continue                              # ждёт сводку вакансий — не перебиваем
        try:
            send_ann(con, uid)
            if r["old_user"] and not old_picked(con, uid):
                B.event(con, uid, "invite_old")
            sent += 1
        except B.TgError as e:
            e = str(e)
            _ann_mark(con, uid, "blocked" if any(w in e for w in ("blocked", "deactivated", "chat not found")) else "error")


def tick(con):
    global _next, _con
    _con = con
    if MODE == "on":
        launch_ts(con)                     # запоминаем момент включения при первом заходе
    if not enabled() or time.time() < _next:
        return
    _next = time.time() + EVERY_SEC
    check_due(con)
    now = B.msk_now()
    if MODE == "on" and now.tm_wday == PAY_WEEKDAY and now.tm_hour >= WINDOW_MSK[0]:
        week = time.strftime("%Y-%W", now)
        if _st_get(con, "iv:paid_week") != week:
            start_payouts(con)
            _st_set(con, "iv:paid_week", week)
    ann_tick(con)


# ---------- админ ----------

ADMIN_HELP = ("🤝 <b>Позови друзей</b> (режим: {mode})\n"
              "/priglas_index ID — прислать себе индексацию с кнопкой «Поделиться с коллегой»\n"
              "/priglas_digest ID — прислать себе дайджест с кнопкой «Показать другу»\n"
              "/priglas — экран человека: условия, ссылка, счётчики\n"
              "/priglas_anons — прислать себе анонс кнопки\n"
              "/priglas_starye [N] — анонс N случайным старым подписчикам (без числа — сколько их)\n"
              "/priglas_rassylka ГГГГ-ММ-ДД — запланировать анонс давним подписчикам с 12:00 МСК\n"
              "/priglas_demo — добавить себе 4 проверенных и 1 свежего «демо-вступившего»\n"
              "/priglas_vyplata — запустить выплату сейчас (себе, без понедельника и минимума)\n"
              "/priglas_sbros — убрать демо-данные\n"
              "/priglas_obnulit — обнулить всю статистику приглашений (ссылки, вступления, выплаты, анонсы)\n"
              "/priglas_zanovo — удалить свою ссылку и начать как новый человек (анонс → условия → ссылка)\n"
              "/ref Имя [цена] [потолок] — ручная ссылка, напр. мастеру «Кости»: <code>/ref Сергей 50 60</code>\n"
              "/ref_limit ID N — поднять потолок человеку\n"
              "/ref_list — все ссылки с цифрами\n\n"
              "В карточке выплаты: ✅ выплачено · ❌ отклонить · 🚫 спамер — отозвать ссылку, удалить из канала "
              "приведённых и самого человека, закрыть ему кнопку. Воронка — в /stats.")

CMDS = ("/priglas_obnulit", "/priglas_zanovo", "/priglas", "/priglas_index", "/priglas_digest", "/priglas_anons", "/priglas_starye", "/priglas_rassylka", "/priglas_demo", "/priglas_vyplata", "/priglas_sbros",
        "/ref", "/ref_limit", "/ref_list", "/priglas_help")


def on_admin(con, chat, uid, cmd, args):
    if cmd == "/priglas_help":
        B.send(chat, ADMIN_HELP.format(mode=MODE))
    elif cmd in ("/priglas_index", "/priglas_digest"):
        if not post_preview_allowed(uid, chat):
            return
        if len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,9}", args[0]):
            B.send(chat, f"Укажи номер поста из ссылки. Например: {cmd} 123")
            return
        post_id = int(args[0])
        label = "Показать другу" if cmd == "/priglas_digest" else "Поделиться с коллегой"
        try:
            B.tg("copyMessage", chat_id=uid, from_chat_id=B.CHANNEL, message_id=post_id,
                 reply_markup=B.kb([[(label, f"iv:index:{post_id}")]]))
        except B.TgError as exc:
            log.warning("invite preview for post %s: %s", post_id, exc)
            B.send(chat, "Не удалось скопировать пост. Проверь номер сообщения в канале.")
    elif cmd == "/priglas":
        open_screen(con, uid, chat)
    elif cmd == "/priglas_obnulit":
        c = {t: con.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
             for t in ("inv_links", "inv_joins", "inv_pay", "inv_ann", "inv_ban")}
        B.send(chat, f"🧹 <b>Обнулить статистику приглашений?</b>\n\nСсылок {c['inv_links']} (все будут отозваны), "
                     f"вступлений {c['inv_joins']}, выплат {c['inv_pay']}, анонсов {c['inv_ann']}, банов {c['inv_ban']}, "
                     "плюс воронка в /stats. Лимит месяца начнётся с нуля. Момент запуска сохранится — "
                     "кнопку по-прежнему увидят только новые. Вернуть нельзя.",
               B.kb([[("🧹 Да, обнулить", "iv:reset"), ("Отмена", "iv:reset_no")]]))
    elif cmd == "/priglas_zanovo":
        n = 0
        for ln in con.execute("SELECT * FROM inv_links WHERE owner=? AND active=1", (uid,)).fetchall():
            try:
                B.tg("revokeChatInviteLink", chat_id=B.CHANNEL, invite_link=ln["link"])
            except B.TgError as e:
                log.warning("revoke %s: %s", ln["link"], e)
            con.execute("UPDATE inv_links SET active=0 WHERE id=?", (ln["id"],))
            n += 1
        con.execute("DELETE FROM inv_ann WHERE user_id=?", (uid,))
        con.commit()
        _st_set(con, f"iv:wait:{uid}", None)
        B.send(chat, f"🔄 Ссылок удалено: {n}. Теперь ты как новый человек — вот анонс:")
        send_ann(con, uid)
    elif cmd == "/priglas_anons":
        B.send(chat, announcement(), ann_kb())
    elif cmd == "/priglas_rassylka":
        if uid != chat or uid not in B.ADMIN_IDS:
            return
        if args == ["off"]:
            _st_set(con, "iv:old_day", None)
            B.send(chat, "Запланированная рассылка отменена.")
            return
        if MODE != "on":
            B.send(chat, "Рассылку можно запланировать только при включённой программе приглашений.")
            return
        try:
            day = datetime.strptime(args[0], "%Y-%m-%d").date() if len(args) == 1 else None
        except ValueError:
            day = None
        today = date(*B.msk_now()[:3])
        if not day or day <= today:
            B.send(chat, "Укажи будущую дату в формате ГГГГ-ММ-ДД. Для отмены — /priglas_rassylka off.")
            return
        _st_set(con, "iv:old_day", day.isoformat())
        B.send(chat, f"Рассылка запланирована на {day:%d.%m.%Y}, с 12:00 МСК. "
                     f"Подходящих подписчиков сейчас: {len(old_candidates(con))}.")
    elif cmd == "/priglas_starye":
        cand = old_candidates(con)
        queued = con.execute("SELECT COUNT(*) c FROM inv_ann WHERE status='old'").fetchone()["c"]
        n = int(args[0]) if args and args[0].isdigit() else 0
        if n > 0 and os.environ.get("INVITE_OLD_ANNOUNCEMENTS") != "on":
            B.send(chat, "Рассылка давним подписчикам пока выключена.")
            return
        if n <= 0:
            B.send(chat, f"👴 Старые (пришли до запуска, в канале, анонса не было): {len(cand)}. В очереди: {queued}.\n"
                         "Отправить части: <code>/priglas_starye 30</code> — выберу случайных, анонс уйдёт днём 12–20, "
                         "~30 в час. Кнопка в меню появится только у них.")
            return
        import random
        pick = random.sample([r["id"] for r in cand], min(n, len(cand)))
        for u in pick:
            _ann_mark(con, u, "old")
            B.event(con, u, "invite_old")
        B.send(chat, f"✅ В очереди на анонс: {len(pick)} (осталось старых {len(cand) - len(pick)}). "
                     "Уйдут днём 12–20, ~30 в час. Итог — строка «Воронка» в /stats.")
    elif cmd == "/priglas_demo":
        ln = get_link(con, uid)
        if not ln:
            B.send(chat, "Сначала получи ссылку: /priglas → «Получить ссылку».")
            return
        base = DEMO_BASE - con.execute("SELECT COUNT(*) c FROM inv_joins WHERE demo=1").fetchone()["c"]
        old = _now() - (HOLD_DAYS + 1) * 86400
        for i in range(4):
            register_join(con, ln, base - i, has_un=(i % 2 == 0), demo=1, ts=old + i * 600)
        register_join(con, ln, base - 4, has_un=True, demo=1)
        check_due(con)
        B.send(chat, "🧪 Добавил 5 демо-вступивших: 4 прошли проверку 7 дней, 1 на проверке.")
        open_screen(con, uid, chat)
    elif cmd == "/priglas_vyplata":
        check_due(con)
        if not start_payouts(con, force_owner=uid):
            B.send(chat, "Нечего выплачивать: нет проверенных вступивших без выплаты (или выплата уже ждёт). "
                         "Для демо — /priglas_demo.")
    elif cmd == "/priglas_sbros":
        pids = [r["pay_id"] for r in con.execute("SELECT DISTINCT pay_id FROM inv_joins WHERE demo=1 AND pay_id IS NOT NULL")]
        n = con.execute("DELETE FROM inv_joins WHERE demo=1").rowcount
        for p in pids:
            con.execute("DELETE FROM inv_pay WHERE id=?", (p,))
            con.execute("UPDATE inv_joins SET pay_id=NULL WHERE pay_id=?", (p,))   # настоящие вернутся к выплате
        con.commit()
        _st_set(con, f"iv:wait:{uid}", None)
        B.send(chat, f"🧹 Убрал демо-вступивших: {n}, выплат: {len(pids)}.")
    elif cmd == "/ref":
        if not args:
            B.send(chat, "Формат: <code>/ref Сергей 50 60</code> — имя, цена (по умолчанию 50), потолок (20).")
            return
        nums = [a for a in args if a.isdigit()]
        label = " ".join(a for a in args if not a.isdigit())[:24] or "без имени"
        price = int(nums[0]) if nums else PRICE
        cap = int(nums[1]) if len(nums) > 1 else CAP
        try:
            ln = create_link(con, None, label, price, cap)
        except B.TgError as e:
            B.send(chat, f"❌ {html.escape(str(e))}\nНужно право бота «Приглашение пользователей» в канале.")
            return
        B.send(chat, f"🔗 Ссылка для «{html.escape(label)}»: {ln['link']}\n{price} ₽ за живого, потолок {cap}. "
                     f"Считается так же — через {HOLD_DAYS} дней, карточка выплаты придёт тебе.")
    elif cmd == "/ref_limit":
        if len(args) < 2 or not args[0].isdigit() or not args[1].isdigit():
            B.send(chat, "Формат: <code>/ref_limit 123456789 40</code>")
            return
        n = con.execute("UPDATE inv_links SET cap=? WHERE owner=? AND active=1", (int(args[1]), int(args[0]))).rowcount
        con.commit()
        B.send(chat, f"Потолок {args[1]} для ID {args[0]}." if n else "Ссылки у этого ID нет.")
        if n:
            _notify(int(args[0]), f"🔥 Лимит поднят до {args[1]} человек — зови дальше!")
    elif cmd == "/ref_list":
        rows = con.execute("SELECT * FROM inv_links WHERE active=1 ORDER BY id DESC LIMIT 30").fetchall()
        if not rows:
            B.send(chat, "Ссылок пока нет.")
            return
        out = ["🔗 <b>Ссылки-приглашения</b>"]
        for ln in rows:
            c = counts(con, ln["id"])
            who = f"ID {ln['owner']}" if ln["owner"] else html.escape(ln["label"] or "")
            out.append(f"• {who}: вступили {c['joined']} · проверка {c['wait']} · ок {c['ok']} · вышли {c['left']} · "
                       f"выплачено {_rub(c['paid'])}")
        B.send(chat, "\n".join(out))


def stats_line(con, since=0):
    r = con.execute("SELECT SUM(status NOT IN ('self','repeat')) n, SUM(status='wait') waiting, "
                    "SUM(status='ok') ok, SUM(status='left') left_early FROM inv_joins "
                    "WHERE demo=0 AND joined_at>=?", (since,)).fetchone()
    links = con.execute("SELECT COUNT(*) c FROM inv_links WHERE created>=?", (since,)).fetchone()["c"]
    paid = con.execute("SELECT COALESCE(SUM(amount),0) s FROM inv_pay WHERE status='paid' AND COALESCE(done_at,0)>=? AND id NOT IN "
                       "(SELECT pay_id FROM inv_joins WHERE demo=1 AND pay_id IS NOT NULL)", (since,)).fetchone()["s"]
    ev = {row["type"]: row["c"] for row in con.execute(
        "SELECT type, COUNT(DISTINCT user_id) c FROM events WHERE type LIKE 'invite_%' AND ts>=? "
        f"AND user_id NOT IN ({','.join(str(int(x)) for x in B.ADMIN_IDS) or '0'}) GROUP BY type", (since,))}   # свои проверки не считаем
    bans = con.execute("SELECT COUNT(*) c, COALESCE(SUM(removed),0) r FROM inv_ban WHERE ts>=?", (since,)).fetchone()
    payment = f"Выплачено за период — {_rub(paid)}" if since else f"Выплачено всего — {_rub(paid)}"
    lines = [
        "\n🤝 <b>Позови друга</b>",
        f"Анонс получили — {ev.get('invite_ann', 0)} · «Подробнее» — {ev.get('invite_ann_more', 0)}"
        f" · «Не интересно» — {ev.get('invite_ann_no', 0)}",
        f"Открыли из меню — {ev.get('invite_open', 0)} · создано ссылок — {links}",
        f"Новых подписчиков по ссылкам — {r['n'] or 0}",
        f"Проверка через {HOLD_DAYS} дней: ждут — {r['waiting'] or 0} · остались — {r['ok'] or 0}"
        f" · вышли — {r['left_early'] or 0}",
        payment,
        f"Использовано мест в текущем месяце — {month_used(con)} из {MONTH_CAP}",
    ]
    if bans["c"]:
        lines.append(f"Забанено: {bans['c']} · удалено из канала: {bans['r']}")
    return "\n".join(lines)
