"""Personal rate vs channel offers. Only published index drafts replace the baseline."""
import html
import json
import logging
import math
import os
import re
import secrets
import time
from urllib.parse import urlencode

import podbor as PB
import texts as T
import zp as ZP

log = logging.getLogger(__name__)
KEY = "rate:published:v1"
MODE = os.getenv("RATE_MODE", "on").lower()
sessions = {}
UNITS = {"shift": "За смену", "hour": "За час", "month": "За месяц"}
TTL = 1800


def allowed(bot, uid):
    return MODE == "on" or (MODE == "test" and uid in bot.ADMIN_IDS)


def button(bot, uid, prof, reg, exp):
    if allowed(bot, uid) and prof in ZP.EXTRA and reg in T.REGIONS and exp in T.EXPERIENCE:
        return [[("📊 Мне недоплачивают?", f"rc:start:{prof}:{reg}:{exp}")]]
    return []


def duration(text):
    """Only one unambiguous shift length. No assumed 12h or shortest interval."""
    minutes = set()
    for line in text.lower().replace("ё", "е").splitlines():
        if not re.search(r"⏰|смен\w*|график|продолжительность|рабочий день|по \d+ час", line):
            continue
        if re.search(r"перерыв|обед|открыт|часы работы заведения|собеседован|звонить|писать|стажиров", line):
            return None
        if re.search(r"\d\s*(?:[–—/-]|или|до)\s*\d{1,2}\s*(?:час|ч\b)|\b(?:до|от)\s+\d+\s*час|"
                     r"\d+\s*(?:ч\b|час\w*)\s*(?:или|/|–|-)\s*\d|неполн\w* смен", line):
            return None
        spans = re.findall(r"(?<![\d:])(\d{1,2}):(\d\d)\s*(?:[—–-]|до)\s*(\d{1,2}):(\d\d)(?!\d)", line)
        rest = re.sub(r"\bс\s+\d{1,2}\s+до\s+\d{1,2}\b(?![:./])", "", line)
        if re.search(r"\bдо\s+\d{1,2}\b(?!:)|или\s+сутки|:\d\d\s*/\s*\d", rest):
            return None
        if len(re.findall(r"\d{1,2}:\d\d", line)) != len(spans)*2:
            return None
        for span in spans:
            a, b, c, d = map(int, span)
            if a >= 24 or c > 24 or (c == 24 and d) or max(b, d) > 59:
                return None
            minutes.add(((c-a)*60 + d-b) % 1440)
        for h, extra in re.findall(r"(?<![\d:/.,])(\d{1,2}(?:[.,]\d{1,2})?)\s*(?:-?часов\w*|часа?|ч)\b(?:\s*(\d{1,2})\s*мин)?", line):
            if extra and (int(extra) >= 60 or "." in h or "," in h):
                return None
            minutes.add(round(float(h.replace(",", "."))*60) + int(extra or 0))
        for a, b in re.findall(r"\bс\s+(\d{1,2})\s+до\s+(\d{1,2})(?![\d:./])", line):
            if int(a) > 23 or int(b) > 24:
                return None
            minutes.add((int(b)-int(a)) % 24 * 60)
    if len(minutes) == 1 and 60 <= min(minutes) <= 1440:
        return min(minutes)/60


def offer_hours(row):
    # Empty role details must not borrow a neighbouring role's schedule.
    body = row["offer_text"] if "offer_text" in row.keys() else row["text"]
    if "offer_text" in row.keys():
        # Header can specify duration even when the schedule is in the body.
        headers = [l for l in (row["text"] or "").splitlines()
                   if "₽" in l and re.search(r"час\w*\s+смен|смен\w*\s+\d+\s*ч", l, re.I)]
        if len(headers) == 1 and len(PB.structured_offers(row["text"])) == 1:
            body = headers[0] + "\n" + (body or "")
    return duration(body or "")


