"""Weekly market overview and private coverage diagnostics."""
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
from statistics import median
import time
import re
import delivery as DL

import reposts as RP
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


def collect(con, now, details=None, rejected=None):
    stop = datetime.fromtimestamp(now, PB.MSK).replace(hour=0,minute=0,second=0,microsecond=0)
    middle = stop - timedelta(days=7)
    start = middle - timedelta(days=7)
    posts = defaultdict(dict)
    rates = defaultdict(dict)
    for first,row,_ in RP.history(con,int(stop.timestamp())):
        if first < start.timestamp():
            continue
        week = int(first >= middle.timestamp())
        key = row["message_id"]
        roles = set(PB.row_profs(row)) | {o["prof"] for o in PB.structured_offers(row["text"] or "")}
        for role in roles.intersection(T.PROFESSIONS):
            for reg in REGIONS:
                r = PB.for_query(row,{"prof":role,"place":reg})
                if role not in PB.row_profs(r) or reg not in regions(r):
                    continue
                opened = not row["closed"] and not PB.offer_expired(r,now)
                posts[reg,role,week][key] = opened
                if details is not None and week and opened:
                    details[reg,role][key] = r
        # As in the salary index, keep past publications but exclude one-offs
        # and unclear pay. A post with multiple conflicting rates is not a sample.
        for r in PR.fixed_rates([row],None):
            value = ZP._value(r)
            if not value or value <= 0 or r["unit"] not in ZP.UNIT_TXT:
                continue
            for reg in regions(r):
                if key not in posts.get((reg,r["prof"],week),{}):
                    if rejected is not None:
                        rejected.add((key,reg,r["prof"]))
                    continue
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
             "Новые вакансии за предыдущие 7 дней → за последние 7 полных дней.",
             f"Медиана от {threshold} ставок одного типа. Изменение от {max(10,threshold)} в каждой неделе.",
             "Поднятия за 30 дней не учитываются повторно. Ниже — число ставок, медиана за последнюю неделю и её изменение. Разовые смены исключены из расчёта ставок. Для диапазона берём середину."]
    totals = [0,0,0]
    for reg,name in REGIONS.items():
        lines.extend(["",f"<b>{name}</b>"])
        for prof,p in T.PROFESSIONS.items():
            previous, recent = (posts[reg,prof,w] for w in (0,1))
            lines.append(f"{p['emoji']} {escape(p['name'])} · {len(previous)} → {len(recent)}")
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
                    if min(len(a),len(b))>=max(10,threshold):
                        trend = True
                        delta = current-round(median(a))
                        line += f" ({delta:+,} ₽)".replace(","," ") if delta else " (без изменения)"
                lines.append(line)
            totals[0] += bool(recent)
            totals[1] += ready
            totals[2] += trend
    lines.extend(["",f"Из {len(REGIONS)*len(T.PROFESSIONS)} пар «профессия и регион» за последнюю неделю",
                  f"Есть публикации — {totals[0]} · медиана — {totals[1]} · сравнение — {totals[2]}",
                  "Один пост может входить в несколько групп. Подробная проверка — /weekly аудит"])
    return "\n".join(lines)


def send_report(bot,con,msg):
    uid = msg.get("from",{}).get("id")
    chat = msg.get("chat") or {}
    if uid in bot.ADMIN_IDS and chat.get("type")=="private" and chat.get("id")==uid:
        args = msg.get("text","").lower().split()[1:]
        if args == ["аудит"]:
            return bot.send(uid,audit(bot,con))
        if args == ["пример"]:
            return preview(bot,con,uid)
        text = report(con)+"\n"+metrics(con,bot.ADMIN_IDS|bot.TESTER_IDS)+"\nПосмотреть сводку — /weekly пример"
        if len(text.encode("utf-16-le")) <= 7900:
            return bot.send(uid,text)
        left,right = text.split("\n\n<b>Московская область</b>")
        bot.send(uid,left)
        bot.send(uid,"<b>Московская область</b>"+right)


SCHEMA = """
CREATE TABLE IF NOT EXISTS weekly_subs(
 user_id INTEGER PRIMARY KEY, profession TEXT NOT NULL, region TEXT NOT NULL,
 active INTEGER NOT NULL, changed INTEGER NOT NULL);
"""
DAY = 86400


def active(con,uid):
    if con is None:
        return None
    return con.execute("SELECT * FROM weekly_subs WHERE user_id=? AND active=1",(uid,)).fetchone()


