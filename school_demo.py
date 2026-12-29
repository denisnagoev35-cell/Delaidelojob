"""Read-only school preview. Only anonymous link counters persist."""
import html
import re
import secrets
import sqlite3
import time

import interview

SCHEMA = """
CREATE TABLE IF NOT EXISTS school_demo_links(
 school_id INTEGER PRIMARY KEY, token TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS school_demo_counts(
 school_id INTEGER, section TEXT, hits INTEGER NOT NULL,
 PRIMARY KEY(school_id, section));
"""
SECTIONS = {"open":"Открытия", "jobs":"Вакансии", "alerts":"Уведомления",
            "salary":"Зарплата", "full":"Полный разбор", "compare":"Сравнение",
            "index":"Индекс", "profile":"Анкета", "tips":"Собеседование", "quiz":"Тест"}
# All actions are scoped to one private message. No production profile or pass IDs.
sessions = {}


def link(con, sid, create=False):
    if create:
        with con:
            con.execute("""INSERT INTO school_demo_links(school_id,token)
                SELECT id,? FROM school_links WHERE id=? AND active=1
                ON CONFLICT(school_id) DO UPDATE SET token=excluded.token
                WHERE school_demo_links.token IS NULL""", (secrets.token_hex(16),sid))
    row = con.execute("SELECT token FROM school_demo_links WHERE school_id=?", (sid,)).fetchone()
    return row[0] if row else None


def revoke(con, sid):
    with con:
        con.execute("UPDATE school_demo_links SET token=NULL WHERE school_id=?", (sid,))
    forget(sid)


def forget(sid):
    for key,s in list(sessions.items()):
        if s["id"]==sid:
            sessions.pop(key,None)


def report(con, sid):
    counts = dict(con.execute("SELECT section,hits FROM school_demo_counts WHERE school_id=?", (sid,)))
    return "\n".join(f"{label} — {counts.get(key,0)}" for key,label in SECTIONS.items())


def hit(con, sid, section):
    with con:
        con.execute("""INSERT INTO school_demo_counts VALUES(?,?,1)
                       ON CONFLICT(school_id,section) DO UPDATE SET hits=hits+1""",(sid,section))


def school(con, token):
    return con.execute("""SELECT s.id,s.title,s.prof FROM school_demo_links d
        JOIN school_links s ON s.id=d.school_id WHERE d.token=? AND s.active=1""",(token,)).fetchone()


def expire():
    now = time.monotonic()
    for key, s in list(sessions.items()):
        if now-s["last"]>3600:
            sessions.pop(key)
    while len(sessions)>512:
        sessions.pop(next(iter(sessions)))


def start(bot, con, msg, payload):
    uid = msg["from"]["id"]
    if msg["chat"].get("type")!="private" or uid!=msg["chat"]["id"]:
        return
    expire()
    token = payload[5:]
    row = school(con,token) if re.fullmatch("[a-f0-9]{32}",token) else None
    if not row:
        return bot.send(uid,"Демоссылка недействительна. Попросите новую ссылку.")
    s = dict(row)
    s.update(uid=uid,token=token,mid=None,exp="none",reg="msk",pid=1,alerts=False,practice=None)
    render(bot,con,s,"home")
    hit(con,s["id"],"open")


def callback(bot,con,cq):
    expire()
    msg = cq.get("message") or {}
    chat = msg.get("chat") or {}
    uid = cq["from"]["id"]
    parts = cq["data"].split(":")
    s = sessions.get(parts[1]) if len(parts)==3 else None
    if (not s or s["uid"]!=uid or chat.get("type")!="private" or chat.get("id")!=uid
            or msg.get("message_id")!=s["mid"] or parts[2] not in s["actions"]):
        return bot._answer(cq["id"],"Откройте демоссылку заново.")
    if not school(con,s["token"]):
        sessions.pop(parts[1],None)
        return bot._answer(cq["id"],"Доступ к демоверсии закрыт.")
    action = s["actions"][parts[2]]
    bot._answer(cq["id"])
    render(bot,con,dict(s),action)
    sessions.pop(parts[1],None)
    section = "quiz" if action=="tips:quiz" else action
    if section in SECTIONS:
        hit(con,s["id"],section)


