"""Анкеты соискателей для чата @delaijobchat.

Соискатель заполняет анкету в личке с ботом, бот публикует её в чат БЕЗ контактов.
Под анкетой кнопка «📩 Связаться»: работодатель открывает бота, пишет название заведения
и сразу получает контакт, а кандидату приходит уведомление.

Режим задаётся в /etc/ddbot.env:
  ANKETA_MODE=test — анкеты доступны только ADMIN_IDS и TESTER_IDS, «публикация» уходит админам в личку;
  ANKETA_MODE=on   — для всех, публикация в ANKETA_CHAT;
  пусто            — выключено.
"""
import html
import json
import os
import re
import time

B = None   # модуль bot.py, задаётся в init()

MODE = os.environ.get("ANKETA_MODE", "").strip().lower()
CHAT = os.environ.get("ANKETA_CHAT", "@delaijobchat")
CONSENT_URL = os.environ.get("ANKETA_CONSENT_URL", "https://job.24delaidelo.ru/soglasie-anketa.html")
CONSENT_VERSION = "2026-11-16"
CONTACT_DAILY_MAX = 5          # запросов «Связаться» в день на одного работодателя

LINK_RE = re.compile(r"@\w{3,}|t\.me/|https?://|www\.|\+?\d[\d\s\-()]{8,}\d", re.I)
NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё\- ]{2,30}$")


SCHEMA = """
CREATE TABLE IF NOT EXISTS anketa(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, data TEXT, created INTEGER,
  chat_id TEXT, message_id INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS anketa_req(
  ts INTEGER, anketa_id INTEGER, requester INTEGER, venue TEXT);
CREATE TABLE IF NOT EXISTS anketa_attempt(
  user_id INTEGER PRIMARY KEY, anketa_id INTEGER NOT NULL, target TEXT, status TEXT NOT NULL, ts INTEGER);
CREATE TABLE IF NOT EXISTS anketa_cleanup(
  chat_id TEXT, message_id INTEGER, next_try INTEGER, PRIMARY KEY(chat_id,message_id));
CREATE TABLE IF NOT EXISTS anketa_notify_pending(anketa_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS anketa_unknown_cleanup(anketa_id INTEGER PRIMARY KEY,target TEXT);

"""


def init(bot_module):
    global B
    B = bot_module


def enabled():
    return MODE in ("test", "on")


def allowed(uid):
    if MODE == "on":
        return True
    return MODE == "test" and (uid in B.ADMIN_IDS or uid in B.TESTER_IDS)


def test_mode():
    return MODE == "test"


# ---------- состояние ----------

def st_get(con, key):
    r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    try:
        return json.loads(r["value"]) if r else {}
    except ValueError:
        return {}


def st_set(con, key, d):
    if d is None:
        con.execute("DELETE FROM state WHERE key=?", (key,))
    else:
        con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(d, ensure_ascii=False)))
    con.commit()


def waiting(con, uid):
    """Ждём ли от человека текст/фото/контакт для анкеты или для запроса контакта."""
    return bool(st_get(con, f"an:{uid}").get("wait") or st_get(con, f"ac:{uid}").get("wait")
                or st_get(con, f"ae:{uid}").get("wait"))


# ---------- тексты ----------

PROF_KEYS = [k for k in ("kalyan", "bar", "barista", "waiter", "cook", "hostess", "staff")]
SALARY = [0, 3000, 4000, 5000, 6000, 7000]
SCHED = [("Сменный 2/2, 3/3", "shift"), ("Пятидневка 5/2", "52"), ("Подработка, пара смен", "part"), ("Любой", "any")]
SCHED_NAMES = {k: n for n, k in SCHED}

INTRO = (
    "📝 <b>Анкета соискателя</b>\n\n"
    "Пара минут — и анкета появится в чате @delaijobchat, где её смотрят заведения.\n\n"
    "🔒 <b>Твои контакты в чате не видны.</b> Под анкетой будет кнопка «Связаться»: заведение получит "
    "твой контакт только через бота, а тебе сразу придёт уведомление, кто интересуется.\n\n"
    "Анкету можно поправить или удалить в любой момент: /anketa\n\n"
    "Чтобы продолжить, нужно согласие на обработку персональных данных: "
    "<a href=\"{url}\">текст согласия</a>. Коротко: храним анкету на своём сервере в России, публикуем в чате "
    "без имени и контактов, контакт передаём только заведениям, которые нажали «Связаться». "
    "Удалить всё — одной кнопкой."
)
ASK_NAME = "👤 Как тебя зовут? Только имя — его увидит лишь заведение, которое захочет связаться."
ASK_PROF = "Кем хочешь работать?"
ASK_EXP = "🧑‍🍳 Какой у тебя опыт?"
ASK_PLACE = "📍 Где удобно работать?"
ASK_CITY = "🏙 Напиши город, например: <b>Химки</b>"
ASK_SAL = "💰 Сколько хочешь за смену (минимум)?"
ASK_SCHED = "🕒 Какой график нужен?"
ASK_ABOUT = ("💬 Пара слов о себе: где работал, что умеешь. До 300 знаков.\n\n"
             "<i>Без телефонов, ников и ссылок — контакты передаём только через кнопку «Связаться».</i>")
ASK_PHOTO = ("📸 Можешь прислать одно фото <b>своих работ</b> — латте-арт, коктейль, кальян, подача блюда. "
             "Не селфи: анкета публичная.")
ASK_CONTACT = "📞 Как заведению с тобой связаться?"


OTHER_EMOJI = "✨"


def prof_name(k, d=None):
    if k == "other":
        return f"{OTHER_EMOJI} {(d or {}).get('prof_text') or 'Другое'}"
    p = B.T.PROFESSIONS.get(k, {})
    return f"{p.get('emoji', '')} {p.get('name', k)}".strip()


def place_name(d):
    pl = d.get("place")
    return {"msk": "Москва", "any": "Москва и МО"}.get(pl, pl or "Москва и МО")


def public_text(d, test=False):
    p = B.T.PROFESSIONS.get(d.get("prof"), {})
    lines = []
    if test:
        lines += ["🧪 <i>Тест: так анкета будет выглядеть в чате @delaijobchat</i>", ""]
    lines.append(f"📝 <b>Анкета · {html.escape(prof_name(d.get('prof'), d))}</b>")
    lines.append("")
    lines.append(f"🧑‍🍳 Опыт: {html.escape(B.T.EXPERIENCE.get(d.get('exp'), '—'))}")
    lines.append(f"📍 {html.escape(place_name(d))}")
    sal = d.get("salary") or 0
    lines.append(f"💰 {'от ' + B.PB.money(sal) + ' ₽ за смену' if sal else 'ставка — договоримся'}")
    sched = d.get("sched")
    lines.append(f"🕒 {html.escape('Любой график' if sched in (None, 'any') else SCHED_NAMES.get(sched, 'Любой график'))}")
    if d.get("about"):
        lines += ["", f"💬 {html.escape(d['about'])}"]
    tag = p.get("tag", "") if d.get("prof") != "other" else "#другое"
    lines += ["", f"#анкета {tag}".strip()]
    return "\n".join(lines)


def contact_str(d):
    # телефон есть только если соискатель сам выбрал «Оставить номер» — тогда отдаём его, а не ник
    if d.get("phone"):
        return html.escape(d["phone"])
    if d.get("username"):
        return f"@{d['username']}"
    return f"<a href=\"tg://user?id={d.get('uid')}\">написать в Telegram</a>"


# ---------- клавиатуры ----------

def kb_prof():
    rows = []
    for i in range(0, len(PROF_KEYS), 2):
        rows.append([(prof_name(k), f"an:p:{k}") for k in PROF_KEYS[i:i + 2]])
    rows.append([(f"{OTHER_EMOJI} Другое", "an:p:other")])
    rows.append([("Отменить заполнение", "an:cancel")])
    return B.kb(rows)


def kb_exp():
    return B.kb([[(n, f"an:e:{k}")] for k, n in B.T.EXPERIENCE.items()])


def kb_place():
    return B.kb([[("Москва", "an:w:msk"), ("Подмосковье", "an:w:mo")], [("Не важно", "an:w:any")]])


def kb_sal():
    return B.kb([[(f"от {B.PB.money(v)} ₽" if v else "Договоримся", f"an:s:{v}") for v in SALARY[i:i + 2]]
                 for i in range(0, len(SALARY), 2)])


def kb_sched():
    return B.kb([[(n, f"an:g:{k}")] for n, k in SCHED])


def kb_skip(step):
    return B.kb([[("Пропустить ➡️", f"an:skip:{step}")]])


def kb_contact(username):
    rows = []
    if username:
        rows.append([(f"💬 Пусть пишут в Telegram (@{username})", "an:c:tg")])
    rows.append([("📱 Оставить номер телефона", "an:c:phone")])
    return B.kb(rows)


def kb_preview():
    return B.kb([[("✅ Опубликовать", "an:pub")], [("✏️ Заполнить заново", "an:restart"), ("Отмена", "an:cancel")],
                 [("⬅️ К выбору контакта", "an:contact")]])