def label(prof,reg):
    return f"{escape(T.PROFESSIONS[prof]['name'])} · {REGIONS[reg]}"


def offer(con,uid,prof,reg):
    if prof not in T.PROFESSIONS or reg not in REGIONS or prof=="courier":
        return []
    sub = active(con,uid)
    if sub and (sub["profession"],sub["region"]) == (prof,reg):
        return [[("📈 Моя недельная сводка","wk:manage:full")]]
    return [[("📈 Получать обзор за неделю",f"wk:ask:{prof}:{reg}")]]


def snapshot(con,now):
    details = defaultdict(dict)
    return (*collect(con,now,details),details)


def card(bot,data,prof,reg,preview=False):
    _,mid,stop,posts,rates,details = data
    prev = len(posts[reg,prof,0])
    count = len(posts[reg,prof,1])
    if count < 3:
        return None
    opened = details[reg,prof]
    lines = [f"📈 <b>Обзор за неделю · {label(prof,reg)}</b>",
             f"{mid:%d.%m}–{stop-timedelta(days=1):%d.%m} · по публикациям канала","",
             f"Новых вакансий — <b>{count}</b>. Неделей ранее — {prev}."]
    entry = sum(row["noexp"]==1 and PB.parse_experience(
        row["offer_text"] if "offer_text" in row.keys() else row["text"])[0]==1
        for row in opened.values())
    if entry:
        lines.append(f"Можно без опыта — {entry}.")
    for unit,unit_name in ZP.UNIT_TXT.items():
        a,b = ([v for v in rates[reg,prof,unit,i].values() if v] for i in (0,1))
        if len(b)<max(5,ZP.MIN):
            continue
        value = round(median(b))
        lines += ["",f"💰 Медианная ставка — <b>{ZP.money(value)} ₽ {unit_name}</b>",
                  f"По {len(b)} "+bot.plural(len(b),"вакансии","вакансиям","вакансиям")+". Разовые смены в расчёт не входят."]
        if min(len(a),len(b))>=max(10,ZP.MIN):
            change = value-round(median(a))
            lines.append("За неделю без изменений." if not change else
                         f"На {ZP.money(abs(change))} ₽ "+("выше" if change>0 else "ниже")+", чем неделей ранее.")
    buttons = []
    if opened:
        buttons.append([("🔎 Посмотреть вакансии за неделю",f"wk:jobs:{prof}:{reg}:{int(stop.timestamp())}:0")])
    if not preview:
        buttons.append([("🔕 Отключить сводку",f"wk:off:{prof}:{reg}")])
    return "\n".join(lines),bot.kb(buttons) if buttons else None


def preview(bot,con,uid):
    data = snapshot(con,int(time.time()))
    for role in ("waiter","bar",*T.PROFESSIONS):
        for reg in REGIONS:
            result = card(bot,data,role,reg,True)
            if result:
                return bot.send(uid,*result)
    return bot.send(uid,"За семь полных дней нет групп с тремя новыми вакансиями.")


def show_jobs(bot,con,uid,prof,reg,end,page):
    now = int(time.time())
    if end>now or now-end>30*DAY or end<=0:
        return bot.send(uid,"Срок этой сводки истёк. Свежие вакансии можно посмотреть в канале.")
    matches = []
    for first,row,_ in RP.history(con,now+1):
        if not end-7*DAY <= first < end or row["closed"]:
            continue
        offer_row = PB.for_query(row,{"prof":prof,"place":reg})
        if prof in PB.row_profs(offer_row) and reg in regions(offer_row) and not PB.offer_expired(offer_row,now):
            matches.append(offer_row)
    if not matches:
        return bot.send(uid,"Вакансий для показа в этой сводке больше нет.")
    if page>=len(matches):
        page=0
    text=f"🔎 <b>{label(prof,reg)}</b>\nВакансии из сводки"
    for r in matches[page:page+7]:
        item = bot.vac_line(r)
        if len((text+item).encode("utf-16-le"))>7600:
            break
        text+="\n\n"+item
        page+=1
    kb=bot.kb([[("Ещё вакансии",f"wk:jobs:{prof}:{reg}:{end}:{page}")]]) if page<len(matches) else None
    bot.send(uid,text,kb)


