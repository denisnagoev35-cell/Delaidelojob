"""«🤝 Позови своих» — личные ссылки-приглашения в канал, 100 ₽ за живого вступившего.

Как работает:
- человек получает личную ссылку на канал (createChatInviteLink, имя inv<id>);
- Telegram присылает боту chat_member: кто вступил и по какой ссылке — засчитываем хозяину ссылки;
- через 7 дней проверяем, остался ли вступивший в канале; остался — +100 ₽ к выплате;
- по понедельникам (с первого подтверждённого приглашения) бот спрашивает у человека телефон и банк для СБП и шлёт админу карточку
  с «✅ Выплачено» / «❌ Отклонить»; переводит админ сам, телефон после выплаты стирается;
- анонс кнопки — один раз, днём, не раньше чем через 24 часа после новой подписки; после отказа остаётся только нейтральный вход из главного меню.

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
import secrets
import time
import urllib.parse

log = logging.getLogger("invite")
MODE = os.environ.get("INVITE_MODE", "test").strip().lower()

PRICE = 100              # ₽ за живого вступившего
CAP = 30
MONTH_BUDGET = 10_000
MONTH_CAP = MONTH_BUDGET // PRICE
HOLD_DAYS = 7           # через сколько дней проверяем, остался ли
PAY_WEEKDAY = 0
ANN_DELAY = 24 * 60 * 60

WINDOW_MSK = (12, 20)   # анонсы и запросы реквизитов — только днём
ANN_PER_TICK = 5        # анонсов за заход (раз в минуту)
EVERY_SEC = 60
DEMO_BASE = -900000     # id «демо-вступивших» для /priglas_demo

SCHEMA = """
CREATE TABLE IF NOT EXISTS inv_links(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, label TEXT,
  link TEXT UNIQUE, name TEXT, price INTEGER, cap INTEGER, created INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS inv_joins(user_id INTEGER PRIMARY KEY, link_id INTEGER, joined_at INTEGER,
  status TEXT, checked_at INTEGER, pay_id INTEGER, has_un INTEGER, demo INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS inv_pay(id INTEGER PRIMARY KEY AUTOINCREMENT, link_id INTEGER, owner INTEGER,
  amount INTEGER, n INTEGER, phone TEXT, bank TEXT, status TEXT, created INTEGER, done_at INTEGER);
CREATE TABLE IF NOT EXISTS inv_followup(user_id INTEGER PRIMARY KEY, link_id INTEGER, due INTEGER, status TEXT);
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


def migrate_rewards(con):
    """Freeze previously earned rates before upgrading personal links, once."""
    with con:
        con.execute("BEGIN IMMEDIATE")
        if "reward" in {r[1] for r in con.execute("PRAGMA table_info(inv_joins)")}:
            return
        con.execute("ALTER TABLE inv_joins ADD COLUMN reward INTEGER")
        con.execute("UPDATE inv_joins SET reward=(SELECT price FROM inv_links WHERE id=inv_joins.link_id)")
        con.execute("UPDATE inv_links SET price=? WHERE owner IS NOT NULL AND price=50", (PRICE,))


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


def month_closed(con, now=None, price=PRICE):
    n, total = con.execute("SELECT COUNT(*), COALESCE(SUM(reward),0) FROM inv_joins "
                           "WHERE demo=0 AND status IN ('wait','ok') AND joined_at>=?",
                           (month_start(now),)).fetchone()
    return n >= MONTH_CAP or total + price > MONTH_BUDGET


CLOSED_TEXT = ("🤝 <b>Позови друзей</b>\n\nНабор на этот месяц закрыт — все места разобрали. "
               "Загляни в начале следующего месяца: ссылка и счётчики сохранятся, а новые вступления снова "
               "начнут засчитываться.")


# ---------- кому видна кнопка ----------

def launch_ts(con):
    """Метка запуска старой версии для административных отчётов."""
    v = _st_get(con, "iv:launch")
    if v is None:
        v = _now()
        _st_set(con, "iv:launch", v)
    return int(v)


def quiet_entry(con, uid):
    # Include links deleted before opt-outs were recorded in inv_ann.
    return bool(con is not None and uid and (
        con.execute("SELECT 1 FROM inv_ann WHERE user_id=? AND status='no'", (uid,)).fetchone()
        or _st_get(con, f"iv:remaining:{uid}") is not None))


def eligible(con, uid, *, home=False):
    if con is None:
        return False
    if get_link(con, uid):
        return True
    if not home and quiet_entry(con, uid):
        return False
    return bool(B.get_user(con, uid) and B.member(con, uid))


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


def allowed(uid, con=None, *, home=False):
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
    return eligible(con or _con, uid, home=home)


NEUTRAL = "🤝 Реферальная программа"
MAX_REWARD = _rub(PRICE * CAP)
CTA = f"💸 Пригласи друзей · до {MAX_REWARD}"
DIGEST = INDEX = f"💸 Позови друзей · до {MAX_REWARD}"
ARTICLE = f"🤝 Позови коллег · до {MAX_REWARD}"
SHARE_TEXT = ("Смотри, тут можно сравнить свою зарплату с тем, сколько сейчас платят "
              "в других заведениях Москвы и области. Плюс вакансии и подработки выкладывают 👇")


def menu_btn(uid=None, con=None, source="menu"):
    con = con or _con
    ln = get_link(con, uid) if con is not None and uid else None
    if ln:
        due = counts(con, ln["id"])["due"]
        return ("💰 Мой заработок · " + _rub(due), "iv:wallet")
    label = NEUTRAL if quiet_entry(con, uid) else CTA
    return (label, "iv:open" if source == "menu" else "iv:open:" + source)


def terms_text(price=PRICE, cap=CAP):
    return ("🤝 <b>Почему мы за это платим?</b>\n\n"
            "Мы развиваем «Делай Дело JOB» и часть рекламного бюджета отдаём подписчикам за рекомендации.\n\n"
            "<b>Как получить деньги?</b>\n"
            "1️⃣ Отправь свою личную ссылку знакомому.\n"
            "2️⃣ Друг впервые подписывается на канал по этой ссылке.\n"
            f"3️⃣ Если он не выйдет за {HOLD_DAYS} дней, начислим {_rub(price)}.\n"
            "4️⃣ В ближайший понедельник после проверки запросим телефон и банк для СБП. "
            "Перед переводом администратор проверит приглашения. До выплаты оставайся подписчиком.\n\n"
            "<b>Выплачиваем с первого подтверждённого приглашения.</b>\n"
            f"До {cap} человек по ссылке (до {_rub(cap * price)}). На всех участников — {MONTH_CAP} мест в месяц. "
            "Если места кончились, новые вступления до начала следующего месяца не засчитываются.\n"
            "Если удалить ссылку до отметки «Выплачено», все невыплаченные суммы и заявки отменятся.\n"
            "Только реальные люди. Спам и накрутка запрещены. Самоприглашения, боты и повторные подписки не учитываются.\n\n"
            "Вложений нет. Мы не просим коды из SMS, данные карты или переводы. "
            "Номер удаляем после выплаты.")


def announcement(price=PRICE):
    return ("💸 <b>Сколько у тебя знакомых в общепите?</b>\n\n"
            f"Порекомендуй «Делай Дело JOB» и получи <b>{_rub(price)}</b> за каждого друга.\n\n"
            "Вспомни, с кем работаешь, работал раньше или учился. Кому-то нужна подработка, "
            "а кому-то интересно, сколько платят в других заведениях.\n\n"
            f"👤 1 друг — {_rub(price)}\n👥 5 друзей — {_rub(5*price)}\n"
            f"🔥 10 друзей — {_rub(10*price)}\n💰 До {_rub(CAP*price)} за {CAP} друзей\n\n"
            "За рекомендации платим из рекламного бюджета. "
            "Другу нужно впервые подписаться по твоей ссылке и остаться на 7 дней.\n\n"
            "Выплачиваем даже за одного друга — по понедельникам через СБП. До выплаты оставайся подписчиком.\n\n"
            "👇 Вместе со ссылкой получишь готовое сообщение для друзей.")


def ann_kb(src="ann", back=None):
    rows = [[("💸 Получить свою ссылку", "iv:get:" + src)],
            [("ℹ️ Условия и выплаты", "iv:terms:" + src)],
            [("Не интересно", "iv:no")]]
    if src in ("menu", "salary", "jobs"):
        rows.append(B.nav_row(back) if back else [("🏠 В меню", "iv:home")])
    return B.kb(rows)


def post_preview_allowed(uid, chat_id):
    if uid != chat_id or uid not in B.ADMIN_IDS:
        return False
    configured = os.environ.get("INVITE_PILOT_ID", "").strip()
    return configured == str(uid) if configured else len(B.ADMIN_IDS) == 1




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
    if owner is not None and banned(con, owner):
        raise PermissionError("Referral access blocked")
    name = (f"inv{owner}" if owner else f"ref {label}")[:32]
    if owner and _st_get(con, f"iv:remaining:{owner}") is not None:
        name = f"inv{owner}_{secrets.token_hex(5)}"[:32]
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
    to_pay = con.execute("SELECT COUNT(*) c, COALESCE(SUM(reward),0) due FROM inv_joins j WHERE link_id=? AND status='ok' AND "
                         "(pay_id IS NULL OR pay_id IN (SELECT id FROM inv_pay WHERE status IN ('ask','wait')))",
                         (link_id,)).fetchone()
    waiting = con.execute("SELECT COALESCE(SUM(reward),0) FROM inv_joins WHERE link_id=? AND status='wait'",
                          (link_id,)).fetchone()[0]
    return {"due": to_pay["due"], "waiting": waiting, "joined": sum(r.values()) - r.get("self", 0) - r.get("repeat", 0), "repeat": r.get("repeat", 0), "wait": r.get("wait", 0), "ok": r.get("ok", 0),
            "left": r.get("left", 0), "over": r.get("over", 0), "month": r.get("month", 0), "to_pay": to_pay["c"], "paid": paid,
            "counted": r.get("wait", 0) + r.get("ok", 0)}


def reward_hint(ln):
    return (f"💰 <b>По {_rub(ln['price'])} за каждого друга</b>, который впервые подпишется "
            f"на канал по твоей ссылке и останется на {HOLD_DAYS} дней. "
            f"До {_rub(ln['price'] * ln['cap'])} по ссылке.")


def screen(con, ln):
    title = "Кому ещё пригодится канал?" if counts(con, ln["id"])["joined"] else "Начнём с одного друга?"
    return (f"🎉 <b>Ты участвуешь!</b> {title}\n\n"
            "Вспомни, с кем ты выходил на смены. Может, кто-то ищет подработку "
            "или хочет узнать, сколько платят в других заведениях Москвы и области.\n\n"
            f"{reward_hint(ln)}\n"
            "Выплачиваем даже за одного. До выплаты оставайся подписчиком.\n\n"
            f"🔗 <b>Твоя личная ссылка</b>\n<code>{html.escape(ln['link'])}</code>\n\n"
            "Сообщение уже готово. Выбери друга, проверь текст и отправь.")


def screen_kb(ln, post_id=None, back=None, remind=False):
    terms = "iv:terms:walletlink" if back == "iv:wallet" else "iv:terms:link"
    return B.kb([[("📤 Выбрать друга", share_url(ln["link"]))],
                 [("🔗 Отправить только ссылку", share_url(ln["link"], None))],
                 *([] if back == "iv:wallet" else [[("💰 Мой заработок", "iv:wallet")]]),
                 [("ℹ️ Условия и выплаты", terms)],
                 *([[("Не напоминать о приглашении", "iv:quiet")]] if remind else []),
                 B.nav_row(back)])


def next_collection(con, now=None):
    local = time.gmtime((_now() if now is None else now) + 10800)
    days = (PAY_WEEKDAY - local.tm_wday) % 7
    if days == 0 and _st_get(con, "iv:paid_week") == time.strftime("%Y-%W", local):
        days = 7
    return time.strftime("%d.%m", time.gmtime(calendar.timegm(local) + days*86400))


LEVELS = (1, 3, 5, 10, 20, 30)


def seed_levels(con):
    """Remember pre-upgrade progress silently, including a first friend who left."""
    if _st_get(con, "iv:levels_ready"):
        return
    with con:
        for owner, cap, current, total in con.execute("""
                SELECT l.owner,l.cap,SUM(j.status IN ('wait','ok')),COUNT(*)
                FROM inv_links l JOIN inv_joins j ON j.link_id=l.id
                WHERE l.owner IS NOT NULL AND j.demo=0 AND j.status IN ('wait','ok','left','cancelled','rejected')
                GROUP BY l.id"""):
            for n in set(LEVELS + (cap,)):
                if n and (n <= current or (n == 1 and total)):
                    con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?,?)",
                                (f"iv:level:{owner}:{n}", str(_now())))
        con.execute("INSERT OR IGNORE INTO state(key,value) VALUES('iv:levels_ready','1')")


