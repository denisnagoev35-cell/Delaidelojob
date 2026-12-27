"""First-touch cohorts and observed channel membership for the MAX adapter."""
from collections import Counter, defaultdict
import html

DAY = 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS mx_membership(
 uid INTEGER PRIMARY KEY, baseline INTEGER, current INTEGER, observed INTEGER,
 joined INTEGER, first_left INTEGER, due INTEGER NOT NULL, failed INTEGER DEFAULT 0,
 day3 INTEGER, day7 INTEGER, seen_member INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS mx_membership_due ON mx_membership(due);
CREATE TABLE IF NOT EXISTS mx_salary_steps(uid INTEGER PRIMARY KEY, stage INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS mx_events_user ON mx_events(uid,kind);
"""


def step(c, uid, stage):
    # A completed screen implies the preceding steps, even for an older draft.
    with c:
        c.execute("""INSERT INTO mx_salary_steps VALUES(?,?)
                     ON CONFLICT(uid) DO UPDATE SET stage=max(stage,excluded.stage)""",(uid,stage))


def observe(c, uid, status, ts, *, first=False, scheduled=None):
    """Only a confirmed non-member -> member transition is an acquisition."""
    with c:
        c.execute("INSERT OR IGNORE INTO mx_membership(uid,due) VALUES(?,?)",(uid,ts))
        base, prev, observed, joined, left, due, d3, d7, seen = c.execute(
            "SELECT baseline,current,observed,joined,first_left,due,day3,day7,seen_member FROM mx_membership WHERE uid=?",
            (uid,)).fetchone()
        if (scheduled is not None and scheduled!=due) or (observed or 0)>ts:
            return
        if status is None:
            c.execute("UPDATE mx_membership SET due=?,failed=1 WHERE uid=?",(ts+300,uid))
            return
        if first and observed is None:
            base=int(status)
        if prev==0 and status and not seen and joined is None:
            joined=ts
        if not status and joined is not None and left is None:
            left=ts
        due=ts+(300 if first and not status else 3600 if status else 6*3600)
        if joined is not None:
            marks=[d3,d7]
            for i,days in enumerate((3,7)):
                target=joined+days*DAY
                if marks[i] is not None:
                    continue
                if left is not None and left<target:
                    marks[i]=0
                elif ts<target:
                    due=min(due,target)
                elif ts<target+DAY:
                    marks[i]=int(status and left is None)
            d3,d7=marks
        c.execute("""UPDATE mx_membership SET baseline=?,current=?,observed=?,joined=?,
                     first_left=?,due=?,failed=0,day3=?,day7=?,seen_member=? WHERE uid=?""",
                  (base,int(status),ts,joined,left,due,d3,d7,int(seen or status),uid))


def seed_existing(c,ts):
    with c:
        c.execute("""INSERT OR IGNORE INTO mx_membership(uid,due)
                     SELECT uid,? FROM mx_people WHERE source!='pilot'""",(ts,))


def poll_one(c,check,ts):
    row=c.execute("""SELECT uid,due FROM mx_membership WHERE due<=?
                     ORDER BY due LIMIT 1""",(ts,)).fetchone()
    if not row:
        return False
    uid,due=row
    status=check(uid)
    observe(c,uid,status,ts,scheduled=due)
    return True


def pct(n,d):
    return f"{100*n/d:.1f}%".replace(".",",") if d else "—"


def cohorts(c,since,ts):
    total=Counter()
    sources=defaultdict(Counter)
    sql="""WITH actions AS (
        SELECT uid,max(kind='Расчёт') calc,max(kind='Сравнение') cmp,max(kind='Подбор') jobs,
               max(kind='Анкета') form,max(kind='Работодатель') employer
        FROM mx_events GROUP BY uid)
        SELECT p.source,m.baseline,m.current,m.observed,m.failed,m.joined,m.day3,m.day7,
               s.stage,a.calc,a.cmp,a.jobs,a.form,a.employer
        FROM mx_people p LEFT JOIN mx_membership m USING(uid)
        LEFT JOIN mx_salary_steps s USING(uid) LEFT JOIN actions a USING(uid)
        WHERE p.source!='pilot' AND p.first_seen>=?"""
    for src,base,cur,obs,failed,joined,d3,d7,stage,calc,cmp,jobs,form,emp in c.execute(sql,(since,)):
        if failed or obs is None or obs<ts-DAY:
            cur=None
        row=Counter(users=1,already=int(base==1),missing=int(base is None),
                    joined=int(joined is not None),active=int(cur==1),unknown=int(cur is None),
                    left=int(joined is not None and cur==0),kept=int(joined is not None and cur==1),
                    pending=int(joined is not None and cur is None),
                    calc=calc or 0,compare=cmp or 0,jobs=jobs or 0,form=form or 0,employer=emp or 0)
        for k in range(1,5):
            row[k]=int((stage or 0)>=k)
        for day,mark in ((3,d3),(7,d7)):
            if joined is not None and ts>=joined+day*DAY:
                row["due"+str(day)]=1
                if mark is not None:
                    row["seen"+str(day)]=1
                    row["kept"+str(day)]=mark
        total.update(row)
        sources[src].update(row)
    return total,sources


def retention(r):
    parts=[]
    for d in ("3","7"):
        k,n=r["kept"+d],r["seen"+d]
        missing=r["due"+d]-n
        parts.append(f"{d} дн. {pct(k,n)}"+(f" ({k}/{n})" if n else "")+
                     (f" · нет данных {missing}" if missing else ""))
    return " · ".join(parts)


def conversion(r):
    if r["users"]==r["missing"] and not r["joined"]:
        return "—"
    return pct(r["joined"],r["users"])


def report(c,since,title,ts):
    r,sources=cohorts(c,since,ts)
    tg=c.execute("SELECT COUNT(*) FROM users WHERE first_seen>=?",(since,)).fetchone()[0]
    lines=[f"📊 <b>MAX · {title}</b>",f"Первые запуски MAX · {r['users']}",
           f"Telegram · {tg} · всего аккаунтов {tg+r['users']}",
           "", "<b>Подписки на канал MAX</b>",
           f"Вступили · {r['joined']} · конверсия {conversion(r)}",
           f"Уже были в канале · {r['already']}",
           f"Из вступивших остались · {r['kept']} · отписались · {r['left']} · не проверены · {r['pending']}",
           f"Всего в канале из этой группы · {r['active']} · не проверены · {r['unknown']}",
           "Удержание · "+retention(r)]
    if r["missing"]:
        lines.append(f"Статус при запуске неизвестен у {r['missing']}. Учтены только подтверждённые вступления.")
    lines+=["","<b>Расчёт зарплаты · по шагам</b>",
            f"Начали {r[1]} → выбрали профессию {r[2]} → регион {r[3]} → получили расчёт {r[4]}",
            f"Завершили · {pct(r[4],r[1])} · шаги с момента обновления" if r[1] else "Шаги отслеживаются с момента обновления.",
            "", "<b>Уникальные пользователи по действиям</b>",
            f"Расчёт {r['calc']} · сравнение {r['compare']} · подбор {r['jobs']}",
            f"Анкета {r['form']} · работодатель {r['employer']}",
            "", "<b>Источники первого запуска</b>"]
    if not sources:
        lines.append("За этот период новых запусков нет.")
    for src,a in sorted(sources.items(),key=lambda pair:(-pair[1]["users"],pair[0])):
        lines.append(f"<b>{html.escape(src)}</b>\n"
                     f"Пришли {a['users']} · расчёт {a['calc']} · вступили {a['joined']} · {conversion(a)}\n"
                     f"Уже были {a['already']} · остались {a['kept']} · отписались {a['left']} · не проверены {a['unknown']}\n"
                     f"Шаги расчёта · {a[1]} → {a[2]} → {a[3]} → {a[4]}\n"
                     +retention(a))
    lines+=["","Период отбирает аккаунты по первому запуску. Конверсия — вступившие из всех запустивших. "
            "Удержание отсчитывается от первой подтверждённой подписки. Статус проверяется периодически.",
            "/maxstats · /maxstats день · /maxstats неделя"]
    return lines


def chunks(lines):
    block=""
    for line in lines:
        if len(block)+len(line)+1>3600:
            yield block
            block=""
        block=block+"\n"+line if block else line
    if block:
        yield block
