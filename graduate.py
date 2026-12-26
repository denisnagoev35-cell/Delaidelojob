"""Private graduate screens. Entitlements come only from an active, bound invitation."""
import html
import logging
import time

import reposts as RP
import interview

log = logging.getLogger("ddbot.graduate")
SCHEMA = """
CREATE TABLE IF NOT EXISTS grad_profiles(
 pass_id INTEGER PRIMARY KEY, experience TEXT, region TEXT,
 alerts INTEGER NOT NULL DEFAULT 0, since INTEGER, next_try INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS grad_menu(user_id INTEGER PRIMARY KEY, pass_id INTEGER, in_main INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS grad_queue(pass_id INTEGER, message_id INTEGER, PRIMARY KEY(pass_id,message_id));
CREATE INDEX IF NOT EXISTS grad_bound ON school_passes(bound,revoked);
""" + interview.SCHEMA
JOIN = """ FROM school_passes p JOIN school_links s ON s.id=p.school_id
           LEFT JOIN grad_profiles g ON g.pass_id=p.id
           WHERE p.revoked=0 AND s.active=1 AND p.bound=? """
FIELDS = "SELECT p.id AS pid,s.title,s.prof,g.experience AS exp,g.region AS reg,g.alerts"
NAMES = {"barista":("бариста","бариста"),"bar":("барменов","бармена"),"waiter":("официантов","официанта")}


def lookup(con, uid, pid):
    return con.execute(FIELDS+JOIN+"AND p.id=?", (uid,pid)).fetchone()


def active(con,uid):
    if con is None or uid is None:
        return None
    row=con.execute("SELECT pass_id FROM grad_menu WHERE user_id=? AND in_main=0",(uid,)).fetchone()
    return lookup(con,uid,row[0]) if row else None


def key(g,action):
    return f"gr:{g['pid']}:{action}"


def return_rows(con,uid):
    if con is None or uid is None:
        return []
    row=con.execute("SELECT pass_id FROM grad_menu WHERE user_id=? AND in_main=1",(uid,)).fetchone()
    if not row:
        return []
    choices=con.execute(FIELDS+JOIN+"ORDER BY p.id DESC",(uid,)).fetchall()
    if not choices:
        return []
    g=next((x for x in choices if x["pid"]==row[0]),choices[0])
    return [[("🎓 Кабинет выпускника",key(g,"choose" if len(choices)>1 else "enter"))]]


def enter(bot,con,uid,school=None,mid=None):
    if school:
        pid=school["pid"]
    else:
        last=con.execute("SELECT pass_id,in_main FROM grad_menu WHERE user_id=?",(uid,)).fetchone()
        if last and last["in_main"]:
            return False
        # Include invitations activated before this version.
        prev=con.execute(FIELDS+JOIN+"ORDER BY p.id DESC LIMIT 1",(uid,)).fetchone()
        if not prev:
            return False
        pid=last[0] if last and lookup(con,uid,last[0]) else prev["pid"]
    g=lookup(con,uid,pid)
    if not g:
        return False
    with con:
        con.execute("INSERT OR IGNORE INTO grad_profiles(pass_id) VALUES(?)",(pid,))
        con.execute("INSERT OR REPLACE INTO grad_menu VALUES(?,?,0)",(uid,pid))
    home(bot,con,uid,mid,g)
    return True


def leave(con,uid):
    with con:
        con.execute("UPDATE grad_menu SET in_main=1 WHERE user_id=?",(uid,))


def caption(bot,g):
    p=bot.T.PROFESSIONS[g["prof"]]
    result=f"🎓 <b>{html.escape(g['title'])}</b>\n{p['emoji']} {p['name']}"
    if g["exp"] and g["reg"]:
        result+=f" · {bot.T.EXPERIENCE[g['exp']]} · {bot.T.REGIONS[g['reg']]}"
    return result