def kb_mine(back=None):
    return B.kb([[("✏️ Изменить (заполнить заново)", "an:restart")], [("🗑 Удалить анкету и данные", "an:del")],
                 B.nav_row(back)])


# ---------- соискатель ----------

def start(con, uid, chat_id, mid=None, *, graduate=None, back=None):
    if not allowed(uid):
        B.edit(chat_id, mid, "📝 Анкеты скоро появятся. Пока можно посмотреть вакансии 👇", B.professions_kb(uid))
        return
    draft = st_get(con, f"an:{uid}")
    if draft.get("_paused") and draft.get("consent"):
        draft["_mid"] = mid
        draft.pop("_paused")
        form_screen(uid, chat_id, draft, draft["_screen"])
        st_set(con, f"an:{uid}", draft)
        return
    mine = my_anketa(con, uid)
    if mine:
        d = json.loads(mine["data"])
        B.edit(chat_id, mid, "📝 <b>Твоя анкета</b> — так её видят в чате:\n\n" + public_text(d) +
               "\n\n✏️ Чтобы изменить, заполни заново: старая анкета заменится новой.", kb_mine(back))
        return
    if graduate:
        return B.edit(chat_id,mid,INTRO.format(url=CONSENT_URL),
            B.kb([[("✅ Согласен, заполнить анкету",f"gr:{graduate}:consent")],
                  [("← Назад",f"gr:{graduate}:profile")]]))
    st_set(con, f"an:{uid}", {})
    B.edit(chat_id, mid, INTRO.format(url=CONSENT_URL),
           B.kb([[("✅ Согласен, заполнить анкету", "an:ok")], B.nav_row(back)]))
    B.event(con, uid, "anketa_open")


def my_anketa(con, uid):
    return con.execute("SELECT * FROM anketa WHERE user_id=? AND active=1 ORDER BY id DESC LIMIT 1",
                       (uid,)).fetchone()


def dismiss_phone_keyboard(chat,text):
    sent=B.tg("sendMessage",chat_id=chat,text=text,reply_markup={"remove_keyboard":True})
    if isinstance(sent,dict) and sent.get("message_id"):
        B.remove_prompt(chat,sent["message_id"])


def pause_form(con, uid, chat, mid):
    if chat != uid:
        return
    emp = st_get(con, f"ae:{uid}")
    if emp.get("wait") == "city":
        emp.pop("wait")
        st_set(con, f"ae:{uid}", emp)
    d = st_get(con, f"an:{uid}")
    if d.get("_screen") and d.get("consent") and d.get("_mid") == mid:
        if d.pop("wait", None) == "phone":
            dismiss_phone_keyboard(chat,"Ввод номера отменён.")
        d["_paused"] = True
        st_set(con, f"an:{uid}", d)


FORM_ORDER = ("name", "profession", "prof", "experience", "place", "city",
              "salary", "schedule", "about", "photo", "contact")


def form_back(d):
    steps = list(FORM_ORDER)
    if d.get("_school_form"):
        steps = ["name"] + steps[4:]
    elif d.get("prof") != "other":
        steps.remove("prof")
    if d.get("place") in ("msk", "any", None) and d["_screen"] != "city":
        steps.remove("city")
    i = steps.index(d["_screen"])
    return steps[i-1] if i else None


def form_screen(uid, chat, d, step):
    fields = {
        "name": (ASK_NAME, None), "profession": (ASK_PROF, kb_prof),
        "prof": ("✍️ Напиши, кем хочешь работать, например: <b>сушист</b>, <b>кассир</b>, <b>мойщик посуды</b>", None),
        "experience": (ASK_EXP, kb_exp), "place": (ASK_PLACE, kb_place),
        "city": (ASK_CITY, None), "salary": (ASK_SAL, kb_sal),
        "schedule": (ASK_SCHED, kb_sched), "about": (ASK_ABOUT, lambda: kb_skip("about")),
        "photo": (ASK_PHOTO, lambda: kb_skip("photo")),
        "contact": (ASK_CONTACT, lambda: kb_contact(d.get("username"))),
    }
    text, keyboard = fields[step]
    d["_screen"] = step
    d.pop("wait", None)
    if step in ("name", "prof", "city", "about", "photo"):
        d["wait"] = step
    _question(uid, chat, d, text, keyboard() if keyboard else None)


def _question(uid, chat, draft, text, markup=None):
    if draft.get("consent") and draft.get("_screen"):
        back = form_back(draft)
        rows = list((markup or {}).get("inline_keyboard", []))
        if not any(x.get("callback_data") == "an:cancel" for row in rows for x in row):
            rows += B.kb([[("Отменить заполнение", "an:cancel")]])["inline_keyboard"]
        rows += B.kb([B.nav_row("an:back" if back else None)])["inline_keyboard"]
        markup = {"inline_keyboard": rows}
    elif not draft.get("consent") and draft.get("wait") == "city" and draft.get("prof"):
        markup = B.kb([B.nav_row("ae:p:" + draft["prof"])])
    mid = draft.get("_mid") if chat == uid else None
    sent = B.edit(chat, mid, text, markup, strict=True)
    if chat == uid and isinstance(sent, dict) and sent.get("message_id"):
        draft["_mid"] = sent["message_id"]


def callback(con, cq, uid, chat_id, mid, data):
    if data.startswith("an:req:"):
        return
    d = st_get(con, f"an:{uid}")
    parts = data.split(":", 2)
    step = parts[1] if len(parts) > 1 else ""
    val = parts[2] if len(parts) > 2 else ""
    user = cq.get("from", {})
    if d.get("_screen") and step not in ("fs", "pb", "del") and (
            d.get("_mid") != mid or d.get("_paused") or step in ("ok", "restart", "pub")):
        return
    if step == "contact":
        if d.get("consent") and d.get("prof") and not d.get("_screen") and d.get("_mid") == mid:
            form_screen(uid, chat_id, d, "contact")
            st_set(con, f"an:{uid}", d)
        return
    if step == "back":
        if not d.get("_screen"):
            return
        prev = form_back(d)
        if d.get("wait") == "phone":
            dismiss_phone_keyboard(chat_id,"Ввод номера отменён.")
            prev = "contact"
        if prev:
            form_screen(uid, chat_id, d, prev)
            st_set(con, f"an:{uid}", d)
        return
    if step == "cancel":
        # Older introduction messages used the same callback as the draft.
        markup = (cq.get("message") or {}).get("reply_markup") or {}
        intro = any(item.get("callback_data") == "an:ok"
                    for row in markup.get("inline_keyboard", []) for item in row)
        if intro or not d.get("consent"):
            B.edit(chat_id, mid, B.welcome(con, uid), B.home_kb(con, uid))
            return
        if d.get("wait") == "phone":
            dismiss_phone_keyboard(chat_id,"Ввод номера отменён.")
        st_set(con, f"an:{uid}", None)
        text = ("Изменения отменены. Опубликованная анкета осталась без изменений."
                if my_anketa(con, uid) else "Заполнение отменено. Анкета не сохранена.")
        B.edit(chat_id, mid, text,
               B.kb([[("🏠 В меню", "home:start")]]))
        return
    if step in ("ok", "restart"):
        d = {"consent": int(time.time()), "consent_v": CONSENT_VERSION, "uid": uid,
             "username": user.get("username"), "wait": "name", "_mid": mid}
        if step == "ok":
            B.event(con, uid, "anketa_consent", CONSENT_VERSION)
        form_screen(uid, chat_id, d, "name")
        st_set(con, f"an:{uid}", d)
        return
    if step == "fs":
        followup_subscribe(con, uid, chat_id, mid)
        return
    if step == "pb":
        podbor_from_anketa(con, uid, chat_id)
        return
    if step == "del":
        removed=delete_all(con,uid)
        B.edit(chat_id,mid,"🗑 Анкета удалена из чата, данные стёрты. Заполнить снова — /anketa" if removed else
               "🗑 Данные анкеты стёрты. Удаление публикации из чата ещё проверяется. Заполнить снова — /anketa")
        return
    if not d.get("consent"):
        B.edit(chat_id, mid, "Давай начнём сначала: /anketa")
        return
    if d.get("_paused"):
        return
    d["_mid"] = mid
    if step == "p" and val in PROF_KEYS:
        d["prof"] = val
        d.pop("prof_text", None)
        form_screen(uid, chat_id, d, "experience")
    elif step == "p" and val == "other":
        d["prof"] = "other"
        d["wait"] = "prof"
        form_screen(uid, chat_id, d, "prof")
    elif step == "e" and val in B.T.EXPERIENCE:
        d["exp"] = val
        form_screen(uid, chat_id, d, "place")
    elif step == "w":
        if val == "mo":
            d["wait"] = "city"
            form_screen(uid, chat_id, d, "city")
        else:
            d["place"] = val
            form_screen(uid, chat_id, d, "salary")
    elif step == "s" and val.isdigit():
        d["salary"] = int(val)
        form_screen(uid, chat_id, d, "schedule")
    elif step == "g" and val in SCHED_NAMES:
        d["sched"] = val
        d["wait"] = "about"
        form_screen(uid, chat_id, d, "about")
    elif step == "skip" and val == "about":
        d.pop("about", None)
        d["wait"] = "photo"
        form_screen(uid, chat_id, d, "photo")
    elif step == "skip" and val == "photo":
        d.pop("photo", None)
        d.pop("wait", None)
        form_screen(uid, chat_id, d, "contact")
    elif step == "c" and val == "tg" and d.get("username"):
        d.pop("phone", None)
        d.pop("wait", None)
        preview(con, uid, chat_id, d)
    elif step == "c" and val == "phone":
        d["wait"] = "phone"
        B.tg("sendMessage", chat_id=chat_id, text="Нажми кнопку внизу, чтобы отправить номер 👇",
             reply_markup={"keyboard": [[{"text": "📱 Отправить номер", "request_contact": True}]],
                           "resize_keyboard": True, "one_time_keyboard": True})
    elif step == "pub" and d.get("prof"):
        publish(con, uid, chat_id, d)
        d = None
    if d is not None:
        st_set(con, f"an:{uid}", d)


