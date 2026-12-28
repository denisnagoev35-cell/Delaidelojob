"""Employer search in MAX. Uses the same active profiles and filters as Telegram."""
import html
import json
import re


def saved(c, uid):
    row=c.execute("SELECT query FROM mx_alerts WHERE uid=? AND kind='employer'",(uid,)).fetchone()
    if not row:
        return {"queries":[]}
    data=json.loads(row[0])
    if "queries" not in data:
        data={"queries":[{k:data[k] for k in ("prof","place")}],
              **{k:data[k] for k in ("pending","last_id") if k in data}}
    return data


def save(c, uid, data, ts):
    with c:
        if data["queries"]:
            if not c.execute("SELECT 1 FROM mx_alerts WHERE uid=? AND kind='employer'",(uid,)).fetchone():
                data["last_id"]=c.execute("SELECT COALESCE(MAX(id),0) FROM anketa").fetchone()[0]
            c.execute("INSERT INTO mx_alerts VALUES(?,'employer',?,?) "
                      "ON CONFLICT(uid,kind) DO UPDATE SET query=excluded.query",
                      (uid,json.dumps(data),ts))
        else:
            c.execute("DELETE FROM mx_alerts WHERE uid=? AND kind='employer'",(uid,))


def request(b,c,u,aid,venue,ts,screen,live):
    an=b.AN
    if not live or an.EMP_MODE!="on" or an.MODE!="on":
        return screen("Запрос контакта сейчас недоступен.")
    if not 2<=len(venue)<=60 or an.LINK_RE.search(venue) or "\n" in venue:
        return screen("Напишите название заведения без ссылок и телефонов.",step="venue")
    with c:
        # Recheck at the point of disclosure, including withdrawals during input.
        row=an.emp_profile(c,aid)
        if not row or row["user_id"]==-u:
            return screen("Анкета недоступна.")
        d=json.loads(row["data"])
        contact=d.get("phone")
        if not contact and d.get("username"):
            contact="@"+d["username"]
        if not contact:
            return screen("У кандидата доступна только связь через Telegram.",
                          [("Связаться в Telegram",f"https://t.me/{b.BOT_USERNAME}?start=c_{aid}")])
        count=c.execute("SELECT COUNT(*) FROM anketa_req WHERE requester=? AND ts>=?",(-u,ts-86400)).fetchone()[0]
        if count>=an.CONTACT_DAILY_MAX:
            return screen(f"За 24 часа можно запросить до {an.CONTACT_DAILY_MAX} контактов.")
        c.execute("INSERT INTO anketa_req VALUES(?,?,?,?)",(ts,aid,-u,venue))
    safe=html.escape(venue)
    try:
        an.applicant_notice(row["user_id"],f"👀 Контакт по анкете №{aid} запросило заведение «{safe}».")
    except b.TgError:
        b.log.warning("Applicant notification failed for profile %s",aid)
    for admin in b.ADMIN_IDS:
        try:
            b.send(admin,f"📩 MAX · Запрос контакта от «{safe}» (ID {u}) · анкета №{aid}")
        except b.TgError:
            pass
    label="Telegram" if contact.startswith("@") else "Телефон"
    return screen(f"📩 <b>Контакт по анкете №{aid}</b>\n\n{html.escape(d.get('name') or '')}\n"
                  f"{label} · {html.escape(contact)}\n\nПредставьтесь и укажите, что пишете по анкете в «Делай Дело JOB».")