def home(bot,con,uid,mid,g):
    who=NAMES[g["prof"]]
    text="🎓 <b>Меню выпускника</b>\n"+caption(bot,g).removeprefix("🎓 ")+"\n\nПоздравляем с окончанием обучения! Вместе с твоей школой поможем найти первую работу или выбрать новое место с учётом твоего опыта."
    labels=[("🔎 "+("Вакансии для начинающих" if g["exp"]=="none" else "Вакансии для "+who[0]),"jobs"),
            ("🔔 Уведомления о новых вакансиях","alerts"),
            ("💰 Сколько я могу зарабатывать?","salary"),
            ("📊 Индекс зарплат "+who[1],"index"),
            ("📝 "+("Моя анкета" if bot.AN.my_anketa(con,uid) else "Создать анкету выпускника"),"profile"),
            ("📚 Советы перед собеседованием","tips"),
            ("🏠 Основное меню","main")]
    return bot.edit(uid,mid,text,bot.kb([[(label,key(g,a))] for label,a in labels]))


def query(g):
    return dict(prof=g["prof"],exp=g["exp"],place=g["reg"],salary=0,schedule="any")


def index(bot,con,g):
    lines=["📊 <b>Индекс зарплат "+NAMES[g["prof"]][1]+"</b>",
           f"Москва и МО · последние {bot.ZP.DAYS} дней\n"]
    data=next((r for r in bot.ZP.index_data(con)[0] if r["prof"]==g["prof"]),None)
    if data:
        for period,value in zip(("До года","1–3 года","Более 3 лет"),data["cells"]):
            lines.append(f"{period} — {value} ₽ {bot.ZP.UNIT_TXT[data['unit']]}")
        lines.append("\nОриентиры по фиксированной ставке из вакансий канала, без процентов и чаевых.")
    else:
        lines.append("Для сравнения всех уровней опыта пока мало данных. Индивидуальный расчёт доступен в разделе «Сколько я могу зарабатывать?»")
    return "\n".join(lines)