def on_message(con, msg):
    """Текст, фото или контакт, пока идёт анкета или запрос контакта. True — сообщение обработано."""
    uid = msg["from"]["id"]
    chat = msg["chat"]["id"]
    if st_get(con, f"ac:{uid}").get("wait"):
        return req_message(con, msg)
    if st_get(con, f"ae:{uid}").get("wait") == "city":
        return emp_city(con, msg)
    d = st_get(con, f"an:{uid}")
    w = d.get("wait")
    if not w:
        return False
    text = (msg.get("text") or "").strip()
    def revisit(step):
        form_screen(uid, chat, d, step)
        st_set(con, f"an:{uid}", d)

    def ask(text, markup=None):
        _question(uid, chat, d, text, markup)
        st_set(con, f"an:{uid}", d)

    if w == "name":
        if not NAME_RE.match(text):
            ask("Напиши просто имя буквами, например: <b>Аня</b>")
            return True
        d["name"] = text.title()
        d.pop("wait", None)
        if (d.pop("_graduate", False) or d.get("_school_form")) and d.get("prof") in PROF_KEYS and d.get("exp") in B.T.EXPERIENCE:
            d["_school_form"] = True
            revisit("place")
        else:
            revisit("profession")
    elif w == "prof":
        if not (2 <= len(text) <= 30) or LINK_RE.search(text) or not re.search(r"[A-Za-zА-Яа-яЁё]", text):
            ask("Напиши профессию коротко, до 30 знаков, например: <b>сушист</b>")
            return True
        d["prof_text"] = text[:1].upper() + text[1:]
        d.pop("wait", None)
        revisit("experience")
    elif w == "city":
        city = B.PB.canon_city(text)
        if not city:
            ask("Не нашёл такой город в МО 🙈 Напиши как на карте, например: Красногорск")
            return True
        d["place"] = "msk" if city == B.PB.MOSCOW else city
        d.pop("wait", None)
        revisit("salary")
    elif w == "about":
        if not text:
            ask("Напиши текстом или нажми «Пропустить».", kb_skip("about"))
            return True
        if LINK_RE.search(text):
            ask("Убери, пожалуйста, телефоны, ники и ссылки — контакты передаём только через "
                         "кнопку «Связаться». Напиши ещё раз:", kb_skip("about"))
            return True
        d["about"] = text[:300]
        d["wait"] = "photo"
        revisit("photo")
    elif w == "photo":
        if not msg.get("photo"):
            ask("Пришли одно фото или нажми «Пропустить».", kb_skip("photo"))
            return True
        d["photo"] = msg["photo"][-1]["file_id"]
        d.pop("wait", None)
        revisit("contact")
    elif w == "phone":
        c = msg.get("contact")
        if not c or c.get("user_id") != uid:
            B.send(chat, "Нажми кнопку «📱 Отправить номер» внизу — так номер придёт точно твой.")
            return True
        d["phone"] = "+" + c["phone_number"].lstrip("+")
        d.pop("wait", None)
        dismiss_phone_keyboard(chat,"✅ Номер получил.")
        preview(con, uid, chat, d)
        st_set(con, f"an:{uid}", d)
    return True


def preview(con, uid, chat_id, d):
    d.pop("_screen", None)
    txt = ("👀 <b>Проверь анкету.</b> Так её увидят в чате — без имени и контактов:\n\n"
           + public_text(d) + "\n\n"
           + f"🔒 Видно только заведению после «Связаться»: {html.escape(d.get('name', ''))}, "
           + (f"@{d['username']}" if not d.get("phone") and d.get("username") else html.escape(d.get("phone") or "")))
    if d.get("photo"):
        B.tg("sendPhoto", chat_id=chat_id, photo=d["photo"], caption="📸 Фото к анкете")
    if d.get("photo") or d.get("phone"):
        sent = B.send(chat_id, txt, kb_preview())
        if isinstance(sent, dict) and sent.get("message_id"):
            d["_mid"] = sent["message_id"]
    else:
        _question(uid, chat_id, d, txt, kb_preview())
    if not my_anketa(con, uid):
        B.event(con, uid, "anketa_preview")


def contact_button(aid):
    return B.kb([[("📩 Связаться", f"https://t.me/{B.BOT_USERNAME}?start=c_{aid}")]])


def post(target, d, aid, test, *, pilot_markup=None):
    """Анкета в чат — без звука, чтобы не будить участников."""
    if pilot_markup is not None and (not test or target not in B.ADMIN_IDS or aid is not None):
        raise ValueError("Private pilot only")
    text = public_text(d, test=test)
    if d.get("photo"):
        return B.tg("sendPhoto", chat_id=target, photo=d["photo"], caption=text, parse_mode="HTML",
                    reply_markup=pilot_markup or contact_button(aid), disable_notification=True)
    return B.tg("sendMessage", chat_id=target, text=text, parse_mode="HTML", disable_web_page_preview=True,
                reply_markup=pilot_markup or contact_button(aid), disable_notification=True)


def recover_publications(con):
    # A restart during a Telegram send cannot prove whether it succeeded.
    con.execute("UPDATE anketa_attempt SET status='uncertain' WHERE status='sending'")
    con.commit()


def queue_cleanup(con, row):
    if row["chat_id"] and row["message_id"]:
        con.execute("INSERT OR IGNORE INTO anketa_cleanup VALUES(?,?,?)",
                    (str(row["chat_id"]),row["message_id"],int(time.time())))


def cleanup_tick(con):
    now=int(time.time())
    for row in con.execute("SELECT * FROM anketa_cleanup WHERE next_try<=? LIMIT 10",(now,)).fetchall():
        try:
            B.tg("deleteMessage",chat_id=row["chat_id"],message_id=row["message_id"])
        except B.TgError as e:
            # A previous deletion may have succeeded despite a lost response.
            if "message to delete not found" not in str(e).lower() and "message not found" not in str(e).lower():
                B.log.warning("anketa cleanup %s/%s: %s",row["chat_id"],row["message_id"],e)
                con.execute("UPDATE anketa_cleanup SET next_try=? WHERE chat_id=? AND message_id=?",
                            (now+600,row["chat_id"],row["message_id"]))
                con.commit()
                continue
        con.execute("DELETE FROM anketa_cleanup WHERE chat_id=? AND message_id=?",(row["chat_id"],row["message_id"]))
        con.commit()


def unpublish(con, row):
    queue_cleanup(con,row)
    con.commit()
    cleanup_tick(con)


def activate_publication(con,uid,aid,target,mid):
    # Only after Telegram has confirmed the new post, atomically switch the
    # active profile and persist removal of the previous public message.
    old_profiles = con.execute("SELECT * FROM anketa WHERE user_id=? AND active=1 AND id!=?",(uid,aid)).fetchall()
    for old in old_profiles:
        queue_cleanup(con,old)
        con.execute("UPDATE anketa SET active=0 WHERE id=?",(old["id"],))
    con.execute("UPDATE anketa SET active=1,chat_id=?,message_id=? WHERE id=? AND user_id=?",
                (str(target),mid,aid,uid))
    con.execute("DELETE FROM anketa_attempt WHERE user_id=?",(uid,))
    con.execute("DELETE FROM state WHERE key=?",(f"an:{uid}",))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"anketa_pub",str(aid)))
    if not old_profiles:
        con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"anketa_created",str(aid)))
    con.execute("INSERT OR IGNORE INTO anketa_notify_pending VALUES(?)",(aid,))
    con.commit()
    cleanup_tick(con)


def notify_published(con, aid):
    emp_notify(con,aid)
    con.execute("DELETE FROM anketa_notify_pending WHERE anketa_id=?",(aid,))
    con.commit()