def snapshot(con, issue=None):
    """Same dates, rates and deduplication as /zp. Never mix periods or currencies."""
    groups = {}
    stamp = int(time.time())
    for prof in ZP.EXTRA:
        for row in ZP.rows(con, prof, days=ZP.DAYS if issue else None):
            r = PB.for_query(row, {"prof": prof})
            if PB.row_profs(r) != [prof] or dict(r).get("salary_conflict"):
                continue
            unit = r["unit"]
            value = ZP._value(r)
            if unit not in UNITS or not value or not math.isfinite(value) or value <= 0:
                continue
            cities = PB.row_cities(r)
            regions = []
            if PB.MOSCOW in cities:
                regions.append("msk")
            if any(city != PB.MOSCOW for city in cities):
                regions.append("mo")
            terms = dict(r)
            terms["text"] = terms.get("offer_text", terms["text"])
            entry = int(ZP.is_entry(terms))
            hours = offer_hours(r) if unit == "shift" else None
            for reg in regions:
                key = f"{prof}:{reg}:{unit}"
                groups.setdefault(key, []).append([value, entry, False])
                if hours:
                    groups.setdefault(f"{prof}:{reg}:hour", []).append([value / hours, entry, True])
    return {"stamp": stamp, "issue": issue, "groups": groups}


def prepare(con, issue=None):
    try:
        return snapshot(con, issue)
    except Exception:
        log.exception("rate snapshot unavailable")
        return None


def valid(snap):
    try:
        if not isinstance(snap["stamp"], int) or not 0 < snap["stamp"] < 32503680000:
            return False
        if snap["issue"] is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", snap["issue"]):
            return False
        if not snap["groups"]:
            return False
        for key, rows in snap["groups"].items():
            p, reg, unit = key.split(":")
            if p not in ZP.EXTRA or reg not in T.REGIONS or unit not in UNITS or not rows:
                return False
            for value, entry, derived in rows:
                if not (math.isfinite(value) and value > 0 and entry in (0,1) and isinstance(derived,bool)):
                    return False
        return True
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
        return False


def activate(con, draft):
    if draft.get("kind") != "index":
        return
    snap = draft.get("rate_snapshot")
    if not valid(snap) or not snap["issue"]:
        return
    try:
        old = current(con)
        if old and old.get("issue") and (old["issue"], old["stamp"]) > (snap["issue"], snap["stamp"]):
            return
        con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)", (KEY, json.dumps(snap)))
        con.commit()
    except Exception:
        log.exception("rate index activation failed")


def current(con):
    row = con.execute("SELECT value FROM state WHERE key=?", (KEY,)).fetchone()
    if row:
        try:
            snap = json.loads(row[0])
            if valid(snap):
                return snap
        except (ValueError, TypeError, RecursionError):
            pass
        log.error("Invalid salary snapshot; waiting for next published index")
    return None


def bootstrap(con):
    try:
        if not con.execute("SELECT 1 FROM state WHERE key=?", (KEY,)).fetchone():
            snap = prepare(con)
            if valid(snap):
                con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?,?)", (KEY, json.dumps(snap)))
                con.commit()
    except Exception:
        log.exception("rate bootstrap failed")


def sample(snap, s):
    if not snap:
        return [], None
    rows = snap["groups"].get(f"{s['prof']}:{s['reg']}:{s['unit']}", [])
    level = {"none": 1, "1to3": 0, "gt3": 0}.get(s["exp"])
    if level is not None:
        subset = [r for r in rows if r[1] == level]
        if len(subset) >= max(5, ZP.MIN):
            return subset, ("для начинающих" if level else "без стартовых позиций")
    return rows, "все уровни опыта"


def number(value):
    return ZP.money(round(value))


def converted(s, target):
    factors = {"hour": s["hours"], "shift": 1, "month": 1 / s["shifts"]}
    return dict(s, unit=target, rate=s["rate"] * factors[s["unit"]] / factors[target])