def callback(bot,con,cq):
    uid=cq["from"]["id"]
    msg=cq.get("message") or {}
    chat=msg.get("chat",{})
    mid=msg.get("message_id")
    parts=cq["data"].split(":")
    if (chat.get("type")!="private" or chat.get("id")!=uid or not mid or len(parts)<3
            or not parts[1].isascii() or not parts[1].isdigit() or len(parts[1])>18):
        return bot._answer(cq["id"])
    pid=int(parts[1])
    g=lookup(con,uid,pid)
    action,*args=parts[2:]
    current=active(con,uid)
    if not g or (action not in ("enter","choose","stop") and (not current or current["pid"]!=pid)):
        return bot._answer(cq["id"],"Эта кнопка устарела. Нажми /start.")
    bot._answer(cq["id"])
    bot.touch_user(con,uid)
    if bot.RC.sessions.get(uid,{}).get("screen_id")==mid:
        bot.RC.clear(uid)
    def btn(label,a):
        return [(label,key(g,a))]
    def show(text,rows):
        if action == "tips" and not any(target == key(g,"home") for row in rows for _,target in row):
            rows = rows + [btn("🏠 В меню","home")]
        return bot.edit(uid,mid,text,bot.kb(rows))
    back=btn("← Назад","home")
    if action=="choose":
        page=int(args[0]) if args and args[0].isascii() and args[0].isdigit() and len(args[0])<6 else 0
        items=con.execute(FIELDS+JOIN+"ORDER BY p.id DESC LIMIT 7 OFFSET ?",(uid,6*page)).fetchall()
        rows=[[(x["title"]+" · "+bot.T.PROFESSIONS[x["prof"]]["name"],key(x,"enter"))] for x in items[:6]]
        if len(items)>6:
            rows.append(btn("Далее →",f"choose:{page+1}"))
        rows.append(btn("← Назад",f"choose:{page-1}") if page else [("← Назад","home:start")])
        return show("🎓 Выбери школу и направление",rows)
    if action=="enter":
        return enter(bot,con,uid,g,mid)
    if action=="main":
        leave(con,uid)
        return bot.edit(uid,mid,bot.welcome(con,uid),bot.home_kb(con,uid))
    if action=="home":
        return home(bot,con,uid,mid,g)
    if action=="stop":
        disable(con,pid)
        return show("🔕 Уведомления по этому приглашению выключены.",[btn("🎓 В кабинет","enter")])
    prof=g["prof"]
    if action=="tips":
        return interview.render(g, con, args, btn, show, caption(bot,g))
    if action=="index":
        rows=[back]
        post=con.execute("SELECT message_id FROM posts WHERE text LIKE '#индекс%' AND closed=0 ORDER BY date DESC LIMIT 1").fetchone()
        if post:
            rows.insert(0,[("Последний выпуск в канале",bot.post_link(post[0]))])
        return show(index(bot,con,g),rows)
    if action=="profile":
        if not bot.AN.allowed(uid):
            return show("Анкеты пока недоступны. Попробуй позже.",[back])
        if bot.AN.my_anketa(con,uid) or bot.AN.st_get(con,f"an:{uid}").get("_paused"):
            return bot.AN.start(con,uid,uid,mid)
        if bot.AN.st_get(con,f"an:{uid}").get("consent"):
            return show("У тебя уже есть черновик. Продолжи его в исходном сообщении, чтобы не потерять ответы.",[back])
    origins=("jobs","salary","alerts","profile")
    # Keep the entry path while the graduate edits experience and region.
    suffix = ""
    if action in ("adjust","exp","set"):
        for tail in (["jobs","full"], ["jobs","home"], ["full"]):
            if args[1:] and args[-len(tail):] == tail and len(args)>len(tail):
                suffix = ":" + ":".join(tail)
                args = args[:-len(tail)]
                break
    if action in ("adjust","exp","set"):
        if not args or args[0] not in origins:
            return
        origin=args[0]
        if action=="exp" and len(args)==2 and args[1] in bot.T.EXPERIENCE:
            rows=[btn(label,f"set:{origin}:{args[1]}:{reg}"+suffix) for reg,label in bot.T.REGIONS.items()]
            return show(bot.T.ASK_REGION if origin=="salary" else "📍 Где ищешь работу?",rows+[btn("← Назад","adjust:"+origin+suffix)])
        if action=="set" and len(args)==3 and args[1] in bot.T.EXPERIENCE and args[2] in bot.T.REGIONS:
            with con:
                if (g["exp"],g["reg"])!=(args[1],args[2]):
                    con.execute("DELETE FROM grad_queue WHERE pass_id=?",(pid,))
                con.execute("UPDATE grad_profiles SET experience=?,region=? WHERE pass_id=?",(args[1],args[2],pid))
            g=lookup(con,uid,pid)
            action=origin
            args=suffix.split(":")[1:]
        else:
            action="adjust"
    if action=="adjust" or (action in origins and not g["exp"]):
        origin=origin if action=="adjust" else action
        rows=[btn(label,f"exp:{origin}:{e}"+suffix) for e,label in bot.T.EXPERIENCE.items()]
        text=caption(bot,g)+"\n\nКакой у тебя опыт работы по этой профессии? Учтём и работу до курса."
        if g["alerts"]:
            text+="\nИзменения применятся и к уведомлениям этого кабинета."
        return show(text,rows+[btn("← Назад",origin+suffix if g["exp"] else "home")])
    if not g["exp"]:
        return home(bot,con,uid,mid,g)
    reg,exp=g["reg"],g["exp"]
    intro=caption(bot,g)+"\n\n"
    adjust=btn("Изменить опыт и регион","adjust:"+action)
    if action=="profile":
        return show(intro+"Профессия и опыт уже выбраны. Добавь навыки с курса и расскажи о практике. Анкета будет общей для всего бота.",[btn("Продолжить","form"),adjust,back])
    if action=="form" and bot.AN.allowed(uid):
        if bot.AN.st_get(con,f"an:{uid}").get("consent"):
            return show("Сначала заверши открытую анкету.",[back])
        return bot.AN.start(con,uid,uid,mid,graduate=pid)
    if action=="consent" and bot.AN.allowed(uid):
        if bot.AN.my_anketa(con,uid) or bot.AN.st_get(con,f"an:{uid}").get("consent"):
            return show("У тебя уже есть анкета или черновик.",[back])
        bot.AN.callback(con,cq,uid,uid,mid,"an:ok")
        draft=bot.AN.st_get(con,f"an:{uid}")
        draft.update(prof=prof,exp=exp,_graduate=True)
        bot.AN.st_set(con,f"an:{uid}",draft)
        return
    if action=="salary":
        rows=[btn("🔓 Открыть полный разбор","full")]
        rows+=bot.RC.button(bot,uid,prof,reg,exp)
        return show(bot.result_text(prof,reg,exp,con,uid),rows+[adjust,back])
    if action=="full":
        if bot.member(con,uid,0) is not True:
            return show(bot.T.NEED_SUB,[[("📢 Подписаться на канал",bot.CHANNEL_INVITE)],btn("Проверить подписку","full"),btn("← Назад","salary")])
        p=bot.T.PROFESSIONS[prof]
        text=bot.T.FULL.format(emoji=p["emoji"],name=p["name"],
            breakdown="\n".join("• "+x for x in p["breakdown"]),
            tips="\n".join("• "+x for x in p["tips"]),vacancies="")
        bot.event(con,uid,"full",prof)
        return show(text.strip(),[btn("🔎 Подобрать вакансии","jobs:full"),btn("← Назад","salary")])
    if action=="jobs":
        exact,_=bot.PB.match(con,query(g))
        body="За последние 7 дней подходящих открытых вакансий нет."
        if exact:
            body="🔎 <b>Вакансии за 7 дней</b>\n\n"+"\n\n".join(bot.vac_line(r) for r,_ in exact[:bot.PB_MAX])
        bot.event(con,uid,"graduate_jobs",prof)
        origin="full" if args==["full"] else "home"
        if origin=="full":
            adjust=btn("Изменить опыт и регион","adjust:jobs:full")
        return show(intro+body,[btn("🔔 Уведомления","alerts:jobs:"+origin),adjust,btn("← Назад",origin)])
    if action in ("alerts","on","off"):
        suffix=":jobs:"+("full" if args[1:]==["full"] else "home") if args[:1]==["jobs"] else ""
        if action=="on" and not g["alerts"]:
            with con:
                con.execute("UPDATE grad_profiles SET alerts=1,since=?,next_try=0 WHERE pass_id=?",(int(time.time()),pid))
        elif action=="off":
            disable(con,pid)
        g=lookup(con,uid,pid)
        rows=[]
        if g["alerts"]:
            body="Уведомления включены. Пришлю новые вакансии по этим параметрам."
            if bot.member(con,uid,0) is not True:
                body="Запрос сохранён. Для получения вакансий нужна подтверждённая подписка на канал."
                rows.append([("📢 Подписаться на канал",bot.CHANNEL_INVITE)])
                rows.append(btn("Проверить подписку","alerts"+suffix))
            rows.append(btn("🔕 Выключить уведомления","off"+suffix))
        else:
            body="Присылать новые вакансии по этим параметрам? Нужна подписка на канал. Рассылка в основном меню не изменится."
            rows.append(btn("🔔 Включить уведомления","on"+suffix))
        if args[:1]==["jobs"]:
            back=btn("← Назад","jobs:full" if args[1:]==["full"] else "jobs")
        return show(intro+body,rows+[btn("Изменить опыт и регион","adjust:alerts"+suffix),back])


