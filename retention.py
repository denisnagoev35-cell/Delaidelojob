"""Private, read-only analytics for recorded bot users. No Telegram lookups."""
from channel_exits import channel_report
from collections import Counter, defaultdict
from html import escape
import time

DAY = 86400
PERIODS = {"": (0, "за всё время"), "неделя": (7, "за 7 дней"), "месяц": (30, "за 30 дней")}
HELP = "/retention · /retention неделя · /retention месяц"
FEATURES = {
    "result": "Расчёт зарплаты", "full": "Полный разбор выдан",
    "podbor": "Подборка вакансий", "rate_result": "Сравнение ставок",
    "anketa_consent": "Начали анкету", "anketa_created": "Опубликовали анкету",
}
# Only recorded user interaction. Full reports and subscription activation
# can be sent automatically and do not by themselves prove a return.
ACTIONS = (set(FEATURES) - {"full"}) | {
    "start","profession","salary_open","salary_region","salary_experience",
    "pb_start","pb_p","pb_w","pb_e","pb_s","pb_g","mail_click","sub_off",
    "anketa_open","anketa_preview","anketa_contact","rate_start","rate_reopen",
    "graduate_jobs","invite_attempt","invite_terms","invite_ann_no","employer",
    "emp_list","emp_sub_on","emp_sub_off","remind_return","remind_off",
}
GROUPS = {"only_salary":"Только расчёт и разбор", "podbor":"Подборка",
          "sub_ready":"Рассылка включена", "anketa_created":"Анкета опубликована",
          "rate_result":"Сравнение ставок"}
FIRST_DAY = set(GROUPS)|set(FEATURES)|{"anketa_open","pb_start","mail_click","rate_start","invite_attempt"}
EXIT = ("До 24 ч","1–&lt;3 суток","3–&lt;7 суток","7–&lt;14 суток","14–&lt;30 суток","30 суток и позже")


def ratio(k,n):
    return f"{100*k/n:.1f}% ({k}/{n})".replace(".",",") if n else "—"


def kept(rows, days, now):
    # Same eligibility and first continuous subscription as membership.retention.
    yes = known = unknown = 0
    for r in rows:
        cutoff = r["joined_at"] + days*DAY
        if cutoff > now:
            continue
        left = r["first_left"]
        if r["inferred"] or (left is None and (r["observed_at"] or 0)<cutoff):
            unknown += 1
        else:
            known += 1
            yes += int(left is None or left>=cutoff)
    return yes, known, unknown


def metric(rows,days,now):
    k,n,unknown=kept(rows,days,now)
    return ratio(k,n)+(f" · без подтверждения {unknown}" if unknown else "")


def mailing(con,excluded,since,now):
    subs={r["user_id"]:r for r in con.execute("SELECT user_id,active,paused_at FROM subs")
          if r["user_id"] not in excluded}
    active={uid for uid,r in subs.items() if r["active"]}
    paused={uid for uid in active if subs[uid]["paused_at"] is not None}
    sent=uncertain=0
    recipients=set()
    for uid,status,n in con.execute("""SELECT user_id,status,count(*) FROM mail_delivery
            WHERE kind='vac' AND ts BETWEEN ? AND ? GROUP BY user_id,status""",(since,now)):
        if uid in excluded:
            continue
        if status=="sent":
            recipients.add(uid)
            sent+=n
        elif status=="uncertain":
            uncertain+=n
    queue=sum(n for uid,n in con.execute("SELECT user_id,count(*) FROM sub_queue GROUP BY user_id")
              if uid in active)
    return ["🔔 <b>Персональная рассылка</b>",
            f"Сейчас запросов {len(subs)} · активных {len(active)} · выключено {len(subs)-len(active)}",
            f"Из активных на паузе {len(paused)} · без паузы {len(active-paused)}",
            f"В очереди активных запросов — {queue}",
            f"За период отправлено вакансий — {sent} · получателей — {len(recipients)}",
            f"Активных без подтверждённых отправок за период — {len(active-recipients)}",
            f"Неясный исход отправки — {uncertain}",
            "Отправки включают вакансии в сводках. Прочтения не видны."]