def publish(con, uid, chat_id, d, *, max_user=False):
    if max_user and (uid >= 0 or MODE != "on" or d.get("platform") != "max"):
        return False
    pending=con.execute("SELECT * FROM anketa_attempt WHERE user_id=?",(uid,)).fetchone()
    if pending:
        if not max_user: B.send(chat_id,"⚠️ Не удалось подтвердить отправку предыдущей анкеты. Данные сохранены, администратор проверит публикацию.")
        return False
    # The draft remains available if publication is rejected.
    d = {k:v for k,v in d.items() if k not in ("wait", "_mid", "_school_form", "_screen", "_paused")}
    st_set(con,f"an:{uid}",d)
    cur=con.execute("INSERT INTO anketa(user_id,data,created,active) VALUES(?,?,?,0)",
                    (uid,json.dumps(d,ensure_ascii=False),int(time.time())))
    aid=cur.lastrowid
    targets=list(B.ADMIN_IDS) if test_mode() else [CHAT]
    con.execute("INSERT INTO anketa_attempt VALUES(?,?,?,'sending',?)",
                (uid,aid,str(targets[0]) if targets else None,int(time.time())))
    con.commit()
    first=None
    uncertain=False
    for t in targets:
        # Keep the destination known in case of a process crash.
        con.execute("UPDATE anketa_attempt SET target=? WHERE user_id=?",(str(t),uid))
        con.commit()
        try:
            m=post(t,d,aid,test_mode())
            if not isinstance(m,dict) or not m.get("message_id"):
                raise B.TgUncertain("anketa publication: missing message id")
            first=first or (t,m["message_id"])
        except B.TgUncertain as e:
            uncertain=True
            B.log.warning("anketa publication uncertain id=%s: %s",aid,e)
            if not first:
                break
        except B.TgError as e:
            B.log.warning("anketa publish to %s: %s",t,e)
    if not first:
        if uncertain:
            con.execute("UPDATE anketa_attempt SET status='uncertain' WHERE user_id=?",(uid,))
            con.commit()
            for admin in B.ADMIN_IDS:
                try:
                    B.send(admin,f"⚠️ Не подтверждена публикация анкеты №{aid}. Проверь чат: если пост есть, /anketa_recover {aid} НОМЕР_ПОСТА; если его нет, /anketa_recover {aid} not_sent.")
                except B.TgError:
                    pass
            if not max_user: B.send(chat_id,"⚠️ Не удалось подтвердить публикацию. Анкета сохранена; прежняя анкета остаётся активной. Администратор проверит, чтобы не создать дубль.")
        else:
            con.execute("DELETE FROM anketa_attempt WHERE user_id=?",(uid,))
            con.execute("DELETE FROM anketa WHERE id=? AND active=0",(aid,))
            con.commit()
            if not max_user: B.send(chat_id,"⚠️ Анкету пока не удалось опубликовать. Данные сохранены — попробуй ещё раз.",kb_preview())
        return False
    activate_publication(con,uid,aid,first[0],first[1])
    try:
        notify_published(con,aid)
    except Exception:
        B.log.exception("emp_notify %s", aid)
    if max_user:
        for admin in B.ADMIN_IDS:
            try:
                B.send(admin,f"📝 MAX · опубликована анкета №{aid}")
            except B.TgError:
                pass
        return True
    where = "тебе в личку (тестовый режим)" if test_mode() else "в чате @delaijobchat"
    try:   # не в канале — зовём: человек только что сказал, что ищет работу (ссылка «Бот приманки» — подписка учтётся)
        in_channel = B.member(con, uid, 0)
    except Exception:
        in_channel = True
    ch_txt = "" if in_channel else "📢 Пока ждёшь ответа — смотри свежие вакансии в канале, новые каждый день.\n\n"
    ch_btn = [] if in_channel else [[("📢 Вакансии в канале", B.CHANNEL_INVITE)]]
    try:
        B.send(chat_id, f"✅ <b>Анкета опубликована</b> {where}.\n\n"
                    "Когда заведение нажмёт «Связаться», я сразу сообщу, кто интересуется.\n\n"
                    f"{ch_txt}"
                    "Изменить или удалить — кнопка «📝 Моя анкета» ниже или команда /anketa",
               B.kb(ch_btn + [[("📝 Моя анкета", "an:start")]] + ([[ANKETA_PODBOR_BTN()]] if B.podbor_allowed(uid) else [])))
    except B.TgError as e:
        B.log.warning("anketa confirmation %s: %s",aid,e)
    try:
        fresh_after_publish(con, uid, chat_id, d, aid)
    except Exception:
        B.log.exception("fresh_after_publish %s", aid)
    if not test_mode():
        for a in B.ADMIN_IDS:
            try:
                B.send(a, f"📝 Новая анкета №{aid}: {html.escape(prof_name(d.get('prof'), d))}, "
                          f"{html.escape(place_name(d))} · {html.escape(d.get('name', ''))} {contact_str(d)}")
            except B.TgError:
                pass


def applicant_notice(uid, text, markup=None):
    if uid < 0:
        import max_dialogs
        return max_dialogs.notify(uid, text)
    return B.send(uid,text,markup or B.kb([[("🏠 В меню","bottom:menu")]]))


def recover_admin(con,chat,args):
    if len(args)!=2 or not args[0].isdigit() or not ((args[1].isdigit() and int(args[1])>0) or args[1]=="not_sent"):
        rows=con.execute("SELECT anketa_id,target FROM anketa_attempt WHERE status='uncertain' UNION SELECT anketa_id,target FROM anketa_unknown_cleanup").fetchall()
        B.send(chat,"Анкеты с неподтверждённой публикацией: "+(", ".join(str(r["anketa_id"]) for r in rows) or "нет")+
               "\nПосле проверки чата: /anketa_recover НОМЕР_АНКЕТЫ НОМЕР_ПОСТА или /anketa_recover НОМЕР_АНКЕТЫ not_sent")
        return
    aid=int(args[0])
    r=con.execute("SELECT ap.*,a.data FROM anketa_attempt ap JOIN anketa a ON a.id=ap.anketa_id WHERE ap.anketa_id=? AND ap.status='uncertain'",(aid,)).fetchone()
    if not r:
        orphan=con.execute("SELECT * FROM anketa_unknown_cleanup WHERE anketa_id=?",(aid,)).fetchone()
        if orphan:
            if args[1]!="not_sent":
                queue_cleanup(con,{"chat_id":orphan["target"],"message_id":int(args[1])})
            con.execute("DELETE FROM anketa_unknown_cleanup WHERE anketa_id=?",(aid,))
            con.commit()
            cleanup_tick(con)
            B.send(chat,"Данные анкеты уже удалены; опубликованный пост поставлен на удаление, если он был.")
            return
        B.send(chat,"Нет такой неподтверждённой анкеты.")
        return
    uid=r["user_id"]
    if args[1]=="not_sent":
        st_set(con,f"an:{uid}",json.loads(r["data"]))
        con.execute("DELETE FROM anketa_attempt WHERE user_id=?",(uid,))
        con.execute("DELETE FROM anketa WHERE id=? AND active=0",(aid,))
        con.commit()
        B.send(chat,"Анкета сохранена как черновик, повторная публикация разрешена.")
        try:
            applicant_notice(uid,"Публикацию проверили: анкета сохранена. Можешь попробовать ещё раз.",kb_preview())
        except B.TgError:
            pass
    else:
        activate_publication(con,uid,aid,r["target"],int(args[1]))
        try: notify_published(con,aid)
        except Exception: B.log.exception("anketa recover notify %s",aid)
        B.send(chat,"Анкета подтверждена, предыдущая снята.")
        try: applicant_notice(uid,"✅ Анкета опубликована.",B.kb([[("📝 Моя анкета","an:start")]]))
        except B.TgError: pass



# ---------- удержание: вакансии сразу после анкеты и письмо на следующий день ----------

RETAIN_MODE = os.environ.get("ANKETA_RETAIN", "test").strip().lower()   # test — только админам, on — всем, off
FRESH_SHOW = 3              # сколько вакансий показать
FOLLOWUP_AFTER = 20 * 3600  # письмо «за сутки вышло N новых» — не раньше чем через 20 ч
FOLLOWUP_DROP = 3 * 86400   # бот лежал дольше — не пишем
FOLLOWUP_HOURS = (12, 20)   # только днём по Москве


def seeker_query(d):
    """Запрос подборки из анкеты (без ставки — показываем шире). None — для «Другое»."""
    if d.get("prof") not in B.T.PROFESSIONS:
        return None
    return {"prof": d["prof"], "place": d.get("place") or "any", "exp": d.get("exp"), "salary": 0, "schedule": "any"}


def fresh_vacs(con, q, since=None):
    exact, _ = B.PB.match(con, q)
    return [r for r, _ in exact if since is None or r["date"] > since]


def retain_allowed(uid):
    return RETAIN_MODE == "on" or (RETAIN_MODE == "test" and uid in B.ADMIN_IDS)