def alternatives(s, snap):
    enough = len(sample(snap, s)[0]) >= max(5, ZP.MIN)
    return [u for u in UNITS if u != s["unit"] and
            (not enough or u == "hour") and
            len(sample(snap, converted(s, u))[0]) >= max(5, ZP.MIN)]


def report(s, snap):
    rate, hours, shifts = s["rate"], s["hours"], s["shifts"]
    unit = s["unit"]
    factor = {"hour": hours, "shift": 1, "month": 1 / shifts}[unit]
    shift = rate * factor
    name = T.PROFESSIONS[s["prof"]]["name"]
    lines = ["📊 <b>Твоя ставка и рынок</b>", f"{name} · {T.REGIONS[s['reg']]} · {T.EXPERIENCE[s['exp']]}",
             f"{hours:g} ч × {shifts} смен в месяц", "",
             f"Твоя ставка — <b>{number(rate)} ₽ {ZP.UNIT_TXT[unit]}</b>",
             f"{number(shift / hours)} ₽/ч · {number(shift)} ₽/смена · {number(shift * shifts)} ₽/мес."]
    if s.get("tips") is not None:
        lines.append(f"С доплатами — около {number((shift + s['tips']) * shifts)} ₽/мес.")
    observations, level = sample(snap, s)
    values = [r[0] for r in observations]
    n = len(values)
    lines.append("")
    share = "Я проверил ставку по вакансиям HoReCa. Сравни свою в «Делай Дело JOB»."
    if n < max(5, ZP.MIN):
        lines += [f"Для сравнения мало данных ({n} из {max(5, ZP.MIN)}).",
                  "Показываем только твой расчёт. Ставки из других регионов и периодов оплаты не подставляем."]
    else:
        med = ZP._q(values, .5)
        diff = round(rate - med, 8)
        pct = abs(diff) * 100 / med
        label = "ниже" if diff < 0 else "выше"
        percent = f"{pct:.1f}".replace(".", ",").removesuffix(",0") if pct >= .05 else "менее 0,1"
        verdict = f"{label} медианы на {percent}%" if diff else "на уровне медианы"
        higher_count = sum(round(v - rate, 8) > 0 for v in values)
        lines += [f"Медиана — <b>{number(med)} ₽ {ZP.UNIT_TXT[unit]}</b>",
                  f"Твоя ставка {verdict}.",
                  f"Ставок выше твоей — {higher_count} из {n} ({higher_count/n:.0%})."]
        if diff:
            lines.append(f"Разница при твоём графике — ≈ {number(abs(diff)*factor*shifts)} ₽/мес.")
        lines += ["", f"Выборка — {n} объявлений, {level}.",
                  "Сравниваем предложения без чаевых и процентов. Для вилки берём середину, для одной границы — её значение."]
        if unit == "shift":
            lines.append("Смены у работодателей могут отличаться по длительности.")
        elif unit == "month":
            lines.append("Графики у работодателей могут отличаться.")
        share = f"Моя ставка {verdict} по вакансиям ({name}, {T.REGIONS[s['reg']]}). А твоя?"
    if unit == "hour" and n:
        derived = sum(r[2] for r in observations)
        lines.append(f"Ставка указана за час — {n-derived}, пересчитана из смены по графику вакансии — {derived}.")
    if snap:
        date = time.strftime("%d.%m.%Y", time.gmtime(snap["stamp"] + 10800))
        lines.append(f"Индекс {snap['issue']} · {ZP.DAYS} дней на {date}." if snap["issue"]
                     else f"Весь архив канала на {date}.")
    lines.append("Сумму твоей ставки в сообщение для друзей не включаем.")
    return "\n".join(lines), share


