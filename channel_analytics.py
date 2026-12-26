"""Private, on-demand editorial reports. No scheduler or channel sends."""
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
import json
import os
import re
import secrets
import time

import podbor as PB
import reposts as RP
import texts as T

TOPICS = {
    "roles": ("📊 Спрос по профессиям", "📊 Кого чаще искали в общепите"),
    "schedule": ("📅 Графики работы", "📅 Графики в вакансиях общепита"),
    "bonus": ("💸 Проценты и премии", "💸 Доплаты в вакансиях общепита"),
    "entry": ("🎓 Работа без опыта", "🎓 Где готовы брать без опыта"),
    "part": ("⏰ Подработка", "⏰ Подработка и разовые смены"),
    "geo": ("📍 География вакансий", "📍 Города с наибольшим числом объявлений"),
}
MIN_POSTS = 5
PAGE = 12


def supplements(text):
    for line in text.lower().splitlines():
        if re.search(r"без (?:чаев|процент|прем|бонус)|(?:чаев\w*|преми\w*|бонус\w*|процент\w*) (?:нет|не )", line):
            continue
        kinds = (PB.parse_bonus_kind(line) or "").split(",")
        if "tips" in kinds and re.search(r"чаев|\+\s*ча[йи]\b", line):
            yield "Чаевые"
        if "pct" in kinds and re.search(r"(?:%|процент\w*)\s*(?:от|с |за |продаж)|\+\s*(?:\d+[.,]?\d*\s*)?(?:%|процент)", line):
            yield "Процент"
        if "prem" in kinds:
            yield "Бонусы и премии"


def labels(row, topic):
    text = row["text"] or ""
    offers = PB.structured_offers(text)
    roles = set(PB.row_profs(row)) | {o["prof"] for o in offers}
    roles &= T.PROFESSIONS.keys()
    def role_name(role):
        p = T.PROFESSIONS[role]
        return p["emoji"] + " " + p["name"]

    if topic == "roles":
        return {role_name(r) for r in roles}
    if topic == "geo":
        cities = set(PB.row_cities(row))
        if row["geo_source"] != "manual":
            for o in offers:
                cities.update(o["cities"])
        return {c.strip() for c in cities if c and c.strip()}
    terms = "\n".join(line for line in text.splitlines()
                      if not line.lstrip().startswith(("📍", "📩", "📝", "#")))
    if topic == "bonus":
        return set(supplements(terms))
    if topic == "schedule":
        options = set(PB.parse_schedule_options(terms))
        return {PB.SCHEDULES[x] for x in options if x != "parttime"}

    def qualifies(body):
        if topic == "entry":
            return PB.parse_experience(body)[0] == 1
        return ("parttime" in PB.parse_schedule_options(body)
                and not re.search(r"без подработ|не подработ|подработ\w* (?:нет|не )", body, re.I))

    if len(roles) == 1 and len(offers) <= 1 and not any(o.get("pay_heads", 0) > 1 for o in offers):
        return {role_name(next(iter(roles)))} if qualifies(terms) else set()
    # Only use terms explicitly attached to a role in a multi-role post.
    selected = set()
    active = None
    for line in terms.splitlines():
        heads = PB.heading_roles(line)
        if heads:
            active = heads[0] if len(heads) == 1 and heads[0] in roles else None
            if active and qualifies(line):
                selected.add(role_name(active))
            if PB.PAY_DELIM.search(line):
                active = None  # terms after adjacent pay headings may be shared
        elif re.match(r"^[^\w]*(?:для всех|общие|кассир|стажёр|менеджер)\b", line, re.I):
            active = None
        elif active and qualifies(line):
            selected.add(role_name(active))
    return selected


def build(con, topic, now=None):
    stop = datetime.fromtimestamp(time.time() if now is None else now, PB.MSK).replace(
        hour=0, minute=0, second=0, microsecond=0)
    start = stop - timedelta(days=30)
    groups = defaultdict(list)
    total = matched = 0
    for first, row, _ in RP.history(con, int(stop.timestamp())):
        if first < start.timestamp():
            continue
        total += 1
        names = labels(row, topic)
        matched += bool(names)
        for label in names:
            groups[label].append(row["message_id"])
    context = {
        "roles": "искали сотрудников по профессиям из списка ниже",
        "schedule": "мы смогли определить график работы",
        "entry": "работодатели прямо указали, что готовы взять новичков",
        "part": "предлагали подработку, подмену или разовую смену",
        "bonus": "работодатели упомянули чаевые, проценты или премии",
        "geo": "мы смогли определить город",
    }
    intro = f"В {matched} из {total} объявлений канала {context[topic]}."
    if topic == "roles":
        intro = f"За 30 дней в канале вышло объявлений о работе — {total}. Ниже — число публикаций по профессиям."
    lines = [TOPICS[topic][1], f"{start:%d.%m.%Y}–{stop-timedelta(days=1):%d.%m.%Y}", "", intro, ""]
    ordered = sorted(groups, key=lambda x: (-len(groups[x]), x))
    for label in ordered[:10]:
        lines.append(f"{label} — {len(groups[label])}")
    if len(ordered) > 10:
        lines.append("Показаны первые 10 групп.")
    lines += ["", "Поднятия за 30 дней учитывали один раз."]
    if sum(map(len, groups.values())) > matched:
        lines.append("Одно объявление могло попасть в несколько групп.")
    return dict(text="\n".join(lines), groups=[[x, groups[x]] for x in ordered],
                matched=matched, total=total, token=secrets.token_hex(5))