def fresh_after_publish(con, uid, chat_id, d, aid):
    if not retain_allowed(uid):
        return
    q = seeker_query(d)
    if not q:
        return
    st_set(con, f"anf:{uid}", {"aid": aid, "ts": int(time.time()), "q": q})
    B.pb_set(con, uid, dict(q, done=True))   # и подборка в меню теперь по анкете, а не по старому запросу
    rows = fresh_vacs(con, q)
    if not rows:
        return
    lines = ["👀 <b>Пока ждёшь ответа — свежие вакансии под тебя</b>",
             "Заведения отвечают на анкеты не сразу — обычно в течение пары дней. "
             "А откликнуться самому можно уже сейчас: открой вакансию и напиши по контактам из поста.", ""]
    lines += [B.vac_line(r) + "\n" for r in rows[:FRESH_SHOW]]
    if len(rows) > FRESH_SHOW:
        lines.append(f"<i>…и ещё {len(rows) - FRESH_SHOW} — в подборке.</i>")
    kb = [[ANKETA_PODBOR_BTN()]] if B.podbor_allowed(uid) else []
    B.send(chat_id, "\n".join(lines), B.kb(kb) if kb else None)
    B.event(con, uid, "anketa_fresh", str(len(rows)))


def followup_tick(con, force_uid=None):
    """force_uid — тест админа: сразу, без 20 часов и окна; «новые» = за 7 дней, а не с момента анкеты."""
    now = int(time.time())
    if force_uid is None and not (FOLLOWUP_HOURS[0] <= B.msk_now().tm_hour < FOLLOWUP_HOURS[1]):
        return 0
    sent = 0
    keys = [f"anf:{force_uid}"] if force_uid is not None else None
    rows_st = con.execute("SELECT key, value FROM state WHERE key=?", (keys[0],)).fetchall() if keys else \
        con.execute("SELECT key, value FROM state WHERE key LIKE 'anf:%'").fetchall()
    for r in rows_st:
        try:
            f = json.loads(r["value"])
            uid = int(r["key"].split(":")[1])
        except (ValueError, IndexError):
            st_set(con, r["key"], None)
            continue
        if force_uid is None and now - f["ts"] < FOLLOWUP_AFTER:
            continue
        if force_uid is None and now<f.get("next_try",0):
            continue
        if force_uid is None and now - f["ts"] > FOLLOWUP_DROP:
            st_set(con,r["key"],None)
            continue
        if B.DL.seen(con,"followup",uid,f["aid"]):
            st_set(con,r["key"],None)
            continue
        if not con.execute("SELECT 1 FROM anketa WHERE id=? AND active=1", (f["aid"],)).fetchone():
            st_set(con,r["key"],None)
            continue                                    # анкету удалили — не пишем
        rows = fresh_vacs(con, f["q"], since=None if force_uid is not None else f["ts"])
        if not rows:
            st_set(con,r["key"],None)
            continue                                    # нечего показать — молчим
        p = B.T.PROFESSIONS[f["q"]["prof"]]
        n = len(rows)
        lines = [f"🆕 <b>За сутки {B.plural(n, 'вышла', 'вышли', 'вышло')} {n} "
                 f"{B.plural(n, 'новая вакансия', 'новые вакансии', 'новых вакансий')} — {p['emoji']} {p['name']}</b>",
                 "Анкета продолжает работать, а эти можно не ждать — откликайся сам:", ""]
        lines += [B.vac_line(x) + "\n" for x in rows[:FRESH_SHOW]]
        kb = []
        has_sub = con.execute("SELECT 1 FROM subs WHERE user_id=? AND active=1", (uid,)).fetchone()
        if B.podbor_allowed(uid) and not has_sub:
            kb.append([("🔔 Присылать такие сразу", "an:fs")])
        kb.append([("📢 Все вакансии", B.CHANNEL_INVITE)])
        body,markup="\n".join(lines),B.kb(kb)
        ids=B.DL.claim(con,"followup",uid,[f["aid"]])
        if not ids:
            st_set(con,r["key"],None)
            continue
        try:
            B.send(uid,body,markup)
        except B.TgUncertain:
            B.DL.record_uncertain(con,"followup",uid,ids)
            st_set(con,r["key"],None)
        except B.TgError as e:
            B.DL.release(con,"followup",uid,ids)
            B.log.warning("anketa followup %s: %s", uid, e)
            if B.DL.terminal(e):
                st_set(con,r["key"],None)
            else:
                f["next_try"]=now+300
                st_set(con,r["key"],f)
        else:
            B.DL.finish(con,"followup",uid,ids,"sent")
            con.execute("DELETE FROM state WHERE key=?",(r["key"],))
            con.execute("INSERT INTO events VALUES(?,?,?,?)",(now,uid,"anketa_followup",str(n)))
            con.commit()
            sent+=1
    return sent


def ANKETA_PODBOR_BTN():
    return ("🔎 Подобрать вакансии под меня", "an:pb")


def anketa_query(con, uid):
    a = con.execute("SELECT data FROM anketa WHERE user_id=? AND active=1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    return seeker_query(json.loads(a["data"])) if a else None


def podbor_from_anketa(con, uid, chat_id):
    """Подборка по профессии, месту и опыту из анкеты — а не по прошлому запросу в подборке."""
    q = anketa_query(con, uid)
    if not q or not B.podbor_allowed(uid):
        B.send(chat_id, "🔎 Открой подборку 👇", B.kb([[PODBOR_BTN()]]))
        return
    st = dict(q, done=True)
    B.pb_set(con, uid, st)
    B.pb_show(con, uid, chat_id, None, st)


def followup_subscribe(con, uid, chat_id, mid):
    """«🔔 Присылать такие сразу» — включаем обычную рассылку по запросу из анкеты."""
    q = anketa_query(con, uid)
    if not q:
        B.send(chat_id, "Открой подборку и включи рассылку там 👇", B.kb([[PODBOR_BTN()]]))
        return
    st = dict(q, done=True)
    B.pb_set(con, uid, st)
    B.sub_callback(con, uid, chat_id, mid, "sb:on")


def PODBOR_BTN():
    return ("🔎 Подобрать вакансии под меня", "pb:start")


def delete_all(con,uid):
    old=con.execute("SELECT * FROM anketa WHERE user_id=? AND active=1",(uid,)).fetchall()
    pending=con.execute("SELECT 1 FROM anketa_attempt WHERE user_id=?",(uid,)).fetchone()
    for r in old:
        queue_cleanup(con,r)
    # Wipe applicant information even if the public post cannot be removed yet.
    con.execute("INSERT OR IGNORE INTO anketa_unknown_cleanup SELECT anketa_id,target FROM anketa_attempt WHERE user_id=?",(uid,))
    con.execute("DELETE FROM anketa_attempt WHERE user_id=?",(uid,))
    con.execute("DELETE FROM anketa_notify_pending WHERE anketa_id IN (SELECT id FROM anketa WHERE user_id=?)",(uid,))
    con.execute("DELETE FROM anketa WHERE user_id=?",(uid,))
    con.execute("DELETE FROM state WHERE key IN (?,?)",(f"an:{uid}",f"anf:{uid}"))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"anketa_deleted",""))
    con.commit()
    cleanup_tick(con)
    return not pending and not any(con.execute("SELECT 1 FROM anketa_cleanup WHERE chat_id=? AND message_id=?",(str(r["chat_id"]),r["message_id"])).fetchone() for r in old)


# ---------- работодатель: «Связаться» ----------

def req_start(con, uid, chat_id, aid):
    row = emp_profile(con,aid)
    if not row:
        B.send(chat_id, "😕 Эта анкета больше недоступна.\n\n"
                        "Свежие анкеты — в чате @delaijobchat")
        return
    if row["user_id"] == uid and not test_mode():
        B.send(chat_id, "Это твоя анкета 🙂 Поправить или удалить — /anketa")
        return
    day = int(time.time()) - 86400
    n = con.execute("SELECT COUNT(*) c FROM anketa_req WHERE requester=? AND ts>=?", (uid, day)).fetchone()["c"]
    if n >= CONTACT_DAILY_MAX and uid not in B.ADMIN_IDS:
        B.send(chat_id, f"На сегодня лимит — {CONTACT_DAILY_MAX} контактов. Если ищете много людей, напишите нам: "
                        f"{B.T.CONTACT}")
        return
    st_set(con, f"ac:{uid}", {"wait": "venue", "aid": aid})
    d = json.loads(row["data"])
    B.send(chat_id, f"📩 <b>Контакт кандидата</b>\n<i>{html.escape(prof_name(d.get('prof'), d))} · "
                    f"{html.escape(place_name(d))}</i>\n\n"
                    "Напишите название заведения — кандидат увидит, кто им интересуется, и будет ждать сообщения.",
           B.kb([[("Отмена", "an:req:cancel")]]))