def higher(bot, con, s):
    q = dict(prof=s["prof"], place="msk" if s["reg"] == "msk" else "any",
             exp=s["exp"], schedule="any", salary=0)
    exact, _ = PB.match(con, q)
    out = []
    for r, _ in exact:
        if s["reg"] == "mo" and not any(c != PB.MOSCOW for c in PB.row_cities(r)):
            continue
        if dict(r).get("salary_conflict") or PB.row_profs(r) != [s["prof"]]:
            continue
        hours = offer_hours(r) if s["unit"] == "hour" and r["unit"] == "shift" else None
        if not hours and r["unit"] != s["unit"]:
            continue
        floor = (r["sal_min"] or 0)/(hours or 1)
        if floor <= s["rate"]:
            continue
        title = html.escape(bot.vac_title(r["text"], title=r["title"]))
        suffix = f" · ≈ {number(floor)} ₽/ч за {hours:g} ч" if hours else ""
        out.append(f'<a href="{bot.post_link(r["message_id"])}">{title}</a> · {html.escape(PB.salary_str(r))}' + suffix)
        if len(out) == 5:
            break
    return "🔎 <b>Ставки выше твоей за последние 7 дней</b>\n\n" + (
        "\n\n".join(out) or "Пока нет открытых вакансий с подтверждённой ставкой выше твоей по этим условиям.")


def clear(uid):
    sessions.pop(uid, None)


def expire():
    now = time.monotonic()
    for uid in list(sessions):
        if sessions[uid]["until"] <= now:
            clear(uid)


def access(bot, con, uid, s):
    member = bot.member(con, uid, 0)
    if member is True:
        return True
    # Forget any entered financial data. Keep only the route for a fresh start.
    retry = f"rc:start:{s['prof']}:{s['reg']}:{s['exp']}"
    clear(uid)
    rows = []
    if member is False:
        sessions[uid] = dict(step="locked", retry=retry, until=time.monotonic()+TTL)
        bot.event(con, uid, "rate_gate", s["prof"])
        text = ("🔒 <b>Сравнение ставок доступно подписчикам «Делай Дело JOB»</b>\n\n"
                "Подпишись на канал, чтобы сравнить свою ставку с предложениями работодателей. "
                "В течение 30 минут бот откроет расчёт автоматически после подтверждения подписки.")
        rows.append([("📢 Подписаться на канал", bot.CHANNEL_INVITE)])
    else:
        text = "Telegram пока не подтвердил подписку. Попробуй ещё раз чуть позже."
    rows.append([("📊 Открыть сравнение", retry)])
    bot.send(uid, text, bot.kb(rows))
    return False


def resume(bot, con, uid):
    s = sessions.get(uid)
    if s and s["step"] == "locked":
        clear(uid)
        if s["until"] > time.monotonic():
            callback(bot, con, uid, uid, s["retry"])


