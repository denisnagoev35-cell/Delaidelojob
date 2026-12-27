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
    """Freeze the shortest adequate window per Moscow profession and pay unit."""
    groups = {}
    stamp = int(time.time())
    for prof in ZP.EXTRA:
        for row in ZP.rows(con, prof, days=None):
            r = row if "offer_text" in row else PB.for_query(row, {"prof": prof})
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
            hours = offer_hours(r) if unit in ("shift", "hour") else None
            age = max(0, stamp - row["date"])
            for reg in regions:
                if issue and reg != "msk" and age > ZP.DAYS * 86400:
                    continue
                key = f"{prof}:{reg}:{unit}"
                groups.setdefault(key, []).append([value, entry, False, age])
                if hours:
                    target, equivalent = ("hour", value / hours) if unit == "shift" else ("shift", value * hours)
                    groups.setdefault(f"{prof}:{reg}:{target}", []).append([equivalent, entry, True, age])
    windows = {}
    for key, rows in groups.items():
        days = 0
        if issue:
            for d in (ZP.DAYS, 60, 90):
                if ":mo:" in key or sum(r[3] <= d * 86400 for r in rows) >= max(5, ZP.MIN):
                    days = d
                    break
        windows[key] = days
        groups[key] = [r[:3] for r in rows if not days or r[3] <= days * 86400]
    return {"stamp": stamp, "issue": issue, "groups": groups, "windows": windows}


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
            if snap.get("windows", {}).get(key, 0) not in (0, ZP.DAYS, 60, 90):
                return False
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
        old = current(con)
        if old and not old["issue"] and "windows" not in old:
            # Upgrade only the initial archive. Never replace a published issue on restart.
            snap = prepare(con)
            if valid(snap):
                con.execute("UPDATE state SET value=? WHERE key=?", (json.dumps(snap), KEY))
                con.commit()
        elif not old and not con.execute("SELECT 1 FROM state WHERE key=?", (KEY,)).fetchone():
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


def window(snap, key):
    days = snap.get("windows", {}).get(key, ZP.DAYS if snap["issue"] else 0)
    return f"{days} дней" if days else "весь архив"


def period_label(s, snap):
    date = time.strftime("%d.%m.%Y", time.gmtime(snap["stamp"] + 10800))
    period = window(snap, f"{s['prof']}:{s['reg']}:{s['unit']}")
    return f"весь архив на {date}" if period == "весь архив" else f"{period} на {date}"


def moscow_available(s, snap):
    minimum = max(5, ZP.MIN)
    return (s["reg"] == "mo" and len(sample(snap, s)[0]) < minimum
            and len(sample(snap, dict(s, reg="msk"))[0]) >= minimum)