def show(bot, con, uid, chat, mid, parts):
    if uid not in bot.ADMIN_IDS or chat != uid or not bot.PO.enabled():
        return
    key = f"analytics_preview:{uid}"
    def render(text, rows):
        bot.edit(chat, mid, text, bot.kb(rows))

    if not parts:
        rows = [[(title, "ca:" + code)] for code, (title, _) in TOPICS.items()]
        notice = ("\n🔔 Напоминание по пятницам в 10:00 МСК подключено для тебя."
                  if uid == owner_id(bot) else "")
        return render("📊 <b>Аналитика канала</b>\n\n30 полных дней по МСК. Выбери тему для предпросмотра." + notice,
                      rows + [[("🏠 В меню", "home:start")]])
    action = parts[0]
    if action in TOPICS:
        data = build(con, action)
        with con:
            con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)",
                        (key, json.dumps(data, ensure_ascii=False)))
    else:
        saved = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        data = json.loads(saved[0]) if saved else {}
        if len(parts) < 2 or not data or data["token"] != parts[1]:
            return render("Этот отчёт устарел. Выбери тему заново.", [[("⬅️ К темам", "ca")]])
    token = data["token"]
    enough = data["matched"] >= MIN_POSTS
    if action == "edit" and enough:
        current = bot.PO._get(con, uid)
        if (current.get("text") or current.get("wait") or uid in bot.PO._button_edits
                or bot.PO._qedit_get(con, uid) or bot.PO._has_wait_q(con, uid)):
            return bot.send(chat, "Уже есть черновик или незавершённая правка. Заверши их перед созданием поста.")
        text = data["text"]
        entities = [{"type": "bold", "offset": 0, "length": len(text.splitlines()[0].encode("utf-16-le")) // 2}]
        draft = dict(kind="button", analytics=True, original=text, original_entities=entities,
                     text=bot.PO.entities_html(text, entities))
        if bot.PO._save_original_preview(con, uid, chat, draft):
            with con:
                con.execute("DELETE FROM state WHERE key=?", (key,))
            render("Пост передан в редактор. В канал ничего не отправлено.", [[("⬅️ К темам", "ca")]])
        return
    if action == "sources":
        entries = [(name, n) for name, ids in data["groups"] for n in ids]
        page = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 0
        pages = max(1, (len(entries) + PAGE - 1) // PAGE)
        page = min(page, pages - 1)
        lines = [f"<b>Источники по группам</b> · {page+1}/{pages}"]
        for name, n in entries[page*PAGE:(page+1)*PAGE]:
            lines.append(f'{escape(name)} · <a href="{escape(bot.post_link(n))}">№{n}</a>')
        nav = [(label, f"ca:sources:{token}:{i}") for label, i in [("◀️", page-1), ("▶️", page+1)] if 0 <= i < pages]
        return render("\n".join(lines), ([nav] if nav else []) + [[("⬅️ К отчёту", "ca:view:" + token)]])
    rows = []
    text = escape(data["text"])
    if enough:
        rows.append([("📝 В редактор", "ca:edit:" + token)])
    else:
        text = (f"⚠️ Для поста нужно хотя бы {MIN_POSTS} объявлений по теме. "
                f"Нашлось {data['matched']} из {data['total']}.")
    if data["matched"]:
        rows.append([("🔎 Проверить источники", f"ca:sources:{token}:0")])
    render(text, rows + [[("⬅️ К темам", "ca")]])


def owner_id(bot):
    raw = os.getenv("SCHOOL_OWNER_ID", "").strip()
    if raw.isascii() and raw.isdigit() and len(raw) <= 20:
        uid = int(raw)
        if uid > 0 and uid in bot.ADMIN_IDS:
            return uid
    return None


def tick(bot, con, now=None):
    """Claim once before sending. Never broadcast or retry uncertain sends."""
    now = int(time.time() if now is None else now)
    clock = datetime.fromtimestamp(now, PB.MSK)
    if clock.weekday() != 4 or clock.hour < 10 or not bot.PO.enabled():
        return
    uid = owner_id(bot)
    if not uid:
        return
    key = f"analytics_friday:{clock.date()}"
    row = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    if row and (not row[0].isdigit() or int(row[0]) > now):
        return
    with con:
        if row:
            claim = con.execute("UPDATE state SET value='claimed' WHERE key=? AND value=?", (key, row[0]))
        else:
            claim = con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?,'claimed')", (key,))
    if not claim.rowcount:
        return
    try:
        bot.send(uid, "📊 <b>Пятница · пора публиковать аналитику</b>\n\n"
                 "Выбери тему, проверь цифры и подготовь пост для канала.",
                 bot.kb([[("📊 Открыть аналитику", "ca")]]))
    except (bot.TgUncertain, bot.TgBlocked):
        raise
    except bot.TgError:
        with con:
            con.execute("UPDATE state SET value=? WHERE key=?", (str(now + 1800), key))
        raise