def invite_limit(con, ln, c):
    if c["counted"] >= ln["cap"]:
        return f"Все места по ссылке заняты. Если нужен больший лимит, напиши {CONTACT}."
    if month_closed(con, price=ln["price"]):
        return "Набор на этот месяц закрыт. Новые приглашения пока не засчитываются."
    return ""


def goal_text(ln, c, *, in_wallet=False):
    n = c["counted"]
    if not n or n >= ln["cap"]:
        return ""
    # Keep historical rates and include previous transfers exactly once.
    total = c["paid"] + c["due"] + c["waiting"]
    target = next((k for k in LEVELS if n < k <= ln["cap"]), ln["cap"])
    if n == 1:
        if not c["waiting"]:
            return f"🎯 Ещё один друг пройдёт проверку — и за двоих получится {_rub(total + ln['price'])}."
        return f"🎯 За двоих после проверки — {_rub(total + ln['price'])}. Кому ещё пригодится канал?"
    amount = total + (target-n) * ln["price"]
    friends = B.plural(target, "друга", "друзей", "друзей")
    remaining = target - n
    more = B.plural(remaining, "приглашение", "приглашения", "приглашений")
    note = " Начислим за тех, кто пройдёт проверку." if in_wallet else ""
    return (f"🎯 Следующая цель — {_rub(amount)} за {target} {friends}.\n"
            f"До цели — ещё {remaining} {more}.{note}")


def wallet(con, ln, c=None):
    c = c or counts(con, ln["id"])
    date = next_collection(con)
    limit = invite_limit(con, ln, c)
    footer = limit or ((goal_text(ln, c, in_wallet=True) + "\n\n" if c["counted"] else "") +
                       f"🔗 <code>{html.escape(ln['link'])}</code>")
    return ("💰 <b>Мой заработок</b>\n\n"
            f"👥 Вступили — {c['joined']}\n✅ Прошли проверку — {c['ok']}\n"
            f"⏳ На проверке — {c['wait']}\n🚪 Вышли раньше срока — {c['left']}\n"
            f"Повторные — {c['repeat']} · Сверх лимита — {c['over'] + c['month']}\n\n"
            f"<b>Заработано всего — {_rub(c['paid'] + c['due'])}</b>\n"
            f"Выплачено — {_rub(c['paid'])}\nК выплате — {_rub(c['due'])}\n"
            f"На проверке — {_rub(c['waiting'])}\n\n"
            f"Следующий сбор заявок на выплату — {date}.\n"
            f"Мест занято — {c['counted']} из {ln['cap']}.\n"
            f"{footer}")


def post_announcement_kb(post_id):
    return ann_kb(f"post{post_id}")


def attach_post_button(con, post_id, label, kind="post", *, first_button=None, share_button=None):
    if MODE != "on":
        return False
    _st_set(con, f"iv:post:{post_id}", kind)
    url = f"https://t.me/{B.BOT_USERNAME}?start=ivpost_{post_id}"
    rows = [[tuple(first_button)]] if first_button else []
    rows.append([(label, url)])
    if share_button:
        rows.append([share_button])
    try:
        B.tg("editMessageReplyMarkup", chat_id=B.CHANNEL, message_id=post_id,
             reply_markup=B.kb(rows))
        return True
    except B.TgError as exc:
        if "message is not modified" in str(exc).lower():
            return True
        log.warning("invite button for published post %s: %s", post_id, exc)
        return False


def published_post(con, post_id):
    return MODE == "on" and bool(_st_get(con, f"iv:post:{post_id}"))


def start_from_post(con, uid, chat_id, payload):
    match = re.fullmatch(r"ivpost_([1-9][0-9]{0,9})", payload)
    if not match or uid != chat_id or not published_post(con, int(match[1])):
        return False
    if banned(con, uid):
        B.send(chat_id, "Программа приглашений сейчас недоступна для твоего аккаунта.")
    else:
        open_screen(con, uid, chat_id, post_id=int(match[1]))
        B.event(con, uid, "invite_post_seen", str(int(match[1])))
    return True


# ---------- экраны для человека ----------