def callback(bot,con,uid,mid,data,back=None):
    if not bot.get_user(con,uid):
        return
    sub = active(con,uid)
    bot.touch_user(con,uid)
    if data in ("wk:manage","wk:manage:full"):
        if not sub:
            return bot.edit(uid,mid,"Недельная сводка отключена.",bot.kb([bot.nav_row()]))
        prof,reg = sub["profession"],sub["region"]
        return bot.edit(uid,mid,f"📈 <b>Обзор за неделю · {label(prof,reg)}</b>\nПо понедельникам в 18:00 МСК, если появилось хотя бы три вакансии.",
                        bot.kb([[("🔕 Отключить сводку",f"wk:off:{prof}:{reg}")],bot.nav_row("nav:full:"+prof if data!="wk:manage" else None)]))
    parts=data.split(":")
    if len(parts)<4:
        return
    _,action,prof,reg,*args=parts
    if prof not in T.PROFESSIONS or reg not in REGIONS:
        return
    key=prof+":"+reg
    if action=="jobs" and len(args)==2 and all(x.isdigit() and len(x)<=10 for x in args):
        if args[1]=="0" and uid not in bot.ADMIN_IDS|bot.TESTER_IDS:
            bot.event(con,uid,"weekly_open",key+":"+args[0])
        return show_jobs(bot,con,uid,prof,reg,int(args[0]),int(args[1]))
    if action=="ask":
        note = "\n\nЭта сводка заменит текущую — "+label(sub["profession"],sub["region"])+"." if sub else ""
        return bot.edit(uid,mid,f"📈 <b>Обзор за неделю · {label(prof,reg)}</b>\n\n"
                        "По понедельникам в 18:00 МСК пришлю число новых вакансий и ссылки на публикации. "
                        "Если ставок достаточно, покажу медиану и её изменение.\n\n"
                        "Если за неделю меньше трёх новых вакансий, пропущу выпуск. "
                        "Отключить можно одним нажатием. Персональная рассылка останется без изменений."+note,
                        bot.kb([[("✅ Получать сводку","wk:on:"+key)],bot.nav_row("nav:full:"+prof)]))
    if action=="no":
        return bot.edit(uid,mid,"Настройки оставил без изменений.",bot.kb([bot.nav_row()]))
    if action not in ("on","off"):
        return
    same = sub and (sub["profession"],sub["region"])==(prof,reg)
    if back != "nav:full:" + prof:
        back = None
    if action=="off" and not same:
        return bot.edit(uid,mid,"Эта сводка уже отключена.",bot.kb([bot.nav_row(back)]))
    if action=="on" and same:
        return bot.edit(uid,mid,"Этот обзор уже подключён.",bot.kb([[("🔕 Отключить сводку","wk:off:"+key)],bot.nav_row("nav:full:"+prof)]))
    ts=int(time.time())
    with con:
        con.execute("INSERT OR REPLACE INTO weekly_subs VALUES(?,?,?,?,?)",(uid,prof,reg,int(action=="on"),ts))
        con.execute("INSERT INTO events VALUES(?,?,?,?)",(ts,uid,"weekly_"+action,key))
    if action=="on":
        return bot.edit(uid,mid,f"✅ Недельная сводка подключена.\n{label(prof,reg)} · по понедельникам в 18:00 МСК.",
                        bot.kb([[("🔕 Отключить сводку","wk:off:"+key)],bot.nav_row("nav:full:"+prof)]))
    return bot.edit(uid,mid,"🔕 Недельная сводка отключена. Остальные настройки сохранены.",bot.kb([bot.nav_row(back)]))