def prompt(bot, con, uid, s):
    step = s["step"]
    s["token"] = secrets.token_hex(4)
    s["until"] = time.monotonic() + TTL
    def cb(arg):
        return f"rc:{s['token']}:{arg}"
    rows = []
    if step == "unit":
        text = "📊 <b>Сравним ставку с вакансиями канала</b>\n\nКак тебе платят? Указывай только фиксированную часть."
        rows.append([(title, cb(k)) for k, title in UNITS.items()])
    elif step == "rate":
        text = f"Сколько рублей получаешь {ZP.UNIT_TXT[s['unit']]} без чаевых и процентов? Введи сумму цифрами."
    elif step in ("hours", "shifts"):
        text, opts = (("Сколько часов в смене? Можно ввести своё число, например 8,5.", (8, 10, 12, 14))
                      if step == "hours" else ("Сколько смен в месяц? Выбери или введи число от 1 до 31.", (15, 20, 22, 25)))
        rows.append([(str(v), cb(str(v))) for v in opts])
    elif step == "tips":
        text = "Сколько в среднем за смену получаешь сверх ставки (чаевые, проценты)? Введи сумму в рублях."
        rows.append([("Не получаю", cb("0")), ("Пропустить", cb("skip"))])
    else:
        snap = current(con)
        text, share = report(s, snap)
        for unit in alternatives(s, snap):
            rows.append([("Сравнить по твоему графику · " + UNITS[unit].lower(), cb(unit))])
        url = "https://t.me/share/url?" + urlencode({"url": f"https://t.me/{bot.BOT_USERNAME}?start=salary_compare", "text": share})
        if bot.podbor_allowed(uid):
            rows.append([("🔥 Вакансии со ставкой выше", cb("jobs"))])
        rows.append([("📤 Поделиться результатом", url)])
        if not s.get("saved"):
            text += "\n\nПо желанию добавь в статистику профессию, регион, опыт, ставку, график и доплаты без имени и Telegram ID."
            rows.append([("Добавить мои данные без имени", cb("save"))])
        else:
            text += "\n\n✅ Данные учтены без имени."
        rows.append([("🔄 Рассчитать заново", f"rc:start:{s['prof']}:{s['reg']}:{s['exp']}")])
        rows.append([("🔓 Полный разбор", "f:" + s["prof"])])
    if step != "done" and step != "unit":
        rows.append([("⬅️ Назад", cb("back"))])
    rows.append([("🏠 В меню" if step == "done" else "Отмена", cb("cancel"))])
    sent = bot.send(uid, text, bot.kb(rows))
    if isinstance(sent, dict) and sent.get("message_id"):
        s["last_id"] = sent["message_id"]


STEPS = ("unit", "rate", "hours", "shifts", "tips", "done")