def report(s, snap):
    region = T.REGIONS[s["reg"]]
    where = "Москве" if s["reg"] == "msk" else "Московской области"
    whose = "Москвы" if s["reg"] == "msk" else "Московской области"
    comparison_region = "с Москвой" if s["reg"] == "msk" else "с Московской областью"
    rate, hours, shifts = s["rate"], s["hours"], s["shifts"]
    unit = s["unit"]
    name = T.PROFESSIONS[s["prof"]]["name"]
    monthly_hours = f"{hours * shifts:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    length = f"{hours:g}".replace(".", ",")
    lines = ["📊 <b>Твоя ставка и рынок</b>", f"{name} · {T.REGIONS[s['reg']]} · {T.EXPERIENCE[s['exp']]}",
             f"{length} ч × {shifts} смен = {monthly_hours} ч в месяц", "",
             "⏱ <b>Сколько стоит твоё время</b>"]
    for target, label in (("hour", "в час"), ("shift", "за смену"), ("month", "в месяц")):
        amount = converted(s, target)["rate"]
        value = f"{number(amount)} ₽ {label}"
        lines.append(f"<b>{value}</b> · твоя ставка" if target == unit else "≈ " + value)
    if s.get("tips"):
        total = rate + converted(dict(s, rate=s["tips"], unit="shift"), unit)["rate"]
        lines.append(f"С доплатами — около {number(total)} ₽ {ZP.UNIT_TXT[unit]}.")
    lines += ["", f"📍 <b>Сравнение {comparison_region} · {UNITS[unit].lower()}</b>"]
    observations, level = sample(snap, s)
    values = [r[0] for r in observations]
    n = len(values)
    share = "Я проверил ставку по вакансиям HoReCa. Сравни свою в «Делай Дело JOB»."
    if n < max(5, ZP.MIN):
        lines += [f"В {where} пока мало данных для сравнения ({n} из {max(5, ZP.MIN)})."]
    else:
        med = ZP._q(values, .5)
        diff = round(rate - med, 8)
        pct = abs(diff) * 100 / med
        label = "ниже" if diff < 0 else "выше"
        percent = f"{pct:.1f}".replace(".", ",").removesuffix(",0") if pct >= .05 else "менее 0,1"
        verdict = f"{label} медианы на {percent}%" if diff else "на уровне медианы"
        higher_count = sum(round(v - rate, 8) > 0 for v in values)
        lines += [f"Медиана по {where} — <b>{number(med)} ₽ {ZP.UNIT_TXT[unit]}</b>",
                  f"Твоя ставка {verdict}.",
                  f"Ставки выше твоей в архиве — {higher_count} из {n} ({higher_count/n:.0%})."]
        if diff:
            lines.append(f"Разница — ≈ {number(abs(diff))} ₽ {ZP.UNIT_TXT[unit]}.")
        lines += ["", f"{region} · {period_label(s, snap)} · {level}.",
                  "В статистику входят и закрытые вакансии.",
                  "Сравниваем предложения без чаевых и процентов. Для вилки берём середину, для одной границы — её значение."]
        if unit == "shift":
            lines.append("Смены у работодателей могут отличаться по длительности.")
        elif unit == "month":
            lines.append("Графики у работодателей могут отличаться.")
        share = f"Моя ставка {verdict} по вакансиям {whose} ({name}). А твоя?"
    if snap and n < max(5, ZP.MIN):
        lines.append(f"{region} · {period_label(s, snap)}.")
    if unit != "hour" and snap:
        hourly = converted(s, "hour")
        sample_h, group_h = sample(snap, hourly)
        if len(sample_h) >= max(5, ZP.MIN):
            med_h = ZP._q([r[0] for r in sample_h], .5)
            delta = round(hourly["rate"] - med_h, 8)
            relation = "выше" if delta > 0 else "ниже"
            diff_h = f"{relation} на {number(abs(delta))} ₽/ч" if abs(delta) >= .5 else "на уровне медианы"
            lines += ["", f"🕐 <b>За час в {where}</b> · медиана {number(med_h)} ₽/ч",
                      f"Твоя ставка без доплат {diff_h}.",
                      f"Вакансий: {len(sample_h)} · {period_label(hourly, snap)} · {group_h}."]
    lines.append("\nСумму твоей ставки в сообщение для друзей не включаем.")
    return "\n".join(lines), share


def matching_jobs(bot, con, s):
    q = dict(prof=s["prof"], place="msk" if s["reg"] == "msk" else "any",
             exp=s["exp"], schedule="any", salary=0)
    exact, _ = PB.match(con, q)
    out = []
    for r, _ in exact:
        if s["reg"] == "mo" and not any(c != PB.MOSCOW for c in PB.row_cities(r)):
            continue
        if dict(r).get("salary_conflict") or PB.row_profs(r) != [s["prof"]]:
            continue
        hours = offer_hours(r) if {s["unit"], r["unit"]} == {"hour","shift"} else None
        if not hours and r["unit"] != s["unit"]:
            continue
        floor = r["sal_min"] or 0
        if hours:
            floor = floor / hours if s["unit"] == "hour" else floor * hours
        if floor <= s["rate"]:
            continue
        title = html.escape(bot.vac_title(r["text"], title=r["title"]))
        out.append(f'<a href="{bot.post_link(r["message_id"])}">{title}</a> · {html.escape(PB.salary_str(r))}')
        if len(out) == 5:
            break
    return out


def check_jobs(bot, con, s):
    try:
        return matching_jobs(bot, con, s)
    except Exception:
        log.exception("Could not check current vacancies")
        return None


def jobs_status(s, jobs):
    if jobs is None:
        return "Не удалось проверить открытые вакансии. Попробуй ещё раз чуть позже."
    return ("🔎 За последние 7 дней открытых вакансий под твои условия "
            f"с подтверждённой ставкой выше {number(s['rate'])} ₽ {ZP.UNIT_TXT[s['unit']]} пока не нашлось. "
            "Следи за новыми предложениями в канале.")