def req_message(con, msg):
    uid = msg["from"]["id"]
    chat = msg["chat"]["id"]
    s = st_get(con, f"ac:{uid}")
    venue = (msg.get("text") or "").strip()
    if not (2 <= len(venue) <= 60) or LINK_RE.search(venue):
        B.send(chat, "Напишите просто название заведения, например: <b>Кофейня «Зерно»</b>")
        return True
    row = emp_profile(con,s.get("aid"))
    st_set(con, f"ac:{uid}", None)
    if not row or not row["active"]:
        B.send(chat, "😕 Анкета уже снята.")
        return True
    d = json.loads(row["data"])
    con.execute("INSERT INTO anketa_req VALUES(?,?,?,?)", (int(time.time()), row["id"], uid, venue))
    con.commit()
    B.event(con, uid, "anketa_contact", f"{row['id']}:{venue}")
    B.send(chat, f"✅ <b>Контакт кандидата</b>\n\n"
                 f"👤 {html.escape(d.get('name', ''))} — {html.escape(prof_name(d.get('prof'), d))}, "
                 f"{html.escape(place_name(d))}\n📞 {contact_str(d)}\n\n"
                 f"Напишите кандидату и представьтесь: «{html.escape(venue)}, по анкете в чате Делай Дело». "
                 f"Мы уже предупредили, что вы напишете.")
    try:
        applicant_notice(row["user_id"], f"👀 <b>Твоей анкетой заинтересовались!</b>\n\n"
                               f"Заведение: <b>{html.escape(venue)}</b>. Скоро напишут"
                               f"{' в Telegram' if not d.get('phone') else ' или позвонят'} — проверь сообщения "
                               f"(в том числе папку «Запросы на переписку»).")
    except B.TgError as e:
        B.log.warning("anketa notify %s: %s", row["user_id"], e)
    frm = msg.get("from", {})
    who = f"@{frm['username']}" if frm.get("username") else f"id {uid}"
    for a in B.ADMIN_IDS:
        if a == uid:
            continue
        try:
            B.send(a, f"📩 Запрос контакта: «{html.escape(venue)}» ({who}) → анкета №{row['id']}")
        except B.TgError:
            pass
    return True


def req_callback(con, uid, chat_id, mid, data):
    if data == "an:req:cancel":
        st_set(con, f"ac:{uid}", None)
        B.edit(chat_id, mid, "Запрос отменён.", B.kb([B.nav_row("ae:start")]))


# ---------- админ ----------

def admin_pin(con, chat_id):
    """Сообщение с кнопкой для закрепа в чате. В тесте — превью админу."""
    text = ("📝 <b>Анкеты соискателей · HoReCa Москвы и МО</b>\n\n"
            "Здесь заведения ищут сотрудников: кальянщиков, барменов, бариста, официантов, поваров и не только.\n\n"
            "<b>Ищешь работу?</b>\n"
            "1. Нажми «📝 Заполнить анкету» — откроется наш бот.\n"
            "2. Ответь на несколько вопросов, это 2 минуты.\n"
            "3. Анкета появится в этом чате, и заведения напишут тебе сами.\n\n"
            "🔒 Контакты в анкете не видны. Заведение получает их только через кнопку «Связаться», а тебе сразу "
            "приходит уведомление, кто интересуется. Изменить или удалить анкету — кнопка «📝 Моя анкета» в боте.\n\n"
            "<b>Ищете сотрудников?</b>\n"
            "Листайте анкеты и нажимайте «📩 Связаться» под подходящей. Или ищите в боте: выберите профессию и город — "
            "бот покажет подходящие анкеты и будет присылать новые, как только они появятся.\n"
            f"Разместить вакансию в канале @delaidelojob — {B.T.CONTACT}")
    markup = B.kb([[("📝 Заполнить анкету", f"https://t.me/{B.BOT_USERNAME}?start=anketa")],
                   [("🏪 Найти сотрудника в боте", f"https://t.me/{B.BOT_USERNAME}?start=kandidaty")],
                   [("📢 Вакансии каждый день", B.CHANNEL_INVITE)]])
    if test_mode():
        B.send(chat_id, "🧪 Тест: этот пост бот опубликует в чате после запуска (ANKETA_MODE=on):")
        B.send(chat_id, text, markup)
    else:
        m = B.tg("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML", disable_web_page_preview=True,
                 reply_markup=markup, disable_notification=True)
        try:
            B.tg("pinChatMessage", chat_id=CHAT, message_id=m["message_id"], disable_notification=True)
            B.send(chat_id, "✅ Опубликовал и закрепил в чате.")
        except B.TgError as e:
            B.send(chat_id, f"Опубликовал, но закрепить не смог: {html.escape(str(e))}. Закрепи вручную.")


def admin_list(con, chat_id):
    rows = con.execute("SELECT * FROM anketa WHERE active=1 ORDER BY id DESC LIMIT 20").fetchall()
    reqs = con.execute("SELECT COUNT(*) c FROM anketa_req").fetchone()["c"]
    lines = [f"📝 Активных анкет: {len(rows)} (показаны последние 20) · запросов контакта всего: {reqs}"]
    for r in rows:
        d = json.loads(r["data"])
        lines.append(f"№{r['id']} · {html.escape(prof_name(d.get('prof'), d))} · {html.escape(place_name(d))} · "
                     f"{html.escape(d.get('name', ''))} {contact_str(d)}")
    B.send(chat_id, "\n".join(lines))


# ---------- работодатель: подборка анкет и рассылка новых ----------
# EMP_MODE=test — только ADMIN_IDS/TESTER_IDS; on — все; пусто — выключено.

EMP_MODE = os.environ.get("EMP_MODE", "").strip().lower()
EMP_DAYS = 30            # анкеты не старше
EMP_LIST_MAX = 8         # сколько анкет в одной выдаче
EMP_DAILY_MAX = 10       # новых анкет в день отдельными сообщениями, остальное — сводкой
EMP_QUIET = (22, 10)     # с 22:00 до 10:00 МСК копим
EMP_DIGEST_HOURS = (10, 20)

EMP_SCHEMA = """
CREATE TABLE IF NOT EXISTS emp_subs(
  user_id INTEGER PRIMARY KEY, query TEXT, active INTEGER DEFAULT 1, created INTEGER,
  day TEXT, sent_today INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS emp_queue(user_id INTEGER, anketa_id INTEGER, ts INTEGER,
  PRIMARY KEY(user_id, anketa_id));
"""
SCHEMA += EMP_SCHEMA


def emp_allowed(uid):
    if EMP_MODE == "on":
        return True
    return EMP_MODE == "test" and (uid in B.ADMIN_IDS or uid in B.TESTER_IDS)


def emp_queries(q):
    # Rows written by older versions contain just one query.
    return q.get("queries", [q])


def emp_query(st):
    return {k: st[k] for k in ("prof", "place", "experience", "budget", "hours")
            if st.get(k) and (k in ("prof", "place") or st[k] != "any")}


def emp_key(q):
    import hashlib
    return hashlib.sha256(json.dumps(q, sort_keys=True).encode()).hexdigest()[:16]


def emp_filters():
    return {
        "experience": ("Опыт", {"any":"Любой опыт", **B.T.EXPERIENCE}),
        "budget": ("Ставка", {"any":"Любая ставка", **{str(n):f"До {B.PB.money(n)} ₽ за смену"
                                                       for n in (3000,4000,5000,6000,7000,8000,10000)}}),
        "hours": ("График", SCHED_NAMES),
    }


def emp_profile(con, aid):
    return con.execute("SELECT * FROM anketa WHERE id=? AND active=1 AND created>=?",
                       (aid, int(time.time()) - EMP_DAYS * 86400)).fetchone()


def emp_full(row):
    d = json.loads(row["data"])
    return f"№{row['id']} · {profile_date(row)}\n\n" + public_text(d)


def emp_q_title(q):
    if "queries" in q:
        return emp_q_title(q["queries"][0]) if len(q["queries"])==1 else f"Запросов: {len(q['queries'])}"
    prof = q.get("prof") or "any"
    p = "Все профессии" if prof == "any" else prof_name(prof, {"prof_text": "Другие профессии"})
    pl = {"msk": "Москва", "any": "Москва и МО"}.get(q.get("place"), q.get("place") or "Москва и МО")
    parts = [p, pl]
    for k, (_, opts) in emp_filters().items():
        if q.get(k) in opts:
            parts.append(opts[q[k]])
    return " · ".join(parts)


def emp_kb_prof():
    rows = [[(prof_name(k), f"ae:p:{k}") for k in PROF_KEYS[i:i + 2]] for i in range(0, len(PROF_KEYS), 2)]
    rows.append([(f"{OTHER_EMOJI} Другие", "ae:p:other"), ("Все профессии", "ae:p:any")])
    rows.append(B.nav_row("emp"))
    return B.kb(rows)


def emp_kb_place():
    return B.kb([[("Москва", "ae:w:msk"), ("Подмосковье", "ae:w:mo")], [("Москва и МО", "ae:w:any")], B.nav_row("ae:new")])


def emp_matches(row_data, q):
    if "queries" in q:
        return any(emp_matches(row_data, item) for item in q["queries"])
    if q.get("experience") and row_data.get("exp") != q["experience"]:
        return False
    if q.get("budget") and int(row_data.get("salary") or 0) > int(q["budget"]):
        return False
    if q.get("hours") and row_data.get("sched") not in (None, "any", q["hours"]):
        return False
    if q.get("prof") not in (None, "any") and row_data.get("prof") != q["prof"]:
        return False
    want, have = q.get("place") or "any", row_data.get("place") or "any"
    if want == "any" or have == "any":
        return True
    return want == have


def emp_find(con, q):
    since = int(time.time()) - EMP_DAYS * 86400
    out = []
    for r in con.execute("SELECT * FROM anketa WHERE active=1 AND created>=? ORDER BY created DESC,id DESC", (since,)).fetchall():
        d = json.loads(r["data"])
        if emp_matches(d, q):
            out.append((r, d))
    return out