def disable(con,pid):
    with con:
        con.execute("UPDATE grad_profiles SET alerts=0 WHERE pass_id=?",(pid,))
        con.execute("DELETE FROM grad_queue WHERE pass_id=?",(pid,))


def enqueue(bot,con,post):
    """Match only new channel posts. Do not edit the normal subscription or its queue."""
    targets=con.execute("""SELECT p.id AS pid,p.bound AS uid,s.prof,g.experience AS exp,g.region AS reg
        FROM grad_profiles g JOIN school_passes p ON p.id=g.pass_id JOIN school_links s ON s.id=p.school_id
        WHERE g.alerts=1 AND p.revoked=0 AND s.active=1 AND g.since<=?""",(post["date"],)).fetchall()
    if not targets:
        return
    with con:
        for g in targets:
            try:
                q=query(g)
                r=bot.PB.for_query(post,q)
                if (not bot.PB.offer_expired(r) and not bot.PB.compare(r,q)
                        and not bot.DL.seen(con,"vac",g["uid"],post["message_id"])
                        and RP.replace_queued(con,"grad_queue",g["pid"],post)):
                    con.execute("INSERT OR IGNORE INTO grad_queue VALUES(?,?)",(g["pid"],post["message_id"]))
            except Exception:
                log.exception("Graduate vacancy matching failed")