def render(bot,con,s,action):
    uid, prof = s["uid"],s["prof"]
    nonce = secrets.token_hex(10)
    actions = {}
    def btn(label,target):
        i = str(len(actions))
        actions[i] = target
        return [(label,f"sd:{nonce}:{i}")]
    def show(text,rows):
        result = bot.edit(uid,s["mid"],"👁 <b>Демоверсия</b> · "+html.escape(s["title"])+"\n\n"+text,bot.kb(rows))
        mid = result.get("message_id") if isinstance(result,dict) else s["mid"]
        if mid:
            background(uid)
            s.update(mid=mid,last=time.monotonic(),actions=actions,front=True)
            sessions[nonce]=s
    if action=="close":
        return bot.edit(uid,s["mid"],"Демонстрация завершена. Для повторного просмотра откройте ссылку.",bot.kb([]))
    if action.startswith("exp:"):
        exp=action.split(":")[1]
        return show("📍 Где ищет работу выпускник?",[btn(v,"reg:"+exp+":"+k) for k,v in bot.T.REGIONS.items()]+[btn("← Назад","adjust")])
    if action.startswith("reg:"):
        _,s["exp"],s["reg"]=action.split(":")
        action="home"
    reg, exp = s["reg"],s["exp"]
    p = bot.T.PROFESSIONS[prof]
    summary = f"{p['emoji']} {p['name']} · {bot.T.EXPERIENCE[exp]} · {bot.T.REGIONS[reg]}"
    back = btn("← В кабинет","home")
    if action=="home":
        return show("🎓 <b>Кабинет выпускника</b>\n"+summary+
                    "\n\nПосмотрите кабинет глазами выпускника. Используйте кнопки ниже. "
                    "Анкета и уведомления учебные, вводить данные не нужно.",
                    [btn("🔎 Вакансии для начинающих" if exp=="none" else "🔎 Подходящие вакансии","jobs"),
                     btn("🔔 Уведомления о новых вакансиях","alerts"),
                     btn("💰 Сколько я могу зарабатывать?","salary"),
                     btn("📊 Индекс зарплат "+bot.GR.NAMES[prof][1],"index"),
                     btn("📝 Создать анкету выпускника","profile"),
                     btn("📚 Советы перед собеседованием","tips"),
                     btn("⚙️ Изменить опыт и регион","adjust"),btn("Завершить демо","close")])
    if action=="adjust":
        return show("Какой опыт показать в примере?",[btn(v,"exp:"+k) for k,v in bot.T.EXPERIENCE.items()]+[back])
    if action=="jobs":
        exact,_ = bot.PB.match(con,bot.GR.query(s))
        lines=[bot.vac_line(r) for r,_ in exact[:min(5,bot.PB_MAX)]]
        return show(summary+"\n\n🔎 <b>Вакансии за 7 дней</b>\n\n"+
                    ("\n\n".join(lines) or "Подходящих открытых вакансий пока нет. Можно посмотреть, как работают уведомления."),
                    [btn("🔔 Уведомления","alerts"),btn("Изменить опыт и регион","adjust"),back])
    if action in ("alerts","on","off"):
        if action!="alerts":
            s["alerts"]=action=="on"
        on=s["alerts"]
        return show(summary+"\n\n🔔 "+("Уведомления включены в примере." if on else "Получать новые подходящие вакансии?")+
                    "\n\nВ демо сообщения не отправляются. Выпускнику для рассылки нужна подписка на канал.",
                    [btn("Выключить в демо" if on else "Включить в демо","off" if on else "on"),back])
    if action=="index":
        return show(bot.GR.index(bot,con,s),[back])
    if action=="salary":
        live=bot.ZP.pick(con,prof,reg,exp)
        rate,source=live or (p.get("range_by_exp",{}).get(exp) or p["range"],p["source"])
        note=p["exp"].get(exp) or bot.T.EXP_NOTE[exp]
        if live and prof != "staff":
            note=bot.ZP.NOTES[exp]
        return show(summary+"\n\n💰 <b>"+html.escape(rate)+"</b>\n<i>"+html.escape(source)+"</i>\n\n"+note,
                    [btn("🔓 Открыть полный разбор","full"),btn("📊 Мне недоплачивают?","compare"),back])
    if action=="full":
        text=bot.T.FULL.format(emoji=p["emoji"],name=p["name"],breakdown="\n".join("• "+x for x in p["breakdown"]),
                               tips="\n".join("• "+x for x in p["tips"]),vacancies="")
        return show(text.strip(),[btn("🔎 Подобрать вакансии","jobs"),btn("← К зарплате","salary"),back])
    if action=="compare" or action.startswith("rate:"):
        rate=4000 if action=="compare" else int(action.split(":")[1])
        example=dict(rate=rate,prof=prof,reg=reg,exp=exp,hours=12,shifts=15,unit="shift")
        text,_=bot.RC.report(example,bot.RC.current(con))
        return show("Пример расчёта. Выберите ставку за смену.\n\n"+text.split("\nСумму твоей ставки")[0],
                    [btn(f"{r:,} ₽".replace(","," "),f"rate:{r}") for r in (3000,4000,5000) if r!=rate]+
                    [btn("← К зарплате","salary"),back])
    if action in ("profile","publish"):
        extra = "Пример анкеты выпускника" if action=="profile" else "Предпросмотр для работодателя. Ничего не опубликовано."
        return show("📝 <b>"+extra+"</b>\n\n"+summary+"\nГрафик 2/2 · смена до 12 часов\n"
                    "Практика на курсе, готовность выйти на пробную смену.\n\nКонтакты скрыты.",
                    ([btn("Посмотреть глазами работодателя","publish")] if action=="profile" else [btn("← К анкете","profile")])+[back])
    if action=="tips" or action.startswith("tips:"):
        # Never pass the production connection to the stateful interview module.
        db=sqlite3.connect(":memory:")
        try:
            db.executescript(interview.SCHEMA)
            if s["practice"]:
                db.execute("INSERT INTO graduate_practice VALUES(?,?,?,?)",s["practice"])
            interview.render(s,db,action.split(":")[1:],btn,show,summary)
            s["practice"]=db.execute("SELECT * FROM graduate_practice").fetchone()
        finally:
            db.close()