def advance(bot, con, uid, s, value):
    step = s["step"]
    # Commit a new input step only after Telegram confirms the new prompt.
    if step != "done":
        s = s.copy()
    i = STEPS.index(step)
    if value == "back" and 0 < i < 5:
        s["step"] = STEPS[i-1]
    elif step == "unit":
        if value not in UNITS:
            return
        s.update(unit=value, step="rate")
    elif step == "done":
        if value in UNITS and value in alternatives(s, current(con)):
            text, _ = report(converted(s, value), current(con))
            bot.send(uid, "🔄 <b>Пересчёт по твоему графику</b>\n"
                     "Пересчитана только твоя ставка. Исходные данные сохранены для расчёта.\n\n" + text)
        elif value == "jobs" and bot.podbor_allowed(uid):
            bot.send(uid, higher(bot, con, s), bot.kb([[bot.PODBOR_BTN]]))
        elif value == "save" and not s.get("saved"):
            record = [s[k] for k in ("prof", "reg", "exp", "unit", "rate", "hours", "shifts", "tips")]
            con.execute("CREATE TABLE IF NOT EXISTS rate_answers(month TEXT, prof TEXT, region TEXT,"
                        "experience TEXT, unit TEXT, rate INTEGER, hours REAL, shifts INTEGER, tips INTEGER)")
            con.execute("INSERT INTO rate_answers VALUES(?,?,?,?,?,?,?,?,?)",
                        (time.strftime("%Y-%m", time.gmtime(time.time()+10800)), *record))
            con.commit()
            s["saved"] = True
            bot.send(uid, "✅ Ответ учтён один раз. Он не меняет индекс вакансий.")
        return
    else:
        raw = value.strip().replace(",", ".")
        if step in ("rate", "tips"):
            raw = raw.removesuffix("₽").strip()
            if re.fullmatch(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+", raw):
                raw = re.sub(r"\s", "", raw)
        if step == "tips" and value == "skip":
            x = None
        elif step == "hours" and re.fullmatch(r"\d{1,2}(\.\d{1,2})?", raw) and 0 < float(raw) <= 24:
            x = float(raw)
        elif step != "hours" and re.fullmatch(r"\d{1,7}", raw) and (step == "tips" or int(raw) > 0) and (step != "shifts" or int(raw) <= 31):
            x = int(raw)
        else:
            bot.send(uid, {"rate": "Введи ставку в рублях целым числом больше нуля.",
                           "shifts": "Введи от 1 до 31 смены.", "hours": "Введи число часов от 0 до 24, например 10,5.",
                           "tips": "Введи сумму цифрами или нажми «Пропустить»."}[step])
            return
        s[step] = x
        s["step"] = STEPS[i+1]
    prompt(bot, con, uid, s)
    sessions[uid] = s
    if s["step"] == "done":
        bot.event(con, uid, "rate_result", s["prof"])


def callback(bot, con, uid, chat, data):
    if chat != uid or not allowed(bot, uid):
        return
    expire()
    parts = data.split(":")
    if len(parts) == 5 and parts[1] == "start" and button(bot, uid, *parts[2:]):
        if (bot.AN.waiting(con, uid) or bot.IV.waiting(con, uid) or bot.PO._get(con, uid).get("wait")
                or bot.pb_get(con, uid).get("wait") == "city"):
            bot.send(uid, "Сначала заверши текущий ввод, затем вернись к сравнению.")
            return
        s = dict(zip(("prof", "reg", "exp"), parts[2:]), step="unit")
        if not access(bot, con, uid, s):
            return
        bootstrap(con)
        prompt(bot, con, uid, s)
        sessions[uid] = s
        bot.event(con, uid, "rate_start", s["prof"])
    elif len(parts) == 3 and uid in sessions and sessions[uid].get("token") == parts[1]:
        s = sessions[uid]
        if parts[2] == "cancel":
            clear(uid)
            bot.send(uid, bot.welcome(con, uid), bot.home_kb(con, uid))
        elif access(bot, con, uid, s):
            advance(bot, con, uid, s, parts[2])
    else:
        bot.send(uid, "У этого вопроса уже есть ответ или время истекло. Продолжи с последнего сообщения или начни заново.",
                 bot.kb([[("К зарплатам", "salary:start")]]))


def message(bot, con, uid, text, message_id=None):
    expire()
    s = sessions.get(uid)
    if not s or s["step"] in ("locked", "done", "unit") or not text:
        return False
    if not allowed(bot, uid):
        clear(uid)
        return False
    if message_id and message_id <= s.get("last_id", 0):
        return True
    if not access(bot, con, uid, s):
        return True
    if text in ("back", "skip"):
        bot.send(uid, "Введи число или выбери кнопку.")
    else:
        advance(bot, con, uid, dict(s, last_id=message_id) if message_id else s, text)
    return True


def stats(con):
    snap = current(con)
    lines = ["📊 Сравнение ставок"]
    if snap:
        label = snap["issue"] or "весь архив"
        stamp = time.strftime("%d.%m.%Y", time.gmtime(snap["stamp"] + 10800))
        lines.append(f"{label} на {stamp} · медианы по всем уровням опыта")
    for k, title in (("rate_gate","Увидели предложение подписаться"), ("rate_start", "Начали"), ("rate_result", "Завершили")):
        n = con.execute("SELECT COUNT(DISTINCT user_id) FROM events WHERE type=?", (k,)).fetchone()[0]
        lines.append(f"{title} за всё время — {n}")
    answers = 0
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='rate_answers'").fetchone():
        answers = con.execute("SELECT COUNT(*) FROM rate_answers").fetchone()[0]
    lines.append(f"Добровольных ответов — {answers}")
    if not snap:
        return "\n".join(lines + ["Пока нет данных для сравнения."])
    for key, values in sorted(snap["groups"].items()):
        prof, reg, unit = key.split(":")
        n = len(values)
        rate = number(ZP._q([x[0] for x in values], .5)) + " ₽" if n >= max(5, ZP.MIN) else "мало данных"
        lines.append(f"{T.PROFESSIONS[prof]['name']} · {T.REGIONS[reg]} · {UNITS[unit]} — {rate} ({n})")
    return "\n".join(lines)
