"""Private, read-only coverage check for two completed seven-day periods."""
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
from statistics import median
import time

import podbor as PB
import publication_rates as PR
import texts as T
import zp as ZP

REGIONS = {"msk":"Москва", "mo":"Московская область"}


def regions(row):
    cities = PB.row_cities(row)
    if PB.MOSCOW in cities:
        yield "msk"
    if any(c and c != PB.MOSCOW for c in cities):
        yield "mo"


def collect(con, now):
    stop = datetime.fromtimestamp(now, PB.MSK).replace(hour=0,minute=0,second=0,microsecond=0)
    middle = stop - timedelta(days=7)
    start = middle - timedelta(days=7)
    posts = defaultdict(dict)
    rates = defaultdict(dict)
    source = con.execute("""SELECT v.*,p.text,p.closed FROM vac v JOIN posts p USING(message_id)
        WHERE v.date>=? AND v.date<? AND coalesce(v.kind,'vacancy')='vacancy'
        ORDER BY v.date DESC,v.message_id DESC""",(int(start.timestamp()),int(stop.timestamp())))
    for row in source:
        week = int(row["date"] >= middle.timestamp())
        key = PB.search_dup_key(row)
        roles = set(PB.row_profs(row)) | {o["prof"] for o in PB.structured_offers(row["text"] or "")}
        for role in roles.intersection(T.PROFESSIONS):
            r = PB.for_query(row,{"prof":role,"place":"any"})
            if role not in PB.row_profs(r):
                continue
            for reg in regions(r):
                posts[reg,role,week].setdefault(key, not row["closed"] and not PB.offer_expired(r,now))
        # As in the salary index, keep past publications but exclude one-offs
        # and unclear pay. A post with multiple conflicting rates is not a sample.
        for r in PR.fixed_rates([row],None):
            value = ZP._value(r)
            if not value or value <= 0 or r["unit"] not in ZP.UNIT_TXT:
                continue
            for reg in regions(r):
                group = rates[reg,r["prof"],r["unit"],week]
                if key in group and group[key] != value:
                    group[key] = None
                else:
                    group[key] = value
    return start,middle,stop,posts,rates


def report(con, now=None):
    now = int(time.time()) if now is None else now
    start,mid,stop,posts,rates = collect(con,now)
    threshold = max(5,ZP.MIN)
    def span(a,b):
        return f"{a:%d.%m}–{b-timedelta(days=1):%d.%m}"
    lines = ["📊 <b>Недельная сводка · проверка данных</b>",
             f"{span(start,mid)} → {span(mid,stop)} · МСК",
             "Публикации за предыдущие 7 дней → за последние 7 полных дней (из них открыты сейчас).",
             f"Для сравнения нужно хотя бы {threshold} ставок одного типа в каждой неделе.",
             "Ниже — число ставок, медиана за последнюю неделю и её изменение. Разовые смены исключены из расчёта ставок. Для диапазона берём середину."]
    totals = [0,0,0]
    for reg,name in REGIONS.items():
        lines.extend(["",f"<b>{name}</b>"])
        for prof,p in T.PROFESSIONS.items():
            previous, recent = (posts[reg,prof,w] for w in (0,1))
            lines.append(f"{p['emoji']} {escape(p['name'])} · {len(previous)} → {len(recent)} ({sum(recent.values())})")
            ready = trend = False
            for unit,label in ZP.UNIT_TXT.items():
                a,b = ([v for v in rates[reg,prof,unit,w].values() if v] for w in (0,1))
                if not a and not b:
                    continue
                line = f"  {label} · {len(a)} → {len(b)}"
                if len(b)>=threshold:
                    ready = True
                    current = round(median(b))
                    line += f" · {ZP.money(current)} ₽"
                    if len(a)>=threshold:
                        trend = True
                        delta = current-round(median(a))
                        line += f" ({delta:+,} ₽)".replace(","," ") if delta else " (без изменения)"
                lines.append(line)
            totals[0] += bool(recent)
            totals[1] += ready
            totals[2] += trend
    lines.extend(["",f"Из {len(REGIONS)*len(T.PROFESSIONS)} пар «профессия и регион» за последнюю неделю",
                  f"Есть публикации — {totals[0]} · медиана — {totals[1]} · сравнение — {totals[2]}",
                  "Один пост может входить в несколько групп. Пользователям сводка не отправляется."])
    return "\n".join(lines)


def send_report(bot,con,msg):
    uid = msg.get("from",{}).get("id")
    chat = msg.get("chat") or {}
    if uid in bot.ADMIN_IDS and chat.get("type")=="private" and chat.get("id")==uid:
        text = report(con)
        if len(text.encode("utf-16-le")) <= 7900:
            return bot.send(uid,text)
        left,right = text.split("\n\n<b>Московская область</b>")
        bot.send(uid,left)
        bot.send(uid,"<b>Московская область</b>"+right)