def handle(b,c,u,s,action,text,ts,screen,candidates,event,live,replay):
    an=b.AN
    if live and an.EMP_MODE!="on":
        return screen("Поиск пока недоступен.")
    trail=s["trail"]
    def replace(token):
        trail[-1]=token
    def results(page=0):
        q=an.emp_query(s)
        found=[pair for pair in an.emp_find(c,q) if pair[0]["user_id"]!=-u]
        pages=max(1,(len(found)+3)//4)
        page=min(max(0,page),pages-1)
        replace("epage="+str(page))
        rows=found[page*4:page*4+4]
        title=f"<b>{html.escape(an.emp_q_title(q))}</b>\nЗа {an.EMP_DAYS} дней найдено {len(found)} · Страница {page+1} из {pages}\n\n"
        opts=[(f"Анкета №{r['id']} целиком","ecard="+str(r["id"])) for r,_ in rows]
        opts += [(label,f"epage={i}") for label,i in (("⬅️ Предыдущая",page-1),("Следующая ➡️",page+1)) if 0<=i<pages]
        opts.append(("⚙️ Фильтры","efilters"))
        opts.append(("🔔 Подписка включена · Управлять","subemp") if q in saved(c,u)["queries"] else ("🔔 Новые анкеты","subemp"))
        opts.append(("🔎 Изменить запрос","find"))
        return screen(title+candidates(b,rows)+("\n\nЧтобы запросить контакт в MAX, откройте анкету целиком." if rows else ""),opts,profiles=rows)

    if action=="find":
        s.clear()
        s.update(flow="employer",trail=["employer","find"])
        return screen("Кого ищете?",[(an.prof_name(k),"prof="+k) for k in an.PROF_KEYS]+
                      [("Другие профессии","prof=other"),("Все профессии","prof=any")])
    if action.startswith("prof="):
        s["prof"]=action[5:]
        return screen("Где находится заведение?",[("Москва","place=msk"),("Город Подмосковья","ecity"),
                                                   ("Москва и область","place=any")])
    if action=="ecity":
        return screen("Напишите город в Подмосковье, например Клин.",step="ecity")
    if not action and s.get("step")=="ecity":
        city=b.PB.canon_city(text.strip())
        if not city:
            return screen("Не нашёл город. Напишите название, например Химки.",step="ecity")
        s["place"]="msk" if city==b.PB.MOSCOW else city
        trail.append("epage=0")
        event("Работодатель")
        return results()
    if action=="eall" or action.startswith("place="):
        if action=="eall":
            s.update(prof="any",place="any")
        else:
            s["place"]=action[6:]
        event("Работодатель")
        return results()
    if action.startswith("epage="):
        if not replay and len(trail)>1 and trail[-2].startswith("epage="):
            trail.pop()
        return results(int(action[6:]))
    if action=="efilters":
        return screen("⚙️ "+html.escape(an.emp_q_title(s)),[(v[0],"efilter="+k) for k,v in an.emp_filters().items()]+
                      [("Сбросить фильтры","ereset")])
    if action.startswith("efilter="):
        field=action.split("=")[1]
        title,choices=an.emp_filters()[field]
        return screen(title,[(label,"eset="+field+"="+key) for key,label in choices.items()])
    if action.startswith("eset=") or action=="ereset":
        if action=="ereset":
            for k in an.emp_filters():
                s.pop(k,None)
        else:
            _,k,value=action.split("=")
            s[k]=value
        while len(trail)>1 and not trail[-1].startswith("epage="):
            trail.pop()
        return results()
    if action.startswith(("ecard=","econtact=")):
        aid=int(action.split("=")[1])
        row=an.emp_profile(c,aid)
        if not row or row["user_id"]==-u:
            return screen("Анкета больше недоступна.")
        if action.startswith("econtact="):
            return screen(f"Запрос контакта №{aid}. Напишите название заведения. Кандидат увидит его в уведомлении.",step="venue")
        opts=[("📩 Запросить контакт","econtact="+str(aid))]
        if row["chat_id"]==an.CHAT and row["message_id"] and an.CHAT.startswith("@"):
            opts.append(("Открыть в чате",f"https://t.me/{an.CHAT[1:]}/{row['message_id']}"))
        return screen(an.emp_full(row),opts,profiles=[(row,None)])
    if not action and s.get("step")=="venue" and trail[-1].startswith("econtact="):
        aid=int(trail[-1].split("=")[1])
        return request(b,c,u,aid,text.strip(),ts,screen,live)
    if action=="subemp":
        data=saved(c,u)
        q=an.emp_query(s)
        if q in data["queries"]:
            return handle(b,c,u,s,"esubs","",ts,screen,candidates,event,live,True)
        data.setdefault("starts",{})[an.emp_key(q)]=c.execute("SELECT COALESCE(MAX(id),0) FROM anketa").fetchone()[0]
        data["queries"].append(q)
        save(c,u,data,ts)
        trail.append("subscribed")
        return screen("🔔 Подписка включена.\n"+html.escape(an.emp_q_title(q)),[("🔔 Мои подписки","esubs")])
    if action=="esubs" or action.startswith(("edrop=","eopen=")):
        data=saved(c,u)
        if action.startswith(("edrop=","eopen=")):
            selected=next((x for x in data["queries"] if an.emp_key(x)==action.split("=")[1]),None)
            if selected and action.startswith("eopen="):
                s.clear()
                s.update(selected,flow="employer",trail=["employer","esubs","epage=0"])
                return results()
            if selected:
                data["queries"].remove(selected)
                data.get("starts",{}).pop(an.emp_key(selected),None)
                save(c,u,data,ts)
        s.clear()
        s.update(flow="employer",trail=["employer","esubs"])
        lines=["🔔 Ваши подписки" if data["queries"] else "Подписок на анкеты пока нет."]
        opts=[]
        for i,q in enumerate(data["queries"],1):
            lines.append(f"{i}. "+html.escape(an.emp_q_title(q)))
            opts.extend([(f"Открыть №{i}","eopen="+an.emp_key(q)),(f"Отключить №{i}","edrop="+an.emp_key(q))])
        return screen("\n\n".join(lines),opts+[("Новый поиск","find")])
    return screen("Откройте поиск заново.",[("Новый поиск","find")])