def foreground(uid):
    expire()
    return any(s["uid"]==uid and s.get("front") for s in sessions.values())


def background(uid):
    for s in sessions.values():
        if s["uid"]==uid:
            s["front"]=False


def intercept(bot,con,upd):
    """Handle demo callbacks before production state changes or analytics."""
    cq=upd.get("callback_query")
    if cq:
        if (cq.get("data") or "").startswith("sd:"):
            callback(bot,con,cq)
            return True
        if has_demo_buttons(cq.get("message") or {}):
            bot._answer(cq["id"],"Откройте демоссылку заново.")
            return True
        background(cq["from"]["id"])
        return False
    msg=upd.get("message") or {}
    if msg.get("chat",{}).get("type")!="private":
        return False
    uid=msg["from"]["id"]
    text=msg.get("text") or ""
    parts=text.split(maxsplit=1)
    if len(parts)==2 and parts[0].split("@")[0]=="/start" and parts[1].startswith("demo_"):
        start(bot,con,msg,parts[1])
        return True
    if text.startswith("/"):
        background(uid)
        return False
    if foreground(uid) or has_demo_buttons(msg.get("reply_to_message") or {}):
        bot.send(uid,"В демоверсии используйте кнопки. Для выхода нажмите «Завершить демо» или /start.")
        return True
    return False


def has_demo_buttons(msg):
    return any(button.get("callback_data","").startswith("sd:")
               for row in (msg.get("reply_markup") or {}).get("inline_keyboard",[]) for button in row)