def higher(bot, con, s):
    jobs = check_jobs(bot, con, s)
    if jobs:
        return "🔎 <b>Ставки выше твоей за последние 7 дней</b>\n\n" + "\n\n".join(jobs)
    snap = current(con)
    observations, _ = sample(snap, s)
    title = f"{T.PROFESSIONS[s['prof']]['name']} · {T.REGIONS[s['reg']]}"
    if len(observations) >= max(5, ZP.MIN):
        med = ZP._q([r[0] for r in observations], .5)
        where = "Москве" if s["reg"] == "msk" else "Московской области"
        title += (f"\n\n{number(med)} ₽ {ZP.UNIT_TXT[s['unit']]} — медиана по {where} "
                  f"({period_label(s, snap)}). В расчёт входят и закрытые вакансии.")
    return title + "\n\n" + jobs_status(s, jobs)


def clear(uid):
    sessions.pop(uid, None)


FIELDS = ("prof", "reg", "exp", "unit", "rate", "hours", "shifts", "tips")


def remember(con, uid, s):
    """Keep only the latest finished calculation, separate from voluntary answers."""
    data = {k: s[k] for k in FIELDS}
    data["saved"] = bool(s.get("saved"))
    data["revision"] = s["revision"]
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, ?)",
                (f"rate:last:{uid}", json.dumps(data)))


def last(con, uid):
    if con is None or uid is None:
        return None
    row = con.execute("SELECT value FROM state WHERE key=?", (f"rate:last:{uid}",)).fetchone()
    if row:
        try:
            data = json.loads(row[0])
            if (data["prof"] in ZP.EXTRA and data["reg"] in T.REGIONS and data["exp"] in T.EXPERIENCE
                    and data["unit"] in UNITS and type(data["rate"]) is int and 0 < data["rate"] < 10000000
                    and 0 < data["hours"] <= 24 and type(data["shifts"]) is int and 1 <= data["shifts"] <= 31
                    and (data["tips"] is None or type(data["tips"]) is int and 0 <= data["tips"] < 10000000)
                    and re.fullmatch("[0-9a-f]{16}", data["revision"])):
                return dict(data, step="done")
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    return None


def menu(bot, con, uid):
    if allowed(bot, uid) and last(con, uid):
        return [[("📊 Мой последний расчёт", "rc:last")]]
    return []


def expire():
    now = time.monotonic()
    for uid in list(sessions):
        if sessions[uid]["until"] <= now:
            clear(uid)


def screen(bot, uid, s, text, markup):
    mid = s.get("screen_id")
    sent = (bot.edit(uid, mid, text, markup, strict=True) if mid
            else bot.send(uid, text, markup))
    if isinstance(sent, dict) and sent.get("message_id"):
        mid = sent["message_id"]
        s["screen_id"] = mid
    if mid:
        # An edited prompt may be older than the latest manual input.
        s["last_id"] = max(s.get("last_id", 0), mid)


def access(bot, con, uid, s):
    member = bot.member(con, uid, 0)
    if member is True:
        return True
    # Forget any entered financial data. Keep only the route for a fresh start.
    action = "new" if s.get("restart") else "start"
    retry = "rc:last" if s.get("revision") else f"rc:{action}:{s['prof']}:{s['reg']}:{s['exp']}"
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
    rows.append(bot.nav_row(bot.parent_screen(con, uid, s.get("screen_id"), "rate")))
    screen(bot, uid, s, text, bot.kb(rows))
    if member is False:
        sessions[uid]["screen_id"] = s.get("screen_id")
    return False


def resume(bot, con, uid):
    s = sessions.get(uid)
    if s and s["step"] == "locked":
        clear(uid)
        if s["until"] > time.monotonic():
            callback(bot, con, uid, uid, s["retry"], s.get("screen_id"))