def profile_date(row):
    ts = row["created"] if "created" in row.keys() else None
    if not ts:
        return "Дата не указана"
    day = int(ts + 10800) // 86400
    days = max(0, int(time.time() + 10800) // 86400 - day)
    short = time.strftime("%d.%m", time.gmtime(ts + 10800))
    if days < 2:
        age = "сегодня" if not days else "вчера"
    else:
        suffix = "дней" if 11 <= days % 100 <= 14 else {1:"день",2:"дня",3:"дня",4:"дня"}.get(days % 10, "дней")
        age = f"{days} {suffix} назад"
    return f"{short} · {age}"


def emp_line(r, d):
    sal = d.get("salary") or 0
    sched = d.get("sched")
    parts = [B.T.EXPERIENCE.get(d.get("exp"), ""), "от " + B.PB.money(sal) + " ₽/смена" if sal else "ставка — договоримся",
             "любой график" if sched in (None, "any") else SCHED_NAMES.get(sched, "")]
    s = (f"<b>№{r['id']} · {html.escape(prof_name(d.get('prof'), d))}</b> · {html.escape(place_name(d))}"
         f"{' · 📸' if d.get('photo') else ''}\n📅 {profile_date(r)}\n   " + html.escape(" · ".join(x for x in parts if x)))
    if d.get("about"):
        a = d["about"] if len(d["about"]) <= 120 else d["about"][:117].rsplit(" ", 1)[0] + "…"
        s += f"\n   <i>{html.escape(a)}</i>"
    return s


def emp_sub_state(con, uid, q):
    r = con.execute("SELECT query, active FROM emp_subs WHERE user_id=?", (uid,)).fetchone()
    if not r or not r["active"]:
        return "none"
    return "same" if q in emp_queries(json.loads(r["query"])) else "other"


def emp_saved(con, uid):
    row=con.execute("SELECT query FROM emp_subs WHERE user_id=? AND active=1",(uid,)).fetchone()
    return emp_queries(json.loads(row["query"])) if row else []


def emp_store(con, uid, queries):
    with con:
        if queries:
            con.execute("INSERT INTO emp_subs(user_id,query,active,created,day,sent_today) VALUES(?,?,1,?,'',0) "
                        "ON CONFLICT(user_id) DO UPDATE SET query=excluded.query,active=1",
                        (uid,json.dumps({"queries":queries}),int(time.time())))
        else:
            con.execute("UPDATE emp_subs SET active=0 WHERE user_id=?", (uid,))
            con.execute("DELETE FROM emp_queue WHERE user_id=?", (uid,))


def emp_manage(con, uid, chat, mid):
    queries=emp_saved(con,uid)
    lines=["🔔 <b>Подписки на новые анкеты</b>" if queries else "Активных подписок пока нет."]
    rows=[]
    for i, query in enumerate(queries,1):
        lines.append(f"{i}. {html.escape(emp_q_title(query))}")
        rows.append([(f"Открыть №{i}","ae:open:"+emp_key(query)),(f"Отключить №{i}","ae:drop:"+emp_key(query))])
    rows.extend([[("🔎 Новый поиск","ae:new")],B.nav_row("emp")])
    B.edit(chat,mid,"\n\n".join(lines),B.kb(rows))


def emp_show(con, uid, chat_id, mid, q, *, notice="", page=0):
    found = [(r,d) for r,d in emp_find(con,q) if r["user_id"]!=uid]
    pages=max(1,(len(found)+EMP_LIST_MAX-1)//EMP_LIST_MAX)
    page=max(0,min(page,pages-1))
    st_set(con,f"ae:{uid}",dict(q,done=True,page=page))
    shown=found[page*EMP_LIST_MAX:(page+1)*EMP_LIST_MAX]
    lines=[f"📋 <b>{html.escape(emp_q_title(q))}</b>",
           f"За {EMP_DAYS} дней найдено {len(found)} · Страница {page+1} из {pages}", ""]
    lines.extend(emp_line(r,d)+"\n" for r,d in shown)
    if not shown:
        lines.append("Пока нет подходящих анкет. Подпишитесь, чтобы узнать о новых.")
    rows=[]
    for r,_ in shown:
        aid=r["id"]
        rows.append([(f"Анкета №{aid}",f"ae:view:{aid}"),(f"📩 Связаться №{aid}",f"ae:c:{aid}")])
    nav=[(label,f"ae:page:{i}") for label,i in (("⬅️ Предыдущая",page-1),("Следующая ➡️",page+1)) if 0<=i<pages]
    if nav:
        rows.append(nav)
    same=emp_sub_state(con,uid,q)=="same"
    rows.append([("🔕 Отключить этот запрос","ae:off") if same else ("🔔 Присылать новые анкеты","ae:on")])
    rows.append([("⚙️ Фильтры","ae:filters"),("🔔 Мои подписки","ae:subs")])
    rows.append([("🔎 Изменить запрос","ae:new")])
    rows.append(B.nav_row("ae:p:"+q["prof"]))
    if notice:
        lines.append(notice)
    B.edit(chat_id,mid,"\n".join(lines),B.kb(rows))
    B.event(con,uid,"emp_list",json.dumps(q,ensure_ascii=False))


def emp_start(con, uid, chat_id):
    st_set(con, f"ae:{uid}", {})
    B.send(chat_id, "📋 <b>Анкеты кандидатов</b>\n\nСоискатели оставляют анкеты в чате @delaijobchat. "
                    "Выберите, кого ищете, — покажу свежие анкеты, а контакт кандидата отдам по кнопке «Связаться».\n\n"
                    "Кого ищете?", emp_kb_prof())


def emp_callback(con, uid, chat_id, mid, data):
    st = st_get(con, f"ae:{uid}")
    parts = data.split(":", 2)
    step = parts[1] if len(parts) > 1 else ""
    val = parts[2] if len(parts) > 2 else ""
    if step in ("subs","drop","open"):
        saved=emp_saved(con,uid)
        selected=next((x for x in saved if emp_key(x)==val),None)
        if selected and step=="drop":
            emp_store(con,uid,[x for x in saved if x!=selected])
        if selected and step=="open":
            return emp_show(con,uid,chat_id,mid,selected)
        return emp_manage(con,uid,chat_id,mid)
    if step=="all":
        return emp_show(con,uid,chat_id,mid,{"prof":"any","place":"any"})
    if step=="view" and val.isdigit():
        row=emp_profile(con,int(val))
        back="ae:page:"+str(st.get("page",0)) if st.get("done") else "ae:start"
        rows=[B.nav_row(back)]
        if row:
            rows.insert(0,[("📩 Связаться",f"ae:c:{val}")])
            if row["chat_id"]==CHAT and row["message_id"] and CHAT.startswith("@"):
                rows.insert(0,[("Открыть в чате",f"https://t.me/{CHAT[1:]}/{row['message_id']}")])
        return B.edit(chat_id,mid,emp_full(row) if row else "Анкета больше недоступна.",B.kb(rows))
    if st.get("done"):
        q=emp_query(st)
        page=st.get("page",0)
        if step=="page" and val.isdigit():
            return emp_show(con,uid,chat_id,mid,q,page=int(val))
        if step=="filters":
            rows=[[(label,"ae:filter:"+k)] for k,(label,_) in emp_filters().items()]
            rows += [[("Сбросить фильтры","ae:reset")], B.nav_row(f"ae:page:{page}")]
            return B.edit(chat_id,mid,"⚙️ "+html.escape(emp_q_title(q)),B.kb(rows))
        if step=="reset":
            return emp_show(con,uid,chat_id,mid,{k:q[k] for k in ("prof","place")})
        if step=="filter" and val in emp_filters():
            label,choices=emp_filters()[val]
            rows=[[(v,f"ae:{val}:{k}")] for k,v in choices.items()]
            return B.edit(chat_id,mid,label,B.kb(rows+[B.nav_row("ae:filters")]))
        if step in emp_filters() and val in emp_filters()[step][1]:
            q[step]=val
            return emp_show(con,uid,chat_id,mid,emp_query(q))
        if step in ("on","off"):
            saved=emp_saved(con,uid)
            if step=="on" and q not in saved:
                saved.append(q)
            if step=="off":
                saved=[x for x in saved if x!=q]
            emp_store(con,uid,saved)
            B.event(con,uid,"emp_sub_"+step)
            notice=("🔔 Подписка включена. Ночью копим анкеты для утренней сводки." if step=="on"
                    else "Подписка на этот запрос отключена.")
            return emp_show(con,uid,chat_id,mid,q,page=page,notice=notice)
    if step=="off":
        return emp_manage(con,uid,chat_id,mid)
    if step == "start" or step == "new":
        st_set(con, f"ae:{uid}", {})
        B.edit(chat_id, mid, "📋 <b>Анкеты кандидатов</b>\n\nКого ищете?", emp_kb_prof())
        return
    if step == "p" and (val in PROF_KEYS or val in ("other", "any")):
        st = {"prof": val}
        B.edit(chat_id, mid, "📍 Где заведение?", emp_kb_place())
    elif step == "w" and "prof" in st:
        if val == "mo":
            st["wait"] = "city"
            st["_mid"] = mid
            _question(uid, chat_id, st, "🏙 Напишите город, например: <b>Химки</b>")
        else:
            st["place"] = val
            st["done"] = True
            return emp_show(con, uid, chat_id, mid, {"prof": st["prof"], "place": val})
    elif step == "c" and val.isdigit():
        req_start(con, uid, chat_id, int(val))
    else:
        B.edit(chat_id, mid, "Давайте начнём заново 🙂", B.kb([[("📋 Анкеты кандидатов", "ae:start")]]))
        return
    st_set(con, f"ae:{uid}", st)


def emp_city(con, msg):
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    st = st_get(con, f"ae:{uid}")
    city = B.PB.canon_city((msg.get("text") or "").strip())
    if not city:
        _question(uid, chat, st, "Не нашёл такой город в МО 🙈 Напишите как на карте, например: Красногорск")
        st_set(con, f"ae:{uid}", st)
        return True
    mid = st.pop("_mid", None) if chat == uid else None
    st.pop("wait", None)
    st["place"] = "msk" if city == B.PB.MOSCOW else city
    st["done"] = True
    st_set(con, f"ae:{uid}", st)
    emp_show(con, uid, chat, mid, {"prof": st["prof"], "place": st["place"]})
    return True


def emp_card_kb(aid):
    return B.kb([[("📩 Связаться", f"ae:c:{aid}")],
                 [("⚙️ Изменить запрос", "ae:new"), ("🔔 Подписки", "ae:subs")], [("🏠 В меню","bottom:menu")]])


def emp_deliver(con, sub, row, d, force=False):
    uid, aid = sub["user_id"],row["id"]
    if B.DL.seen(con,"emp",uid,aid):
        return "duplicate"
    con.execute("INSERT OR IGNORE INTO emp_queue VALUES(?,?,?)",(uid,aid,int(time.time())))
    con.commit()
    now = B.msk_now()
    today = time.strftime("%Y-%m-%d", now)
    sent = sub["sent_today"] if sub["day"] == today else 0
    quiet = (now.tm_hour >= EMP_QUIET[0] or now.tm_hour < EMP_QUIET[1]) and EMP_MODE != "test"
    if not force and (quiet or sent >= EMP_DAILY_MAX):
        con.execute("INSERT OR IGNORE INTO emp_queue VALUES(?,?,?)", (sub["user_id"], row["id"], int(time.time())))
        con.commit()
        return "queued"
    q = next((x for x in emp_queries(json.loads(sub["query"])) if emp_matches(d,x)), {})
    text = f"🆕 <b>Новая анкета</b> · {profile_date(row)}\n<i>{html.escape(emp_q_title(q))}</i>\n\n" + public_text(d)
    ids=B.DL.claim(con,"emp",uid,[aid])
    if not ids:
        return "duplicate"
    try:
        if d.get("photo"):
            B.tg("sendPhoto", chat_id=sub["user_id"], photo=d["photo"], caption=text, parse_mode="HTML",
                 reply_markup=emp_card_kb(row["id"]))
        else:
            B.send(sub["user_id"], text, emp_card_kb(row["id"]))
    except B.TgUncertain:
        B.DL.record_uncertain(con,"emp",uid,ids)
        return "uncertain"
    except B.TgError as e:
        B.DL.release(con,"emp",uid,ids)
        B.log.warning("emp_deliver %s: %s",uid,e)
        if B.DL.terminal(e):
            con.execute("UPDATE emp_subs SET active=0 WHERE user_id=?",(uid,))
            con.commit()
        return "error"
    B.DL.finish(con,"emp",uid,ids,"sent")
    con.execute("DELETE FROM emp_queue WHERE user_id=? AND anketa_id=?",(uid,aid))
    con.execute("UPDATE emp_subs SET day=?, sent_today=? WHERE user_id=?",(today,sent+1,uid))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"emp_sent",str(aid)))
    con.commit()
    return "sent"