def open_screen(con, uid, chat_id, mid=None, post_id=None, source="menu", view="link"):
    if banned(con, uid):
        return
    ln = get_link(con, uid)
    back = B.parent_screen(con, uid, mid, "invite")
    if post_id:
        source = f"post{post_id}"
    if not ln:
        cap = int(_st_get(con, f"iv:remaining:{uid}") or CAP)
        if cap <= 0:
            t, markup = f"Лимит приглашений исчерпан. Напиши {CONTACT}.", B.kb([B.nav_row(back)])
        elif cap != CAP and not month_closed(con):
            t, markup = (f"По новой ссылке осталось мест: {cap}. За каждого подтверждённого друга — {_rub(PRICE)}.",
                         ann_kb(source, back))
        else:
            t, markup = (CLOSED_TEXT, None) if month_closed(con) else (announcement(), ann_kb(source, back))
    elif view == "history":
        rows = con.execute("SELECT created, amount, status FROM inv_pay WHERE link_id=? ORDER BY id DESC LIMIT 20",
                           (ln["id"],)).fetchall()
        names = {"paid":"выплачено", "ask":"нужны реквизиты", "wait":"на проверке", "rejected":"отклонено"}
        lines = [f"{time.strftime('%d.%m.%Y', time.gmtime(r['created']+10800))} · {_rub(r['amount'])} · {names[r['status']]}" for r in rows]
        t = "📋 <b>Последние заявки на выплату</b>\n" + ("\n".join(lines) or "Заявок пока нет.")
        markup = B.kb([B.nav_row("iv:wallet")])
    elif view == "wallet":
        c = counts(con, ln["id"])
        t = wallet(con, ln, c)
        invite_rows = [] if invite_limit(con, ln, c) else [[("📤 Пригласить друзей", "iv:link:walletlink")]]
        markup = B.kb(invite_rows + [
                       [("📋 История выплат", "iv:history")],
                       [("ℹ️ Условия и выплаты", "iv:terms:wallet")],
                       [("🗑 Удалить ссылку", f"iv:remove:{ln['id']}")],
                       B.nav_row(back)])
    elif (limit := invite_limit(con, ln, counts(con, ln["id"]))):
        t = limit
        markup = B.kb([[("💰 Мой заработок", "iv:wallet")]])
    else:
        pending = con.execute("SELECT 1 FROM inv_followup WHERE user_id=? AND status='pending' AND due>=?", (uid, _now()-86400)).fetchone()
        t = screen(con, ln)
        markup = screen_kb(ln, back="iv:wallet" if source == "walletlink" else back,
                           remind=bool(pending))
    if mid:
        B.edit(chat_id, mid, t, markup or B.kb([[("🏠 В меню", "iv:home")]]))
    else:
        B.send(chat_id, t, markup)


def remove_link(con, uid, mid, action, link_id, token):
    """Only the owner may revoke the exact link confirmed in this private message."""
    ln = get_link(con, uid)
    if not ln or ln["id"] != link_id:
        return B.edit(uid, mid, "Эта ссылка уже недоступна.", B.kb([B.nav_row()]))
    key = f"iv:remove:{uid}"
    c = counts(con, link_id)
    snapshot = f"{link_id}:{mid}:{c['due']}:{c['waiting']}:{c['counted']}"
    if action == "remove":
        token = secrets.token_hex(8)
        _st_set(con, key, f"{token}:{snapshot}:{_now()}")
        text = ("⚠️ <b>Удалить личную ссылку?</b>\n\n"
                "Все отправленные копии перестанут работать. Статистика в твоём кабинете обнулится. "
                "Использованные места в лимите не восстановятся.\n\n"
                f"К выплате — <b>{_rub(c['due'])}</b>\nНа проверке — <b>{_rub(c['waiting'])}</b>\n\n"
                "Эти суммы сгорят, даже если ты уже отправил реквизиты. "
                "Чтобы получить деньги, дождись перевода и отметки «Выплачено».\n\n"
                "Уже выплаченные деньги останутся у тебя. Восстановить ссылку нельзя.")
        return B.edit(uid, mid, text, B.kb([
            [("⬅️ Отмена", f"iv:keep:{link_id}:{token}")],
            [("🗑 Да, удалить ссылку", f"iv:confirm:{link_id}:{token}")]]))
    saved = _st_get(con, key) or ""
    expected, _, stamp = saved.rpartition(":")
    if not token or not expected.startswith(token + ":"):
        return open_screen(con, uid, uid, mid, view="wallet")
    _st_set(con, key, None)
    if action == "keep":
        return open_screen(con, uid, uid, mid, view="wallet")
    if expected != f"{token}:{snapshot}" or not stamp.isdigit() or _now()-int(stamp) > 600:
        return B.edit(uid, mid, "Подтверждение устарело или суммы изменились. Ссылка сохранена.",
                      B.kb([[("💰 Мой заработок", "iv:wallet")]]))
    try:
        result = B.tg("revokeChatInviteLink", chat_id=B.CHANNEL, invite_link=ln["link"])
        revoked = isinstance(result, dict) and result.get("is_revoked") and result.get("invite_link") == ln["link"]
    except B.TgError:
        revoked = False
    if not revoked:
        return B.edit(uid, mid, f"Telegram не подтвердил отзыв ссылки. Начисления сохранены. Напиши {CONTACT}.",
                      B.kb([[("💰 Мой заработок", "iv:wallet")]]))
    with con:
        con.execute("UPDATE inv_links SET active=0 WHERE id=? AND owner=?", (link_id, uid))
        pending = con.execute("SELECT id FROM inv_pay WHERE link_id=? AND status IN ('ask','wait')",
                              (link_id,)).fetchall()
        con.execute("""UPDATE inv_joins SET status='cancelled' WHERE link_id=? AND status IN ('wait','ok')
                    AND NOT EXISTS (SELECT 1 FROM inv_pay WHERE id=inv_joins.pay_id AND status='paid')""", (link_id,))
        con.execute("""UPDATE inv_pay SET status='cancelled',done_at=?,phone=NULL,bank=NULL
                    WHERE link_id=? AND status IN ('ask','wait')""", (_now(), link_id))
        con.execute("DELETE FROM state WHERE key=?", (f"iv:wait:{uid}",))
        con.execute("UPDATE inv_followup SET status='quiet' WHERE user_id=?", (uid,))
        con.execute("INSERT OR REPLACE INTO inv_ann(user_id,status,ts) VALUES(?,'no',?)", (uid, _now()))
        con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)",
                    (f"iv:remaining:{uid}", str(max(0, ln["cap"]-c["counted"]))))
    for pay in pending:
        for admin in B.ADMIN_IDS:
            warning = f"⛔ Заявка №{pay['id']} отменена участником. Не переводить деньги."
            card_key = f"iv:paycard:{pay['id']}:{admin}"
            card_mid = _st_get(con, card_key)
            if card_mid:
                try:
                    B.edit(admin, int(card_mid), warning)
                except B.TgError:
                    log.warning("Could not update cancelled payout card %s", pay["id"])
                _st_set(con, card_key, None)
            _notify(admin, warning)
    B.event(con, uid, "invite_removed")
    B.edit(uid, mid, "Ссылка удалена. Статистика обнулена, невыплаченные начисления отменены.",
           B.kb([B.nav_row()]))