def prompt(bot, con, uid, s, error=None):
    step = s["step"]
    s["token"] = secrets.token_hex(4)
    s["until"] = time.monotonic() + TTL
    def cb(arg):
        return f"rc:{s['token']}:{arg}"
    rows = []
    if step == "prof":
        p, r, e = s["restart"]
        text = (f"Последний выбор — {T.PROFESSIONS[p]['name']} · {T.REGIONS[r]} · {T.EXPERIENCE[e]}.\n\n"
                "Оставить эти условия или выбрать профессию заново?")
        rows.append([("✅ Оставить эти условия", cb("keep"))])
        options = [(v["emoji"] + " " + v["name"], cb(k))
                   for k, v in T.PROFESSIONS.items() if k in ZP.EXTRA]
        rows.extend(options[i:i+2] for i in range(0, len(options), 2))
    elif step in ("reg", "exp"):
        text = "📊 Сравнение ставок · " + T.PROFESSIONS[s["prof"]]["name"]
        if step == "exp":
            text += " · " + T.REGIONS[s["reg"]]
        text += "\n\n"
        text += "С вакансиями какого региона сравнить твою ставку?" if step == "reg" else "Какой у тебя опыт в этой профессии?"
        choices = T.REGIONS if step == "reg" else T.EXPERIENCE
        options = [(title, cb(k)) for k, title in choices.items()]
        if step == "reg":
            rows.append(options)
        else:
            rows.extend([item] for item in options)
    elif step == "unit":
        text = "📊 <b>Сравним ставку с вакансиями канала</b>\n\nКак тебе платят на текущей работе? Я также покажу ставку за час, смену и месяц без доплат."
        text += "\n\nПоследний расчёт сохранится в твоём профиле. Его можно удалить в любой момент."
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
        if moscow_available(s, snap):
            rows.append([("📊 Сравнить с Москвой", cb("moscow"))])
        url = "https://t.me/share/url?" + urlencode({"url": f"https://t.me/{bot.BOT_USERNAME}?start=salary_compare", "text": share})
        if bot.podbor_allowed(uid):
            jobs = check_jobs(bot, con, s)
            if not jobs:
                text += "\n\n" + jobs_status(s, jobs)
            rows.append([("🔥 Вакансии со ставкой выше" if jobs else "🔄 Проверить новые вакансии",
                          "rc:jobs:" + s["revision"])])
        rows.append([("📤 Поделиться результатом", url)])
        if not s.get("saved"):
            text += "\n\nПо желанию добавь в статистику профессию, регион, опыт, ставку, график и доплаты без имени и Telegram ID."
            rows.append([("Добавить мои данные без имени", cb("save"))])
        else:
            text += "\n\n✅ Данные учтены без имени."
        rows.append([("✏️ Изменить ставку", cb("change")), ("🔄 Заново", f"rc:new:{s['prof']}:{s['reg']}:{s['exp']}")])
        rows.append([("🗑 Удалить мой расчёт", "rc:forget:" + s["revision"])])
        g = bot.GR.active(con, uid)
        full = bot.GR.key(g, "full") if g and g["prof"] == s["prof"] and g["exp"] else "f:" + s["prof"]
        if bot.parent_screen(con, uid, s.get("screen_id"), "rate") != "nav:full:" + s["prof"]:
            rows.append([("🔓 Полный разбор", full)])
    back = None
    if step in ("unit", "rate", "hours", "shifts", "tips"):
        text = f"{T.PROFESSIONS[s['prof']]['name']} · {T.REGIONS[s['reg']]}\n\n" + text
    if step == "done" or (step == "unit" and not s.get("restart")):
        g = bot.GR.active(con, uid)
        back = bot.parent_screen(con, uid, s.get("screen_id"), "rate")
        if g and g["prof"] == s["prof"]:
            back = bot.GR.key(g, "salary")
        elif not back and step == "unit":
            back = f"nav:result:{s['prof']}:{s['reg']}:{s['exp']}"
    elif step == "prof":
        previous = last(con, uid)
        back = "rc:result:" + previous["revision"] if previous else None
    elif step != "done":
        back = cb("back")
    rows.append(bot.nav_row(back))
    screen(bot, uid, s, (error + "\n\n" if error else "") + text, bot.kb(rows))


STEPS = ("prof", "reg", "exp", "unit", "rate", "hours", "shifts", "tips", "done")