def emp_notify(con, aid):
    if EMP_MODE not in ("test","on"):
        return
    row=con.execute("SELECT * FROM anketa WHERE id=? AND active=1",(aid,)).fetchone()
    if not row:
        return
    d=json.loads(row["data"])
    targets=[]
    for sub in con.execute("SELECT * FROM emp_subs WHERE active=1").fetchall():
        uid=sub["user_id"]
        if uid==row["user_id"] or not emp_allowed(uid) or B.DL.seen(con,"emp",uid,aid):
            continue
        try:
            matches=emp_matches(d,json.loads(sub["query"]))
        except (ValueError,TypeError):
            B.log.warning("invalid employer subscription user=%s",uid)
            continue
        if matches:
            targets.append(sub)
            con.execute("INSERT OR IGNORE INTO emp_queue VALUES(?,?,?)",(uid,aid,int(time.time())))
    con.commit()
    for sub in targets:
        try:
            emp_deliver(con,sub,row,d)
        except Exception:
            B.log.exception("employer delivery %s to %s; queued",aid,sub["user_id"])


def emp_digest(con, uid, force=False):
    sub=con.execute("SELECT * FROM emp_subs WHERE user_id=?",(uid,)).fetchone()
    if not sub or not (sub["active"] or force):
        return 0
    rows=con.execute("SELECT a.* FROM emp_queue q JOIN anketa a ON a.id=q.anketa_id "
                     "WHERE q.user_id=? AND a.active=1 ORDER BY a.id DESC",(uid,)).fetchall()
    q=json.loads(sub["query"])
    rows=[r for r in rows if not B.DL.seen(con,"emp",uid,r["id"]) and emp_matches(json.loads(r["data"]),q)]
    if not rows:
        con.execute("DELETE FROM emp_queue WHERE user_id=?",(uid,))
        con.commit()
        return 0
    shown,remaining=rows[:10],rows[10:]
    n=len(shown)
    lines = [f"🆕 <b>{n} {B.plural(n, 'новая анкета', 'новые анкеты', 'новых анкет')}</b> · "
             f"<i>{html.escape(emp_q_title(q))}</i>", ""]
    lines += [emp_line(r, json.loads(r["data"])) + "\n" for r in shown]
    if remaining:
        lines.append(f"<i>Ещё {len(remaining)} — в следующей сводке.</i>")
    btns = [(f"📩 Связаться №{r['id']}", f"ae:c:{r['id']}") for r in shown]
    kbrows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[("⚙️ Изменить запрос", "ae:new"), ("🔔 Подписки", "ae:subs")]]
    text,markup="\n".join(lines),B.kb(kbrows)
    ids=B.DL.claim(con,"emp",uid,[r["id"] for r in shown])
    if not ids: return 0
    try:
        B.send(uid,text,markup)
    except B.TgUncertain:
        B.DL.record_uncertain(con,"emp",uid,ids)
        return 0
    except B.TgError as e:
        B.DL.release(con,"emp",uid,ids)
        if B.DL.terminal(e):
            con.execute("UPDATE emp_subs SET active=0 WHERE user_id=?",(uid,))
            con.commit()
            return 0
        raise
    B.DL.finish(con,"emp",uid,ids,"sent")
    retain=[r["id"] for r in remaining]
    if retain:
        con.execute("DELETE FROM emp_queue WHERE user_id=? AND anketa_id NOT IN ("+",".join("?" for _ in retain)+")",(uid,*retain))
    else:
        con.execute("DELETE FROM emp_queue WHERE user_id=?",(uid,))
    con.execute("INSERT INTO events VALUES(?,?,?,?)",(int(time.time()),uid,"emp_digest",str(n)))
    con.commit()
    return n


def emp_tick(con):
    try:
        cleanup_tick(con)
        for row in con.execute("SELECT anketa_id FROM anketa_notify_pending LIMIT 10").fetchall():
            try: notify_published(con,row["anketa_id"])
            except Exception: B.log.exception("anketa pending notify %s",row["anketa_id"])
        followup_tick(con)
    except Exception:
        B.log.exception("anketa followup_tick")
    if EMP_MODE not in ("test", "on"):
        return
    now=B.msk_now()
    if now.tm_hour in EMP_DIGEST_HOURS:
        slot=time.strftime("%Y-%m-%d ",now)+str(now.tm_hour)
        B.DL.run_slot(con,"emp",slot,"emp_digest_slot","emp_queue","emp_subs",emp_digest)


def admin_empsubs(con, chat_id):
    rows = con.execute("SELECT * FROM emp_subs ORDER BY created DESC LIMIT 30").fetchall()
    q = con.execute("SELECT COUNT(*) c FROM emp_queue").fetchone()["c"]
    lines = [f"🏪 Подписок работодателей: {sum(r['active'] for r in rows)} активных из {len(rows)}; в очереди: {q}"]
    lines += [f"• {r['user_id']}: {html.escape(emp_q_title(json.loads(r['query'])))}{'' if r['active'] else ' (выкл.)'}"
              for r in rows]
    B.send(chat_id, "\n".join(lines))