def callback(con, uid, chat_id, mid, data):
    if data in ("iv:reset", "iv:reset_no"):
        if uid in B.ADMIN_IDS:
            B.edit(chat_id, mid, "Отменено, ничего не трогал." if data.endswith("_no") else reset_all(con))
        return
    if data.split(":")[1] in ("paid", "rej", "ban", "banok", "cback", "verify"):
        if uid in B.ADMIN_IDS:
            admin_pay_cb(con, chat_id, mid, data)
        return
    if uid != chat_id or not enabled() or (MODE == "test" and uid not in B.ADMIN_IDS) or banned(con, uid):
        return
    removal = re.fullmatch(r"iv:(remove|keep|confirm):([1-9][0-9]{0,18})(?::([0-9a-f]{16}))?", data)
    if removal:
        return remove_link(con, uid, mid, removal[1], int(removal[2]), removal[3])
    if data.startswith("iv:index:"):
        num = data.split(":")[-1]
        if post_preview_allowed(uid, chat_id) and num.isdigit():
            B.send(chat_id, announcement(), post_announcement_kb(int(num)))
        return
    # Keep buttons in messages sent before the upgrade usable.
    old = re.fullmatch(r"iv:preview:(anons|back|terms|get):([1-9][0-9]{0,9})", data)
    if old:
        data = "iv:" + old[1] + ":post" + old[2]
    action, _, src = data[3:].partition(":")
    src = src or ("menu" if action == "open" else "ann")
    if src.startswith("post") and src[4:].isdigit():
        if not published_post(con, int(src[4:])) and not post_preview_allowed(uid, chat_id):
            return
    elif src not in ("ann", "menu", "salary", "jobs", "link", "wallet", "walletlink"):
        return
    ln = get_link(con, uid)
    if action == "quiet":
        con.execute("UPDATE inv_followup SET status='quiet' WHERE user_id=?", (uid,))
        con.commit()
        B.event(con, uid, "invite_followup_off")
        return B.edit(chat_id, mid, "👌 Больше не напомню о приглашении. Твоя ссылка остаётся активной." if ln
                      else "👌 Больше не напомню о приглашении.", B.kb([[("🏠 В меню", "iv:home")]]))
    if action == "no" and ln:
        return open_screen(con, uid, chat_id, mid, view="wallet")
    if action == "no":
        _ann_mark(con, uid, "no")
        B.event(con, uid, "invite_ann_no")
        B.edit(chat_id, mid, "Понял, больше не напомню 👍\nЕсли передумаешь, открой «🤝 Реферальная программа» в главном меню.", B.kb([[("🏠 В меню", "iv:home")]]))
    elif action == "home":
        B.edit(chat_id, mid, B.welcome(con, uid), B.home_kb(con, uid))
    elif action == "terms":
        B.event(con, uid, "invite_terms", src)
        rows = [] if ln else [[("💸 Получить свою ссылку", "iv:get:" + src)]]
        rows += [[("💬 Задать вопрос", "https://t.me/" + CONTACT.lstrip("@"))],
                 B.nav_row("iv:back:" + src)]
        B.edit(chat_id, mid, terms_text(ln["price"], ln["cap"]) if ln else terms_text(cap=int(_st_get(con, f"iv:remaining:{uid}") or CAP)), B.kb(rows))
    elif action == "get":
        if not ln:
            B.event(con, uid, "invite_attempt", src)
            if month_closed(con):
                return open_screen(con, uid, chat_id, mid)
            if uid not in B.ADMIN_IDS:
                member = B.member(con, uid, 0)
                if member is not True:
                    msg = ("Не удалось проверить подписку. Попробуй ещё раз." if member is None
                           else "Подпишись на канал и нажми «Проверить подписку».")
                    B.edit(chat_id, mid, msg, B.kb([[("Подписаться на канал", B.CHANNEL_INVITE)],
                            [("Проверить подписку", "iv:get:" + src)], B.nav_row("iv:back:" + src)]))
                    return
            try:
                remaining = int(_st_get(con, f"iv:remaining:{uid}") or CAP)
                if remaining <= 0:
                    return B.edit(chat_id, mid, f"Лимит приглашений исчерпан. Напиши {CONTACT}.", B.kb([B.nav_row()]))
                ln = create_link(con, uid, str(uid), cap=remaining)
            except B.TgError as exc:
                log.warning("createChatInviteLink %s: %s", uid, exc)
                B.send(chat_id, "Не получилось создать ссылку, попробуй чуть позже.")
                return
            _st_set(con, f"iv:source:{ln['id']}", src)
            B.event(con, uid, "invite_link", src)
            if MODE == "on" and uid not in B.ADMIN_IDS and not quiet_entry(con, uid):
                con.execute("""INSERT OR IGNORE INTO inv_followup
                    SELECT ?, ?, ?, 'pending' WHERE NOT EXISTS
                    (SELECT 1 FROM inv_ann WHERE user_id=? AND status='no')""",
                    (uid, ln["id"], _now()+48*3600, uid))
                con.commit()
        open_screen(con, uid, chat_id, mid)
    elif action in ("open", "more", "index_more", "wallet", "link", "history", "back", "anons"):
        if action == "link" and src == "ann" and ln and mid:
            B.event(con, uid, "invite_progress_click", str(mid))
        if action == "wallet":
            B.event(con, uid, "invite_wallet")
        if action in ("open", "more", "index_more"):
            B.event(con, uid, "invite_ann_more" if action == "more" else "invite_open", src)
        view = "wallet" if src == "wallet" else action
        separate = action == "open" and src not in ("menu", "salary", "jobs")
        open_screen(con, uid, chat_id, None if separate else mid, source=src, view=view)


def _notify(uid, text, markup=None):
    if not uid or uid < 0:
        return
    try:
        return B.send(uid, text, markup)
    except B.TgError as e:
        log.warning("invite notify %s: %s", uid, e)


def on_chat_member(con, cm):
    if not enabled():
        return
    uname = (cm.get("chat", {}).get("username") or "").lower()
    if str(cm.get("chat", {}).get("id")) != str(B.CHANNEL) and not (B.channel_username() and uname == B.channel_username().lower()):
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
    if not ln and il.get("invite_link") and con.execute(
            "SELECT 1 FROM inv_links WHERE link=? AND active=0", (il["invite_link"],)).fetchone():
        return
    if not ln and il.get("name"):
        ln = con.execute("SELECT * FROM inv_links WHERE name=? AND active=1 ORDER BY id DESC LIMIT 1",
                         (il["name"],)).fetchone()
    if not ln or (ln["owner"] and banned(con, ln["owner"])):
        return
    register_join(con, ln, uid, bool(user.get("username")), ts=cm.get("date"))


def register_join(con, ln, uid, has_un, demo=0, ts=None):
    if con.execute("SELECT 1 FROM inv_joins WHERE user_id=?", (uid,)).fetchone():
        return "dup"                      # засчитываем только первое вступление по любой ссылке
    u = B.get_user(con, uid) if uid > 0 else None
    if ln["owner"] == uid:
        status = "self"
    elif con.execute("""SELECT 1 FROM channel_only_events
                         WHERE user_id=? AND member=0 AND ts<=? LIMIT 1""", (uid, ts or _now())).fetchone():
        # Prior confirmed departure, even if this friend has never started the bot.
        # Never create a bot account or send a reminder based on a channel event.
        status = "repeat"
    elif u and (u["sub_at"] or con.execute(
            """SELECT 1 FROM membership WHERE user_id=? AND
               (baseline=1 OR joined_at IS NOT NULL OR EXISTS(
                   SELECT 1 FROM membership_events me WHERE me.user_id=membership.user_id AND me.member=0))""",
            (uid,)).fetchone()):
        status = "repeat"
    elif counts(con, ln["id"])["counted"] >= ln["cap"]:
        status = "over"
    elif not demo and month_closed(con, ts, ln["price"]):
        status = "month"
    else:
        status = "wait"
    con.execute("INSERT INTO inv_joins(user_id, link_id, joined_at, status, has_un, demo, reward) VALUES(?,?,?,?,?,?,?)",
                (uid, ln["id"], ts or _now(), status, int(has_un), demo, ln["price"]))
    if not demo and status != "self":
        con.execute("UPDATE inv_followup SET status='joined' WHERE link_id=? AND status='pending'", (ln["id"],))
    con.commit()
    if status == "wait" and not demo and month_closed(con):
        for a in B.ADMIN_IDS:
            _notify(a, f"🤝 Набор закрыт. Вступлений за месяц: {month_used(con)}. Бюджет — {_rub(MONTH_BUDGET)}. "
                       "Кнопка пишет «набор закрыт» до 1-го числа, новые вступления не засчитываются.")
    if status == "month":
        key = f"iv:month_note:{ln['owner']}:{time.strftime('%Y-%m', time.gmtime(_now() + 3 * 3600))}"
        if ln["owner"] and not _st_get(con, key):
            _st_set(con, key, 1)
            _notify(ln["owner"], "По твоей ссылке вступил человек, но набор на этот месяц уже закрыт — "
                                 "его не засчитали. С 1-го числа новые вступления снова считаются.")
    if status == "wait" and ln["owner"] and not demo:
        milestone(con, ln)
    return status


def send_progress(con, ln, title, c, note="", show_goal=False, paid=False):
    limit = invite_limit(con, ln, c)
    parts = [title]
    if note:
        parts.append(note)
    balance = [f"💰 К выплате — {_rub(c['due'])}", f"⏳ На проверке — {_rub(c['waiting'])}"]
    if c["paid"]:
        balance.append(f"✅ Выплачено — {_rub(c['paid'])}")
    parts.append("\n".join(balance))
    rows = []
    if limit:
        parts.append(limit)
    else:
        if show_goal:
            parts.append(goal_text(ln, c))
        if paid:
            parts.append(f"За каждого нового друга, который впервые подпишется по твоей ссылке "
                         f"и останется на {HOLD_DAYS} дней, начислим {_rub(ln['price'])}.")
        rows.append([("📤 Продолжить приглашать" if paid else "📤 Пригласить ещё", "iv:link")])
    rows.append([("💰 Мой заработок", "iv:wallet")])
    message = _notify(ln["owner"], "\n\n".join(parts), B.kb(rows))
    if not limit:
        kind = "level" if show_goal else "paid" if paid else "verified"
        if isinstance(message, dict) and message.get("message_id"):
            B.event(con, ln["owner"], "invite_progress_sent", f"{kind}:{message['message_id']}")
        else:
            B.event(con, ln["owner"], "invite_progress_uncertain", kind)