def advance(bot, con, uid, s, value):
    step = s["step"]
    # Commit a new input step only after Telegram confirms the new prompt.
    if step != "done":
        s = s.copy()
    i = STEPS.index(step)
    if value == "back" and 0 < i < len(STEPS)-1:
        if s.pop("changing", False):
            callback(bot, con, uid, uid, "rc:last", s.get("screen_id"))
            return
        if step == "unit" and not s.get("restart"):
            return
        s["step"] = "prof" if step == "unit" and s.pop("kept", False) else STEPS[i-1]
    elif step == "prof" and value == "keep":
        s.update(zip(FIELDS[:3], s["restart"]))
        s.update(step="unit", kept=True)
    elif step in ("prof", "reg", "exp"):
        if value not in {"prof": ZP.EXTRA, "reg": T.REGIONS, "exp": T.EXPERIENCE}[step]:
            return
        s[step] = value
        s["step"] = STEPS[i+1]
    elif step == "unit":
        if value not in UNITS:
            return
        s.update(unit=value, step="rate")
    elif step == "done":
        if value == "moscow":
            snap = current(con)
            if not moscow_available(s, snap):
                return prompt(bot, con, uid, s)
            text, _ = report(dict(s, reg="msk"), snap)
            screen(bot, uid, s, "📍 Отдельное сравнение. Твой регион остаётся прежним.\n\n" + text,
                   bot.kb([bot.nav_row("rc:result:" + s["revision"])]))
            bot.event(con, uid, "rate_moscow_view", s["prof"])
        elif value == "change":
            changed = dict(s, step="rate", changing=True)
            prompt(bot, con, uid, changed)
            sessions[uid] = changed
        elif value == "jobs" and bot.podbor_allowed(uid):
            g = bot.GR.active(con, uid)
            jobs = (("🔎 Подобрать вакансии", bot.GR.key(g, "jobs"))
                    if g and g["prof"] == s["prof"]
                    else bot.search_button("rate", s["prof"], s["reg"], s["exp"]))
            rows = [[jobs],
                    [("⬅️ К расчёту", "rc:result:" + s["revision"]), ("🏠 В меню", "home:start")]]
            screen(bot, uid, s, higher(bot, con, s), bot.kb(rows))
        elif value == "save" and not s.get("saved"):
            record = [s[k] for k in FIELDS]
            con.execute("CREATE TABLE IF NOT EXISTS rate_answers(month TEXT, prof TEXT, region TEXT,"
                        "experience TEXT, unit TEXT, rate INTEGER, hours REAL, shifts INTEGER, tips INTEGER)")
            with con:
                con.execute("INSERT INTO rate_answers VALUES(?,?,?,?,?,?,?,?,?)",
                            (time.strftime("%Y-%m", time.gmtime(time.time()+10800)), *record))
                remember(con, uid, dict(s, saved=True))
            s["saved"] = True
            updated = s.copy()
            prompt(bot, con, uid, updated)
            sessions[uid] = updated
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
            error = {"rate": "Введи ставку в рублях целым числом больше нуля.",
                     "shifts": "Введи от 1 до 31 смены.", "hours": "Введи число часов от 0 до 24, например 10,5.",
                     "tips": "Введи сумму цифрами или нажми «Пропустить»."}[step]
            prompt(bot, con, uid, s, error)
            sessions[uid] = s
            return
        if s.get("changing") and x != s["rate"]:
            s["saved"] = False
        s[step] = x
        s["step"] = "done" if s.pop("changing", False) else STEPS[i+1]
    if s["step"] == "done":
        s["revision"] = secrets.token_hex(8)
    prompt(bot, con, uid, s)
    sessions[uid] = s
    if s["step"] == "done":
        with con:
            remember(con, uid, s)
        bot.event(con, uid, "rate_result", s["prof"])