def tick(bot,con):
    now=int(time.time())
    clock=datetime.fromtimestamp(now,PB.MSK)
    if clock.weekday()!=0 or clock.hour!=18:
        return
    issue=int(clock.replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    data=None
    def deliver(db,uid):
        nonlocal data
        sub=active(db,uid)
        if not sub or bot.pending_blocked(db,uid) or DL.seen(db,"weekly",uid,issue):
            return
        if data is None:
            data=snapshot(db,now)
        result=card(bot,data,sub["profession"],sub["region"])
        if not result or not DL.claim(db,"weekly",uid,[issue]):
            return
        try:
            bot.send(uid,*result)
        except bot.TgUncertain:
            DL.record_uncertain(db,"weekly",uid,[issue])
        except bot.TgError as exc:
            DL.release(db,"weekly",uid,[issue])
            if isinstance(exc,bot.TgBlocked) or DL.terminal(exc):
                with db:
                    db.execute("UPDATE weekly_subs SET active=0 WHERE user_id=?",(uid,))
                return
            raise
        else:
            DL.finish(db,"weekly",uid,[issue],"sent")
            db.commit()
    DL.run_slot(con,"weekly",str(issue),"weekly_slot","weekly_subs","weekly_subs",deliver)


def metrics(con,excluded=()):
    active_count=sum(uid not in excluded for uid, in con.execute(
        "SELECT user_id FROM weekly_subs WHERE active=1"))
    sent=sum(n for uid,n in con.execute("""SELECT user_id,count(*) FROM mail_delivery
        WHERE kind='weekly' AND status='sent' GROUP BY user_id""") if uid not in excluded)
    counts=defaultdict(set)
    for uid,kind in con.execute("""SELECT DISTINCT user_id,type FROM events
            WHERE type IN ('weekly_on','weekly_off','weekly_open')"""):
        if uid not in excluded:
            counts[kind].add(uid)
    return (f"\n<b>Сводка за всё время · без админов и тестировщиков</b>\n"
            f"Подключали {len(counts['weekly_on'])} · отключали {len(counts['weekly_off'])} · сейчас {active_count}\n"
            f"Выпусков отправлено {sent} · нажали кнопку вакансий {len(counts['weekly_open'])} чел.")


def audit(bot,con,now=None):
    """Explain old vs new counters. Candidate pairs are advisory only."""
    now=int(time.time()) if now is None else now
    rows=con.execute("""SELECT v.*,p.text,p.closed FROM vac v JOIN posts p USING(message_id)
        WHERE v.date<=? AND coalesce(v.kind,'vacancy')='vacancy' ORDER BY v.date,v.message_id""",(now,)).fetchall()
    old=con.execute("SELECT count(*) FROM posts WHERE closed=0").fetchone()[0]
    groups=list(RP.history(con,now+1))
    closed=sum(bool(r["closed"]) for r in rows)
    extras=old-len(rows)+closed
    rejected=set()
    collect(con,now,rejected=rejected)
    lines=["🔍 <b>Проверка базы</b>",f"По прежнему правилу · {old} постов без пометки о закрытии",
           f"Из них без записи вакансии — {extras}",
           f"Публикаций с пометкой о закрытии — {closed}",
           f"Всего публикаций вакансий — {len(rows)} · повторов — {len(rows)-len(groups)}",
           f"Итого без повторов — {len(groups)}","",
           f"Ставки вне своей группы за две недели — {len(rejected)}. В расчёт не вошли."]
    def link(n):
        return f'<a href="{bot.post_link(n)}">№{n}</a>'
    for n,reg,role in sorted(rejected)[:6]:
        lines.append(f"{link(n)} · {label(role,reg)}")
    recent=now-7*DAY
    confirmed=sum(r["date"]>=recent for r in rows)-sum(first>=recent for first,_,_ in groups)
    lines.extend(["",f"<b>Повторные публикации за 7 дней — {confirmed}</b>"])
    candidates=[]
    previous=[]
    for r in rows:
        if r["date"]<recent-RP.WINDOW:
            continue
        text=r["text"] or ""
        words=set(x for block in RP.normalized(text) for x in block if len(x)>1)
        contacts=set(re.findall(r"@[a-z0-9_]{4,}|(?:\+7|8)(?:[ ()–‑-]*\d){10}",text.casefold()))
        contacts={c if c.startswith("@") else re.sub(r"\D","",c)[-10:] for c in contacts}
        contacts-={"@delaidelojob","@delaijobchat","@delaidelo24bot"}
        roles=set(PB.row_profs(r))
        if r["date"]>=recent:
            best=None
            for oldrow,other,handles,oldroles in reversed(previous):
                if r["date"]-oldrow["date"]>=RP.WINDOW:
                    break
                if not roles.intersection(oldroles):
                    continue
                if RP.key(r)==RP.key(oldrow):
                    best=None
                    break
                similarity=len(words & other)/max(1,len(words | other))
                shared=bool(contacts & handles)
                if (shared and similarity>=0.25) or (similarity>=0.65 and len(words & other)>=6):
                    score=similarity+shared
                    if not best or score>best[0]:
                        best=(score,oldrow["message_id"],r["message_id"],shared)
            if best:
                candidates.append(best)
        previous.append((r,words,contacts,roles))
    lines.append(f"Возможные поднятия — {len(candidates)}. Автоматически не объединялись.")
    for _,a,b,shared in sorted(candidates,reverse=True)[:10]:
        lines.append(f"{link(a)} → {link(b)} · "+("общий контакт, похожий текст" if shared else "похожий текст"))
    return "\n".join(lines)