def milestone(con, ln):
    c = counts(con, ln["id"])
    n = c["counted"]
    if n not in LEVELS and n != ln["cap"]:
        return
    # A departure, a replacement link or an ambiguous delivery must not replay a level.
    key = f"iv:level:{ln['owner']}:{n}"
    claimed = con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?,?)", (key, str(_now()))).rowcount
    con.commit()
    if not claimed:
        return
    if n == 1:
        title = "🎉 <b>Первый друг уже с нами!</b>"
        note = f"Если друг останется в канале {HOLD_DAYS} дней, начислим {_rub(c['waiting'])}."
    else:
        friends = B.plural(n, "друг", "друга", "друзей")
        title = f"🔥 <b>По твоей ссылке уже {n} {friends}!</b>"
        total = c["paid"] + c["due"] + c["waiting"]
        suffix = " с учётом прошлых выплат" if c["paid"] else ""
        note = f"Если все пройдут проверку, за эти приглашения получится {_rub(total)}{suffix}."
    send_progress(con, ln, title, c, note, show_goal=True)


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
    rows = con.execute("SELECT j.*, l.owner FROM inv_joins j JOIN inv_links l ON l.id=j.link_id "
                       "WHERE j.status='wait' AND j.joined_at<=? LIMIT ?", (now - HOLD_DAYS * 86400, limit)).fetchall()
    credits = {}
    for r in rows:
        stay = True if r["demo"] else _in_channel(r["user_id"])
        if stay is None:
            continue
        changed = con.execute("UPDATE inv_joins SET status=?, checked_at=? WHERE user_id=? AND status='wait'",
                              ("ok" if stay else "left", now, r["user_id"])).rowcount
        con.commit()
        if changed and stay and not r["demo"] and r["owner"]:
            credits[r["link_id"]] = credits.get(r["link_id"], 0) + r["reward"]
    for link_id, amount in credits.items():
        ln = con.execute("SELECT * FROM inv_links WHERE id=? AND active=1", (link_id,)).fetchone()
        if not ln or banned(con, ln["owner"]):
            continue
        note = f"Следующий сбор заявок на выплату — {next_collection(con, now)}."
        if con.execute("SELECT 1 FROM inv_pay WHERE link_id=? AND status IN ('ask','wait')", (link_id,)).fetchone():
            note = "Новая сумма не входит в уже открытую заявку. Её можно будет получить после закрытия текущей заявки."
        send_progress(con, ln, f"✅ <b>Проверка пройдена! Начислено {_rub(amount)}</b>",
                      counts(con, link_id), note)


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
    if con.execute("""SELECT 1 FROM inv_pay a JOIN inv_pay b ON b.phone=a.phone
            WHERE a.id=? AND b.owner!=a.owner AND a.phone IS NOT NULL""", (pay_id,)).fetchone():
        out.append("номер СБП совпадает с другой открытой заявкой")
    return out


def start_payouts(con, force_owner=None):
    """Собрать выплаты: ок-вступившие без выплаты. force_owner — тест: только ему и без минимума."""
    q = ("SELECT l.id, l.owner, l.label, SUM(j.reward) amount, COUNT(*) n FROM inv_joins j JOIN inv_links l ON l.id=j.link_id "
         "WHERE j.status='ok' AND j.pay_id IS NULL AND (j.demo=0 OR ?=1) GROUP BY l.id")
    made = 0
    for r in con.execute(q, (int(force_owner is not None),)).fetchall():
        if force_owner is not None and r["owner"] != force_owner:
            continue
        amount = r["amount"]
        if force_owner is None and r["owner"] and (banned(con, r["owner"]) or _in_channel(r["owner"]) is not True):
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
        con.execute("UPDATE inv_joins SET pay_id=? WHERE link_id=? AND status='ok' AND pay_id IS NULL AND (demo=0 OR ?=1)", (pid, r["id"], int(force_owner is not None)))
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
    if pid is None or uid != msg["chat"]["id"]:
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


def admin_card(con, pid, chat_id=None, mid=None):
    p = con.execute("SELECT p.*, l.label FROM inv_pay p JOIN inv_links l ON l.id=p.link_id WHERE p.id=?", (pid,)).fetchone()
    if not p or p["status"] == "cancelled":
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
    verified = not p["owner"] or _in_channel(p["owner"]) is True
    if not verified:
        fl.append("СТОП — подписка пригласившего не подтверждена, перепроверь до перевода")
    req = f"СБП: {html.escape(p['phone'])} · {html.escape(p['bank'] or '')}" if p["phone"] else "реквизиты — у тебя"
    t = (f"💸 <b>Выплата №{pid}</b>: {who}\n{p['n']} чел. · <b>{_rub(p['amount'])}</b>\n{req}\n"
         f"⚠️ флажки: {', '.join(fl) if fl else 'нет'}")
    buttons = card_kb(pid)
    if not verified:
        buttons["inline_keyboard"][1].pop(0)
    if mid:
        B.edit(chat_id, mid, t, buttons)
        return
    for a in B.ADMIN_IDS:
        try:
            card = B.send(a, t, buttons)
            if isinstance(card, dict) and card.get("message_id"):
                _st_set(con, f"iv:paycard:{pid}:{a}", card["message_id"])
        except B.TgError as e:
            log.warning("invite admin card %s: %s", a, e)