def callback(bot, con, uid, chat, data, mid=None):
    if chat != uid or not allowed(bot, uid):
        return
    expire()
    parts = data.split(":")
    def show(text, markup=None):
        screen(bot, uid, {"screen_id": mid}, text, markup)
    if len(parts) == 3 and parts[1] == "jobs" and bot.podbor_allowed(uid):
        saved = last(con, uid)
        if not saved or saved["revision"] != parts[2]:
            show("Этот расчёт уже удалён или заменён.", bot.home_kb(con, uid))
        else:
            saved["screen_id"] = mid
            if access(bot, con, uid, saved):
                advance(bot, con, uid, saved, "jobs")
                if mid and sessions.get(uid, {}).get("screen_id") == mid:
                    clear(uid)
        return
    if len(parts) == 3 and parts[1] in ("forget", "delete"):
        saved = last(con, uid)
        if parts[1] == "forget" and saved and saved["revision"] == parts[2]:
            pending = dict(step="confirm_delete", revision=parts[2], screen_id=mid,
                           token=secrets.token_hex(8), until=time.monotonic() + TTL)
            screen(bot, uid, pending,
                   "🗑 <b>Удалить последний расчёт из профиля?</b>\n\n"
                   "Восстановить его не получится. Анкета и подписки сохранятся.",
                   bot.kb([[("Отмена", "rc:result:" + parts[2]),
                            ("Да, удалить", "rc:delete:" + pending["token"])]]))
            sessions[uid] = pending
            return
        if parts[1] == "delete":
            pending = sessions.get(uid, {})
            if (pending.get("step") != "confirm_delete" or pending.get("token") != parts[2]
                    or pending.get("screen_id") != mid):
                if not pending or pending.get("screen_id") != mid:
                    show("Подтверждение устарело. Ничего не удалено.", bot.home_kb(con, uid))
                return
            clear(uid)
            if saved and saved["revision"] == pending["revision"]:
                with con:
                    deleted = con.execute("DELETE FROM state WHERE key=? AND json_extract(value,'$.revision')=?",
                                          (f"rate:last:{uid}", pending["revision"])).rowcount
                if deleted:
                    show("✅ Расчёт удалён из профиля.\n\n" + bot.welcome(con, uid), bot.home_kb(con, uid))
                    return
        show("Этот расчёт уже удалён или заменён.", bot.home_kb(con, uid))
        return
    result = len(parts) == 3 and parts[1] == "result"
    if result or data == "rc:last" or (len(parts) == 5 and parts[1] in ("start", "new") and button(bot, uid, *parts[2:])):
        if (bot.AN.waiting(con, uid) or bot.IV.waiting(con, uid) or bot.PO._get(con, uid).get("wait")
                or bot.pb_get(con, uid).get("wait") == "city"):
            show("Сначала заверши текущий ввод, затем вернись к сравнению.",
                 bot.kb([[("Вернуться к сравнению", data)], [("🏠 В меню", "home:start")]]))
            return
        previous = last(con, uid)
        if result and (not previous or previous["revision"] != parts[2]):
            show("Этот расчёт уже удалён или заменён.", bot.home_kb(con, uid))
            return
        reopen = result or data == "rc:last" or (parts[1] == "start" and previous and
                   [previous[k] for k in FIELDS[:3]] == parts[2:])
        s = previous if reopen else dict(zip(FIELDS[:3], parts[2:]), step="unit")
        if parts[1] == "new":
            s.update(step="prof", restart=tuple(parts[2:]))
        if not s:
            show("Сохранённого расчёта пока нет.", bot.home_kb(con, uid))
            return
        s["screen_id"] = mid
        if not access(bot, con, uid, s):
            return
        bootstrap(con)
        prompt(bot, con, uid, s)
        sessions[uid] = s
        bot.event(con, uid, "rate_reopen" if reopen else "rate_start", s["prof"])
    elif len(parts) == 3 and uid in sessions and sessions[uid].get("token") == parts[1]:
        s = sessions[uid]
        if mid and s.get("screen_id") and mid != s["screen_id"]:
            return
        if parts[2] == "cancel":
            clear(uid)
            g = bot.GR.active(con, uid)
            if g:
                return bot.GR.home(bot, con, uid, mid, g)
            show(bot.welcome(con, uid), bot.home_kb(con, uid))
        elif access(bot, con, uid, s):
            advance(bot, con, uid, s, parts[2])
    elif not mid or sessions.get(uid, {}).get("screen_id") != mid:
        show("У этого вопроса уже есть ответ или время истекло. Продолжи с последнего сообщения или начни заново.",
             bot.kb([[("К зарплатам", "salary:start")], bot.nav_row()]))


def message(bot, con, uid, text, message_id=None):
    expire()
    s = sessions.get(uid)
    if not s or s["step"] in ("locked", "done", "unit", "prof", "reg", "exp", "confirm_delete") or not text:
        return False
    if not allowed(bot, uid):
        clear(uid)
        return False
    if message_id and message_id <= s.get("last_id", 0):
        return True
    if not access(bot, con, uid, s):
        return True
    if text in ("back", "skip"):
        retry = s.copy()
        prompt(bot, con, uid, retry, "Введи число или выбери кнопку.")
        sessions[uid] = retry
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
        lines.append(f"{T.PROFESSIONS[prof]['name']} · {T.REGIONS[reg]} · {UNITS[unit]} — {rate} ({n}) · {window(snap,key)}")
    return "\n".join(lines)