def tick(bot,con):
    clock=bot.msk_now()
    if clock.tm_hour>=bot.QUIET_FROM or clock.tm_hour<bot.QUIET_TO:
        return
    now=int(time.time())
    tasks=con.execute("""SELECT DISTINCT q.pass_id,p.bound FROM grad_queue q
        JOIN grad_profiles g ON g.pass_id=q.pass_id JOIN school_passes p ON p.id=q.pass_id
        WHERE g.next_try<=? ORDER BY g.next_try LIMIT 10""",(now,)).fetchall()
    for pid,uid in tasks:
        try:
            g=lookup(con,uid,pid)
            if not g or not g["alerts"]:
                disable(con,pid)
                continue
            with con:
                con.execute("UPDATE grad_profiles SET next_try=? WHERE pass_id=?",(now+300,pid))
            rows=con.execute("""SELECT v.*,p.text FROM grad_queue q JOIN vac v ON v.message_id=q.message_id
                 JOIN posts p ON p.message_id=q.message_id WHERE q.pass_id=? AND p.closed=0 AND v.date>=?
                 ORDER BY v.date DESC,v.message_id DESC""",(pid,now-7*86400)).fetchall()
            valid=bot.PB.matching_unique([r for r in rows if not bot.DL.seen(con,"vac",uid,r["message_id"])],query(g))
            with con:
                con.execute("DELETE FROM grad_queue WHERE pass_id=?",(pid,))
                con.executemany("INSERT INTO grad_queue VALUES(?,?)",[(pid,r["message_id"]) for r in valid])
            if not valid or bot.member(con,uid) is not True:
                continue
            sent=con.execute("SELECT count(*) FROM events WHERE user_id=? AND type='graduate_sent' AND ts>=?",
                             (uid,now-86400)).fetchone()[0]
            if sent>=bot.SUB_DAILY_MAX:
                continue
            items=valid[:5]
            ids=bot.DL.claim(con,"vac",uid,[r["message_id"] for r in items])
            if not ids:
                continue
            items=[r for r in items if r["message_id"] in ids]
            text=caption(bot,g)+"\n\n🔔 <b>Новые вакансии</b>\n\n"+"\n\n".join(bot.vac_line(r) for r in items)
            markup=bot.kb([[("🎓 Кабинет выпускника",key(g,"enter"))],[("🔕 Выключить уведомления",key(g,"stop"))]])
            try:
                bot.send(uid,text,markup)
            except bot.TgUncertain:
                bot.DL.record_uncertain(con,"vac",uid,ids)
            except bot.TgError as exc:
                bot.DL.release(con,"vac",uid,ids)
                if bot.DL.terminal(exc):
                    disable(con,pid)
                continue
            else:
                bot.DL.finish(con,"vac",uid,ids,"sent")
                bot.event(con,uid,"graduate_sent",g["prof"])
            with con:
                con.executemany("DELETE FROM grad_queue WHERE pass_id=? AND message_id=?",[(pid,n) for n in ids])
        except Exception:
            log.exception("Graduate alert delivery failed")