def card_kb(pid):
    return B.kb([[("🔎 Повторно проверить перед переводом", f"iv:verify:{pid}")],
                 [("✅ Выплачено", f"iv:paid:{pid}"), ("❌ Отклонить", f"iv:rej:{pid}")],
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
    if p and p["status"] == "cancelled":
        return B.edit(chat_id, mid, f"⛔ Заявка №{pid} отменена. Не переводить деньги.")
    if act == "verify":
        if p and p["status"] == "wait":
            admin_card(con, pid, chat_id, mid)
        return
    if act == "cback" and p:
        if p["status"] == "wait":
            admin_card(con, pid, chat_id, mid)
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
    if not p or p["status"] in ("paid", "rejected", "cancelled"):
        B.edit(chat_id, mid, f"Выплата №{pid} уже закрыта.")
        return
    if act == "paid" and p["status"] != "wait":
        return
    if act == "paid" and p["owner"] and _in_channel(p["owner"]) is not True:
        B.send(chat_id, "Подписка пригласившего не подтверждена. Заявка осталась открытой.",
               B.kb([[("Проверить ещё раз", f"iv:verify:{pid}")]]))
        return
    if act == "paid":
        updated = con.execute("UPDATE inv_pay SET status='paid', done_at=?, phone=NULL, bank=NULL "
                              "WHERE id=? AND status='wait'", (_now(), pid)).rowcount
        if not updated:
            con.commit()
            return B.edit(chat_id, mid, f"Заявка №{pid} уже закрыта.")
        con.commit()
        ln = get_link(con, p["owner"]) if p["owner"] else None
        if ln and ln["id"] == p["link_id"]:
            first = not con.execute("""SELECT 1 FROM inv_pay p JOIN inv_joins j ON j.pay_id=p.id
                WHERE p.owner=? AND p.status='paid' AND p.id!=? AND j.demo=0 LIMIT 1""",
                (p["owner"], pid)).fetchone()
            real = con.execute("SELECT 1 FROM inv_joins WHERE pay_id=? AND demo=0", (pid,)).fetchone()
            if real:
                title = "🎉 <b>Поздравляем с первой выплатой!</b>" if first else "💸 <b>Выплата отправлена!</b>"
                send_progress(con, ln, title, counts(con, ln["id"]),
                              f"Отправили тебе {_rub(p['amount'])} через СБП. Спасибо, что рекомендуешь нас друзьям ❤️",
                              paid=True)
            else:
                _notify(p["owner"], "🧪 Демо-выплата отмечена.")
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
    """Обнуление статистики без снятия банов и сброса отказов."""
    n = 0
    for ln in con.execute("SELECT link FROM inv_links WHERE active=1").fetchall():
        try:
            B.tg("revokeChatInviteLink", chat_id=B.CHANNEL, invite_link=ln["link"])
            n += 1
        except B.TgError as e:
            log.warning("revoke %s: %s", ln["link"], e)
    # A statistics reset is neither consent to reminders nor an administrative unban.
    con.execute("DELETE FROM inv_ann WHERE status IS NOT 'no'")
    for t in ("inv_followup", "inv_links", "inv_joins", "inv_pay"):
        con.execute(f"DELETE FROM {t}")
    con.execute("DELETE FROM events WHERE type LIKE 'invite_%'")
    # Cancel any remaining deliveries, but never reopen a one-time campaign.
    con.execute("UPDATE state SET value='' WHERE key=?", (LEGACY_KEY,))
    con.execute("DELETE FROM state WHERE key LIKE 'iv:%' AND key NOT IN ('iv:launch','iv:v2',?) AND key NOT LIKE 'iv:post:%'", (LEGACY_KEY,))
    con.commit()
    _st_set(con, "iv:v2", _now())
    return f"🧹 Статистика приглашений обнулена, отозвано ссылок: {n}. Баны, отказы и момент запуска сохранены."


# ---------- анонс ----------

def _ann_mark(con, uid, status):
    con.execute("INSERT INTO inv_ann(user_id, status, ts) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET status=excluded.status, ts=excluded.ts", (uid, status, _now()))
    con.commit()


def legacy_ids(con):
    """Existing subscribers from before the immediate announcement rollout."""
    cutoff = int(_st_get(con, "iv:v2") or 0)
    rows = con.execute("""
        SELECT u.id FROM users u
        LEFT JOIN membership m ON m.user_id=u.id
        LEFT JOIN remind r ON r.user_id=u.id
        WHERE u.id>0 AND u.first_seen<? AND COALESCE(m.current,u.member,u.subscribed)=1
          AND COALESCE(m.joined_at,u.sub_at,0)<?
          AND COALESCE(r.status,'') NOT IN ('optout','blocked')
          AND NOT EXISTS (SELECT 1 FROM inv_ann WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM inv_links WHERE owner=u.id)
          AND NOT EXISTS (SELECT 1 FROM inv_ban WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM sub_queue WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM state WHERE key='pending_blocked:'||u.id)
          AND NOT EXISTS (SELECT 1 FROM events WHERE user_id=u.id AND
              (type GLOB 'invite_*' OR type IN ('legacy20_selected','legacy20_sent')
               OR (type='start' AND data GLOB 'ivpost_*')))
        ORDER BY u.id""", (cutoff, cutoff))
    return [r["id"] for r in rows if r["id"] not in B.ADMIN_IDS]


LEGACY_KEY = "iv:legacy20"  # Keep the original key and event names across upgrades.


def legacy_admin(con, chat, uid, args):
    if uid not in B.ADMIN_IDS or chat != uid or MODE != "on":
        return
    value = _st_get(con, LEGACY_KEY)
    if value is not None:
        pending = value.split()
        if args == ["стоп"] and pending:
            _st_set(con, LEGACY_KEY, "")
            pending = []
        sent = con.execute("SELECT COUNT(*) FROM events WHERE type='legacy20_sent'").fetchone()[0]
        B.send(chat, f"Рассылка уже создана. Отправлено: {sent}. В очереди: {len(pending)}.")
        return
    ids = legacy_ids(con)
    if args != ["запуск"] or not ids or month_closed(con):
        B.send(chat, f"Предварительно подходят: {len(ids)}. Всем подходящим один раз, 12–20 МСК. "
               "Перед отправкой проверю подписку. Просмотр текста: /priglas_anons. "
               "Запуск: /priglas_starye запуск. Отмена очереди: /priglas_starye стоп.")
        return
    created = con.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING",
                          (LEGACY_KEY, " ".join(map(str, ids)))).rowcount
    con.commit()
    if not created:
        B.send(chat, "Рассылка уже создана. Статус: /priglas_starye")
        return
    B.send(chat, f"Разовая рассылка запланирована. В очереди: {len(ids)}. /priglas_starye стоп")


def legacy_tick(con):
    value = _st_get(con, LEGACY_KEY) or ""
    pending = value.split()
    if not pending or MODE != "on" or not WINDOW_MSK[0] <= B.msk_now().tm_hour < WINDOW_MSK[1] or month_closed(con):
        return
    uid = int(pending[0])
    # Consume before network I/O. Never repeat an uncertain delivery.
    claimed = con.execute("UPDATE state SET value=? WHERE key=? AND value=?",
                          (" ".join(pending[1:]), LEGACY_KEY, value)).rowcount
    con.commit()
    if not claimed:
        return
    if uid not in legacy_ids(con) or B.member(con, uid, 0) is not True:
        return
    if uid not in legacy_ids(con):
        return
    reserved = con.execute("INSERT INTO inv_ann(user_id,status,ts) VALUES(?,'sending',?) "
                           "ON CONFLICT(user_id) DO NOTHING", (uid, _now())).rowcount
    con.commit()
    if not reserved:
        return
    B.event(con, uid, "legacy20_selected")
    try:
        _deliver_ann(con, uid)
    except B.TgError:
        _ann_mark(con, uid, "error")
        return
    B.event(con, uid, "legacy20_sent")


def start_immediate(con):
    global _con
    _con = con
    if MODE == "on":
        seed_levels(con)
    if MODE == "on" and not _st_get(con, "iv:v2"):
        _st_set(con, "iv:v2", _now())


def send_ann(con, uid):
    # Reserve before network I/O so an uncertain send cannot trigger another message.
    _ann_mark(con, uid, "sending")
    _deliver_ann(con, uid)


def _deliver_ann(con, uid):
    B.send(uid, announcement(), ann_kb())
    _ann_mark(con, uid, "sent")
    B.event(con, uid, "invite_ann")


def ann_due(con, now=None):
    now = now or _now()
    start = int(_st_get(con, "iv:v2") or now)
    return con.execute("""
        SELECT u.id, COALESCE(m.joined_at, u.sub_at,
          (SELECT min(ts) FROM events WHERE user_id=u.id AND type='subscribed')) AS joined
        FROM users u JOIN membership m ON m.user_id=u.id
        LEFT JOIN remind r ON r.user_id=u.id
        WHERE u.first_seen>=? AND m.current=1 AND m.baseline IS NOT 1 AND u.subscribed=1
          AND joined BETWEEN ? AND ? AND m.left_at IS NULL
          AND COALESCE(r.status,'') NOT IN ('optout','blocked')
          AND NOT EXISTS (SELECT 1 FROM inv_ann WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM inv_links WHERE owner=u.id)
          AND NOT EXISTS (SELECT 1 FROM inv_ban WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM sub_queue WHERE user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM events e WHERE e.user_id=u.id AND
            (e.type GLOB 'invite_*' OR (e.type='start' AND e.data GLOB 'ivpost_[1-9]*'
             AND EXISTS (SELECT 1 FROM state WHERE key='iv:post:' || substr(e.data,8)))))
        ORDER BY joined, u.id LIMIT ?""", (start, start, now-ANN_DELAY, ANN_PER_TICK*3)).fetchall()


def followup_tick(con):
    """Only new links, one daytime attempt during the day after 48 hours."""
    if MODE != "on" or not WINDOW_MSK[0] <= B.msk_now().tm_hour < WINDOW_MSK[1]:
        return
    now = _now()
    rows = con.execute("""SELECT f.user_id, l.* FROM inv_followup f JOIN inv_links l ON l.id=f.link_id
        JOIN membership m ON m.user_id=f.user_id
        LEFT JOIN remind r ON r.user_id=f.user_id
        WHERE f.status='pending' AND f.due BETWEEN ? AND ?
          AND l.active=1 AND l.owner=f.user_id AND m.current=1
          AND COALESCE(r.status,'') NOT IN ('optout','blocked')
          AND NOT EXISTS (SELECT 1 FROM inv_ban WHERE user_id=f.user_id)
          AND NOT EXISTS (SELECT 1 FROM inv_ann WHERE user_id=f.user_id AND status='no')
          AND NOT EXISTS (SELECT 1 FROM state WHERE key='pending_blocked:'||f.user_id)
          AND NOT EXISTS (SELECT 1 FROM sub_queue WHERE user_id=f.user_id)
          AND NOT EXISTS (SELECT 1 FROM inv_joins WHERE link_id=l.id AND demo=0 AND status!='self')
        ORDER BY f.due LIMIT ?""", (now-86400, now, ANN_PER_TICK)).fetchall()
    for ln in rows:
        uid = ln["user_id"]
        if uid in B.ADMIN_IDS or month_closed(con, now, ln["price"]) or B.member(con, uid, 0) is not True:
            continue
        # Reserve before sending, even if Telegram's response gets lost.
        claimed = con.execute("""UPDATE inv_followup SET status='claimed'
            WHERE user_id=? AND link_id=? AND status='pending'""", (uid, ln["id"])).rowcount
        con.commit()
        if not claimed:
            continue
        try:
            B.send(uid, "👋 <b>Кому из знакомых пригодится канал?</b>\n\n"
                   "Может, кто-то ищет смены на выходные или хочет сравнить свою ставку с другими. "
                   "Твоя ссылка и сообщение уже готовы.\n\n" + reward_hint(ln),
                   B.kb([[("📤 Пригласить друга", share_url(ln["link"]))],
                         [("ℹ️ Условия и выплаты", "iv:terms:link")],
                         [("Больше не напоминать", "iv:quiet")]]))
        except B.TgError:
            B.event(con, uid, "invite_followup_error")
        else:
            B.event(con, uid, "invite_followup_sent", str(ln["id"]))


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
        state = B.member(con, uid, 0)
        if state is None:
            continue
        if state is False:
            _ann_mark(con, uid, "nm")      # пропускаем после выхода
            continue
        if con.execute("SELECT 1 FROM sub_queue WHERE user_id=?", (uid,)).fetchone():
            continue                              # ждёт сводку вакансий — не перебиваем
        try:
            send_ann(con, uid)
            sent += 1
        except B.TgError as e:
            e = str(e)
            _ann_mark(con, uid, "blocked" if any(w in e for w in ("blocked", "deactivated", "chat not found")) else "error")


def tick(con):
    global _next, _con
    _con = con
    if MODE == "on":
        start_immediate(con)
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
    followup_tick(con)
    legacy_tick(con)


# ---------- админ ----------

ADMIN_HELP = ("🤝 <b>Позови друзей</b> (режим: {mode})\n"
              "/priglas_index ID — прислать себе индексацию с кнопкой участия\n"
              "/priglas_digest ID — прислать себе дайджест с кнопкой участия\n"
              "/priglas_digest ID обновить — заменить только кнопку текущего закреплённого дайджеста\n"
              "/priglas_stats [день | неделя] — приглашения, возвраты и выплаты\n"
              "/priglas — экран человека: условия, ссылка, счётчики\n"
              "/priglas_anons — прислать себе анонс кнопки\n"
              "/priglas_starye — проверка аудитории и разовая рассылка всем подходящим\n"
              "/priglas_demo — добавить себе 4 проверенных и 1 свежего «демо-вступившего»\n"
              "/priglas_vyplata — запустить выплату сейчас (себе, без понедельника и минимума)\n"
              "/priglas_sbros — убрать демо-данные\n"
              "/priglas_obnulit — обнулить всю статистику приглашений (ссылки, вступления, выплаты, анонсы)\n"
              "/priglas_zanovo — удалить свою ссылку и начать как новый человек (анонс → ссылка)\n"
              f"/ref Имя [цена] [потолок] — ручная ссылка, напр. мастеру «Кости»: <code>/ref Сергей {PRICE} {CAP}</code>\n"
              "/ref_limit ID N — поднять потолок человеку\n"
              "/ref_list — все ссылки с цифрами\n\n"
              "В карточке выплаты: ✅ выплачено · ❌ отклонить · 🚫 спамер — отозвать ссылку, удалить из канала "
              "приведённых и самого человека, закрыть ему кнопку. Воронка — в /stats.")

CMDS = ("/priglas_stats", "/priglas_obnulit", "/priglas_zanovo", "/priglas", "/priglas_index", "/priglas_digest", "/priglas_anons", "/priglas_starye", "/priglas_demo", "/priglas_vyplata", "/priglas_sbros",
        "/ref", "/ref_limit", "/ref_list", "/priglas_help")


def on_admin(con, chat, uid, cmd, args):
    if cmd == "/priglas_stats":
        if chat == uid and uid in B.ADMIN_IDS:
            now = _now()
            since, title, _ = B.stats_period(" ".join([cmd] + list(args)), now)
            B.send(chat, referral_report(con, since, title, now))
        return
    if cmd == "/priglas_help":
        B.send(chat, ADMIN_HELP.format(mode=MODE))
    elif cmd in ("/priglas_index", "/priglas_digest"):
        if not post_preview_allowed(uid, chat):
            return
        refresh = cmd == "/priglas_digest" and len(args) == 2 and args[1] == "обновить"
        if (len(args) != 1 and not refresh) or not re.fullmatch(r"[1-9][0-9]{0,9}", args[0]):
            B.send(chat, f"Укажи номер поста из ссылки. Например: {cmd} 123")
            return
        post_id = int(args[0])
        if refresh:
            if (MODE != "on" or _st_get(con, "digest_pin") != args[0]
                    or _st_get(con, f"iv:post:{post_id}") != "digest"):
                B.send(chat, "Проверь номер текущего закреплённого дайджеста и режим приглашений.")
                return
            ok = attach_post_button(con, post_id, DIGEST, "digest")
            B.send(chat, "Кнопка дайджеста обновлена." if ok else "Не удалось обновить кнопку дайджеста.")
            return
        label = DIGEST if cmd == "/priglas_digest" else INDEX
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
             for t in ("inv_links", "inv_joins", "inv_pay", "inv_ann")}
        B.send(chat, f"🧹 <b>Обнулить статистику приглашений?</b>\n\nСсылок {c['inv_links']} (все будут отозваны), "
                     f"вступлений {c['inv_joins']}, выплат {c['inv_pay']}, анонсов и отказов {c['inv_ann']}, "
                     "плюс воронка в /stats. Баны и отказы сохранятся. Лимит месяца начнётся с нуля. Момент запуска сохранится — "
                     "повторной рассылки старым подписчикам не будет. Вернуть нельзя.",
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
    elif cmd == "/priglas_starye":
        legacy_admin(con, chat, uid, args)

    elif cmd == "/priglas_demo":
        ln = get_link(con, uid)
        if not ln:
            B.send(chat, "Сначала получи ссылку: /priglas → «Получить свою ссылку».")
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
            B.send(chat, f"Формат: <code>/ref Сергей {PRICE} {CAP}</code> — имя, цена (по умолчанию {PRICE}), потолок ({CAP}).")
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
            _notify(int(args[0]), f"Новый лимит приглашений — {args[1]}.")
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


def link_sources(con):
    """Use exact link IDs. Restore older sources only when the histories match."""
    from collections import defaultdict
    result = {int(k[10:]): v for k,v in con.execute(
        "SELECT key,value FROM state WHERE key GLOB 'iv:source:*'") if k[10:].isdigit()}
    links, events = defaultdict(list), defaultdict(list)
    for lid, uid in con.execute("SELECT id,owner FROM inv_links WHERE owner IS NOT NULL ORDER BY id"):
        links[uid].append(lid)
    for uid, src in con.execute("SELECT user_id,data FROM events WHERE type='invite_link' ORDER BY rowid"):
        events[uid].append(src or "")
    for uid, ids in links.items():
        if len(ids) == len(events[uid]):
            for lid, src in zip(ids, events[uid]):
                result.setdefault(lid, src)
    return result


def referral_report(con, since, title, now):
    """Private aggregate report. No contacts, invite URLs, or claims about actual shares."""
    from collections import defaultdict
    day = 86400
    admins = set(B.ADMIN_IDS)
    def ratio(x, y):
        return f"{x}/{y} ({100*x/y:.1f}%)".replace(".", ",") if y else "нет наблюдений"
    links, first, owner_links = {}, {}, defaultdict(list)
    for lid, owner, created in con.execute(
            "SELECT id,owner,created FROM inv_links WHERE owner>0 AND created<=? ORDER BY created,id", (now,)):
        if owner not in admins:
            links[lid] = owner
            first.setdefault(owner, created)
            owner_links[owner].append(lid)
    cohort = {uid:ts for uid,ts in first.items() if ts>=since}
    joined, by_link = defaultdict(list), defaultdict(list)
    ok = left = waiting = repeats = 0
    for lid, ts, status in con.execute("""SELECT link_id,joined_at,status FROM inv_joins
            WHERE demo=0 AND joined_at<=? AND status IN ('wait','ok','left','repeat') ORDER BY joined_at""", (now,)):
        uid = links.get(lid)
        if not uid:
            continue
        if status == "repeat":
            repeats += ts >= since
            continue
        joined[uid].append(ts)
        by_link[lid].append(ts)
        if ts >= since:
            ok += status == "ok"
            left += status == "left"
            waiting += status == "wait"
    one = sum(bool(joined[u]) for u in cohort)
    two = sum(len(joined[u]) >= 2 for u in cohort)
    mature = [u for u,t in cohort.items() if now-t >= 48*3600]
    fast = sum(bool(joined[u]) and joined[u][0] <= first[u]+48*3600 for u in mature)
    announcements, reminders, sends, clicks = {}, {}, {}, {}
    uncertain = 0
    for uid, ts, kind, data in con.execute("""SELECT user_id,ts,type,data FROM events
            WHERE type IN ('invite_ann','invite_followup_sent','invite_progress_sent',
                           'invite_progress_click','invite_progress_uncertain')
            AND ts BETWEEN ? AND ? ORDER BY ts,rowid""", (since,now)):
        if uid in admins:
            continue
        data = str(data or "")
        if kind == "invite_ann":
            announcements.setdefault(uid, ts)
        elif kind == "invite_followup_sent":
            reminders.setdefault(uid, (ts, data))
        elif kind == "invite_progress_sent":
            tag, _, mid = data.partition(":")
            if mid:
                sends[uid,mid] = (tag,ts)
        elif kind == "invite_progress_click":
            clicks[uid,data] = ts
        else:
            uncertain += 1
    after_ann = sum(u in first and first[u] >= t for u,t in announcements.items())
    observed = after = 0
    for u,(t,raw) in reminders.items():
        if now-t < 48*3600:
            continue
        # Earlier versions did not record the ID. Avoid guessing after a link change.
        ids = [int(raw)] if raw.isdigit() else owner_links[u]
        if len(ids)!=1 or links.get(ids[0])!=u:
            continue
        observed += 1
        after += any(t < j <= t+48*3600 for j in by_link[ids[0]])
    results = []
    for tag, label in (("level","После отметки"),("verified","После проверки"),("paid","После выплаты")):
        group = {k:t for k,(kind,t) in sends.items() if kind==tag}
        hits = sum(clicks.get(k,-1)>=t for k,t in group.items())
        results.append(f"{label} — {ratio(hits,len(group))}")
    paid = [(links[lid], amount) for lid, amount in con.execute("""
        SELECT p.link_id,p.amount FROM inv_pay p WHERE p.status='paid' AND p.done_at BETWEEN ? AND ?
        AND EXISTS(SELECT 1 FROM inv_joins j WHERE j.pay_id=p.id AND j.demo=0)
        AND NOT EXISTS(SELECT 1 FROM inv_joins j WHERE j.pay_id=p.id AND j.demo=1)""", (since,now))
        if lid in links]
    lines = [f"🤝 <b>Реферальная программа · {title}</b>",
             f"После анонса получили первую ссылку — {ratio(after_ann,len(announcements))}",
             "", f"<b>Получили первую ссылку за период — {len(cohort)}</b>",
             f"Привели хотя бы одного — {ratio(one,len(cohort))}",
             f"Из них привели второго — {ratio(two,one)}",
             f"Привели первого за 48 ч — {ratio(fast,len(mature))}",
             f"Ещё не прошло 48 ч — {len(cohort)-len(mature)}",
             "", "<b>Возвраты к приглашению</b>",
             "Нажали «Пригласить ещё» или «Продолжить приглашать»",
             "Считаем одно нажатие на сообщение с кнопкой.",
             *results,
             f"Telegram не подтвердил отправку сообщений — {uncertain}",
             f"Вступление за 48 ч после напоминания — {ratio(after,observed)}",
             "Для долей за 48 ч берём только полные окна наблюдения.",
             "", "<b>Вступления за период по всем личным ссылкам</b>",
             f"Всего — {ok+left+waiting} · на проверке — {waiting}",
             f"Остались на 7 дней — {ratio(ok,ok+left)} · вышли раньше — {left}",
             f"Не засчитано повторных вступлений — {repeats}",
             f"Выплаты за период — {_rub(sum(a for _,a in paid))} · получателей — {len(set(u for u,_ in paid))}",
             "", "Нажатие не подтверждает отправку другу."]
    return "\n".join(lines)


def stats_line(con, since=0):
    from collections import Counter, defaultdict
    admins = set(B.ADMIN_IDS)
    users = defaultdict(set)
    sources = link_sources(con)
    posts = Counter()
    types = {r["key"][8:]:r["value"] for r in con.execute("SELECT * FROM state WHERE key LIKE 'iv:post:%'")}
    def origin(src):
        if src.startswith("post"):
            return types.get(src[4:], "post")
        return src or "unknown"
    for uid, kind, src in con.execute("SELECT user_id,type,data FROM events WHERE type GLOB 'invite_*' AND ts>=? ORDER BY rowid", (since,)):
        if uid in admins:
            continue
        src = src or ""
        users[kind].add(uid)
        if kind == "invite_post_seen":
            users["view:"+types.get(src,"post")].add(uid)
        if kind == "invite_open":
            users["view:"+(src or "menu")].add(uid)
        if kind == "invite_link":
            users["source:"+origin(src)].add(uid)
            if src.startswith("post"):
                posts[src[4:]] += 1
    links = {r["id"]:r for r in con.execute("SELECT * FROM inv_links WHERE owner IS NOT NULL")
             if r["owner"] not in admins}
    participants = {l["owner"] for l in links.values() if l["created"] >= since}
    active, status, amounts, by_source = Counter(), Counter(), Counter(), Counter()
    due = 0
    referrals = Counter()
    for r in con.execute("""SELECT j.*, p.status AS payment FROM inv_joins j
                            LEFT JOIN inv_pay p ON p.id=j.pay_id WHERE j.demo=0"""):

        ln = links.get(r["link_id"])
        if not ln:
            continue
        key = r["status"]
        if key == "ok" and r["payment"] in (None,"ask","wait"):
            due += r["reward"]
        if r["joined_at"] < since:
            continue
        status[key] += 1
        if key in ("wait","left","ok"):
            active[ln["owner"]] += 1
            src = sources.get(ln["id"], "")
            by_source[origin(src)] += 1
            if src.startswith("post"):
                referrals[src[4:]] += 1
        amounts[key] += r["reward"]
    paid = sum(r["amount"] for r in con.execute("SELECT * FROM inv_pay WHERE status='paid' AND done_at>=?", (since,))
               if r["link_id"] in links)
    n = lambda key: len(users[key])
    total = sum(active.values())
    checked = status["ok"]+status["left"]
    retention = f"{100*status['ok']/checked:.1f}%" if checked else "—"
    lines = ["\n🤝 <b>Позови друга</b>",
             f"Анонс — {n('invite_ann')} · участие из анонса — {n('source:ann')} · отказы — {n('invite_ann_no')}",
             f"Нажали «Получить свою ссылку» — {n('invite_attempt')} · условия — {n('invite_terms')} · прежнее «Подробнее» — {n('invite_ann_more')}",
             f"Напоминание через 48 ч · отправлено — {n('invite_followup_sent')} · отключили — {n('invite_followup_off')}",
             f"Из публикаций — {n('invite_post_seen')} уникальных",
             "Открыли / создали ссылку / привели"]
    for key,label in (("digest","Дайджест"),("index","Индексация"),("post","Другие посты"),("1","Старые посты"),
                      ("menu","Меню"),("salary","Зарплата"),("jobs","Подбор")):
        lines.append(f"• {label} — {n('view:'+key)} / {n('source:'+key)} / {by_source[key]}")
    lines.append(f"Из анонса привели — {by_source['ann']} · без источника — {by_source['unknown']}")
    if referrals:
        lines.append("Вступления по постам · топ-5 " + " · ".join(f"№{k} — {v}" for k,v in referrals.most_common(5)))
    if posts:
        lines.append("Участники по постам · топ-5 " + " · ".join(f"№{k} — {v}" for k,v in posts.most_common(5)))
    lines += [f"Новые участники — {len(participants)} · создано ссылок — {sum(l['created']>=since for l in links.values())}",
              f"Привели 1+ — {len(active)} · 3+ — {sum(v>=3 for v in active.values())} · 5+ — {sum(v>=5 for v in active.values())}",
              f"Вступили — {total} · в среднем на активного — {total/max(1,len(active)):.1f}",
              f"Проверка 7 дней · ждут — {status['wait']} · остались — {status['ok']} · вышли — {status['left']} · {retention}",
              f"По вступлениям · начислено {_rub(amounts['ok'])} · на проверке {_rub(amounts['wait'])}",
              f"Выплачено за период — {_rub(paid)} · к выплате сейчас — {_rub(due)}",
              f"Общий лимит месяца — {month_used(con)} из {MONTH_CAP}"]
    bans = con.execute("SELECT COUNT(*), COALESCE(SUM(removed),0) FROM inv_ban WHERE ts>=?", (since,)).fetchone()
    if bans[0]:
        lines.append(f"Забанено: {bans[0]} · удалено из канала: {bans[1]}")
    return "\n".join(lines)