def report(con,excluded,labels,period="",now=None):
    if period not in PERIODS:
        return [HELP]
    days,title=PERIODS[period]
    now=int(time.time()) if now is None else now
    since=now-days*DAY if days else 0
    users={r["id"]:r for r in con.execute("""SELECT u.id,u.first_seen,u.source,u.subscribed,m.joined_at,
           m.first_left,m.inferred,m.observed_at,m.current,m.baseline,m.left_at
           FROM users u LEFT JOIN membership m ON m.user_id=u.id WHERE u.first_seen<=?""",(now,))
           if r["id"] not in excluded}
    joined={uid:r for uid,r in users.items() if r["joined_at"] is not None and since<=r["joined_at"]<=now}
    sources=defaultdict(list)
    for r in joined.values():
        sources[r["source"] or "Без метки"].append(r)
    lines=[f"📊 <b>Удержание · {title}</b>",
           "Только пользователи бота, без админов и тестировщиков.",
           "",f"👥 <b>Первое вступление за период — {len(joined)}</b>",
           "Непрерывная подписка. Учитываем только прошедшие сроки."]
    undated=sum(1 for r in users.values() if r["joined_at"] is None and r["baseline"]==0 and r["subscribed"] and r["inferred"])
    if undated:
        lines.append(f"Вне расчёта без даты вступления за всю историю — {undated}")
    for d in (1,3,7,14,30):
        lines.append(f"{d} дн. — {metric(joined.values(),d,now)}")
    buckets=Counter()
    lefts={}
    for uid,r in joined.items():
        left=r["first_left"]
        if r["inferred"]:
            if left is not None or r["current"]==0 or r["left_at"] is not None:
                buckets["unknown"]+=1
        elif left is not None and r["joined_at"]<=left<=now:
            lefts[uid]=left
            buckets[sum(left-r["joined_at"]>=d*DAY for d in (1,3,7,14,30))]+=1
    lines+=["","📉 <b>Первый выход среди этих подписчиков</b>"]
    lines.extend(f"{label} — {buckets[i]}" for i,label in enumerate(EXIT))
    lines.append(f"Срок не подтверждён — {buckets['unknown']}")
    lines+=["","📢 <b>По источникам</b>","Вступили · 3 дн. · 7 дн. · 30 дн."]
    for src,rows in sorted(sources.items(),key=lambda x:(-len(x[1]),x[0])):
        label=labels.get(src,src)
        values=[ratio(*kept(rows,d,now)[:2]) for d in (3,7,30)]
        lines.append(f"• {escape(label[:80])} — {len(rows)} · "+" · ".join(values))
    if not sources:
        lines.append("—")
    activity=defaultdict(set)
    usage=defaultdict(lambda:defaultdict(set))
    firstday=defaultdict(set)
    last={}
    new={u:r["first_seen"] for u,r in users.items() if r["first_seen"]>=since}
    routes = {}
    reached = defaultdict(set)
    steps = ("start", "shown", "click", "requested")
    for uid,ts,kind,data in con.execute("""SELECT user_id,ts,type,data FROM events
            WHERE ts BETWEEN ? AND ? ORDER BY ts,rowid""",(since,now)):
        if uid not in users:
            continue
        if kind in ("from_preview_compare","from_full_compare","from_full_weekly","from_full_form"):
            reached[kind].add(uid)
        if kind == "search_route":
            parts = (data or "").split(":")
            if len(parts) == 3 and parts[0] in ("full","rate"):
                source, route, step = parts
                key = (uid,source,route)
                index = routes.get(key,0)
                if index < len(steps) and step == steps[index]:
                    routes[key] = index+1
                    reached[source,step].add(uid)
        day=(ts+10800)//DAY
        if kind in FEATURES:
            usage[kind][uid].add(day)
        if kind in ACTIONS:
            activity[uid].add(day)
        if uid not in joined:
            continue
        start=joined[uid]["joined_at"]
        if ts<start or (uid in lefts and ts>=lefts[uid]):
            continue
        if ts<start+DAY and kind in FIRST_DAY:
            firstday[uid].add(kind)
        if uid in lefts and (kind in ACTIONS or kind=="full"):
            last[uid]=kind
    lines+=["","🔄 <b>Повторные действия в боте</b>",
            f"В разные дни за период — {ratio(sum(len(s)>1 for s in activity.values()),len(activity))}",
            "Из новых пользователей, по календарным дням МСК"]
    today=(now+10800)//DAY
    for d in (1,7,30):
        eligible={uid:(ts+10800)//DAY+d for uid,ts in new.items() if (ts+10800)//DAY+d<today}
        lines.append(f"На день +{d} — {ratio(sum(target in activity.get(uid,()) for uid,target in eligible.items()),len(eligible))}")
    lines+=["","🛠 <b>Функции за период</b>","Пользователи · из них в разные дни"]
    for k,label in FEATURES.items():
        lines.append(f"{label} — {len(usage[k])} · {sum(len(s)>1 for s in usage[k].values())}")
    lines += ["", "🔀 <b>Переходы после расчёта</b>",
              "Уникальные пользователи с начала учёта за выбранный период.",
              f"Нажали «Мне недоплачивают?» из результата — {len(reached['from_preview_compare'])} · из разбора — {len(reached['from_full_compare'])}",
              f"Из разбора открыли предложение сводки — {len(reached['from_full_weekly'])} · раздел анкет — {len(reached['from_full_form'])}",
              "Начали подбор → получили подборку → нажали 🔔 → запросили рассылку",
              "По порядку в одном поиске. Замена рассылки учитывается после подтверждения."]
    for source,label in (("full","Из полного разбора"), ("rate","Из сравнения ставок")):
        lines.append(label + " · " + " → ".join(str(len(reached[source,k])) for k in steps))
    lines+=[""]+mailing(con,excluded,since,now)
    lines+=["","🚪 <b>Последнее событие до первого выхода</b>","После вступления. Причина выхода неизвестна."]
    kinds=Counter(last.values())
    for k,label in FEATURES.items():
        lines.append(f"{label} — {kinds[k]}")
    lines.extend([f"Другие действия — {sum(n for k,n in kinds.items() if k not in FEATURES)}",
                  f"Нет событий — {len(lefts)-len(last)}"])
    lines+=["","🧲 <b>Остались 7 дней по функциям первых суток</b>",
            "После вступления. Группы могут пересекаться."]
    for k,label in GROUPS.items():
        group=[joined[u] for u,events in firstday.items()
               if (events<={"result","full"} if k=="only_salary" else k in events)]
        lines.append(f"{label} — {metric(group,7,now)}")
    lines += [""] + channel_report(con, excluded, since, now)
    return [line.replace(" — —"," — нет данных") for line in lines]+["","Прочерк означает, что данных пока недостаточно. События до начала учёта не видны.",HELP]


def send_report(bot,con,msg,text):
    uid=msg.get("from",{}).get("id")
    chat=msg.get("chat") or {}
    if uid not in bot.ADMIN_IDS or chat.get("type")!="private" or uid!=chat.get("id"):
        return
    args=text.lower().split()[1:]
    lines=report(con,bot.ADMIN_IDS|bot.TESTER_IDS,bot.YM.DIRECT_LABELS," ".join(args))
    chunk=""
    for i,line in enumerate(lines):
        block = "\n".join(lines[i:]) if line.startswith("📢 <b>Выходы из канала") else line
        if chunk and len((chunk+block+"\n").encode("utf-16-le"))>7800:
            bot.send(uid,chunk.rstrip())
            chunk=""
        chunk+=line+"\n"
    if chunk.strip():
        bot.send(uid,chunk.rstrip())
