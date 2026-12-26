"""Private school administration. Invitation access is always checked against the current owner and school."""
import html
import io
import json
from pathlib import Path
import os
import re
import secrets
import school_demo as demo
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS school_links(
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, normalized TEXT NOT NULL,
 prof TEXT NOT NULL, token TEXT UNIQUE NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 UNIQUE(normalized,prof));
CREATE TABLE IF NOT EXISTS school_passes(
 id INTEGER PRIMARY KEY, school_id INTEGER NOT NULL REFERENCES school_links(id),
 token TEXT UNIQUE NOT NULL, bound INTEGER, revoked INTEGER NOT NULL DEFAULT 0,
 request TEXT UNIQUE NOT NULL);
CREATE INDEX IF NOT EXISTS school_pass_list ON school_passes(school_id,id);
CREATE TABLE IF NOT EXISTS removed_school_passes(
 pass_id INTEGER PRIMARY KEY REFERENCES school_passes(id));
CREATE TABLE IF NOT EXISTS school_visits(
 school_id INTEGER NOT NULL, user_id INTEGER NOT NULL, first_at INTEGER NOT NULL,
 is_new INTEGER NOT NULL, PRIMARY KEY(school_id,user_id));
CREATE UNIQUE INDEX IF NOT EXISTS school_new_once ON school_visits(user_id) WHERE is_new=1;
"""
ROLES = {"бариста":"barista", "бармен":"bar", "официант":"waiter"}
LABELS = {v:k for k,v in ROLES.items()}
def owner(bot, msg):
    uid = msg.get("from", {}).get("id")
    chat = msg.get("chat", {})
    return (chat.get("type") == "private" and chat.get("id") == uid
            and uid in bot.ADMIN_IDS and str(uid) == os.getenv("SCHOOL_OWNER_ID", "").strip())

def claim(con, payload, uid):
    if not re.fullmatch(r"sch_[a-f0-9]{32}", payload):
        return None
    # Acquire the write lock before reading. Two simultaneous starts cannot both win.
    with con:
        con.execute("""UPDATE school_passes SET bound=? WHERE token=? AND bound IS NULL
                    AND revoked=0 AND school_id IN (SELECT id FROM school_links WHERE active=1)""",
                    (uid, payload[4:]))
        return con.execute("""SELECT s.id,s.prof,p.id AS pid FROM school_passes p JOIN school_links s
                    ON s.id=p.school_id WHERE p.token=? AND p.bound=? AND p.revoked=0
                    AND s.active=1""", (payload[4:],uid)).fetchone()


def record(con, sid, uid, new):
    with con:
        con.execute("INSERT OR IGNORE INTO school_visits VALUES(?,?,?,?)",
                    (sid, uid, int(time.time()), int(new)))

def report(con, sid):
    # Only first-ever bot starts get credit for subsequent conversions.
    return con.execute("""
        SELECT count(DISTINCT v.user_id),
          count(DISTINCT CASE WHEN v.is_new THEN v.user_id END),
          count(DISTINCT CASE WHEN e.type='subscribed' THEN v.user_id END),
          count(DISTINCT CASE WHEN e.type='anketa_pub' THEN v.user_id END)
        FROM school_visits v LEFT JOIN events e ON v.is_new AND e.user_id=v.user_id
          AND e.ts>=v.first_at AND e.type IN ('subscribed','anketa_pub')
        WHERE v.school_id=?""", (sid,)).fetchone()

def qr_png(url):
    import segno
    buf = io.BytesIO()
    segno.make_qr(url, error="m").save(buf, kind="png", scale=18, border=4)
    return buf.getvalue()

def title(row):
    return f"{row['id']}. {html.escape(row['title'])} · {LABELS[row['prof']]}"

def issue(con, sid, request):
    with con:
        con.execute("""INSERT INTO school_passes(school_id,token,request)
                    SELECT id,?,? FROM school_links WHERE id=? AND active=1
                    ON CONFLICT(request) DO NOTHING""", (secrets.token_hex(16),request,sid))
        row=con.execute("""SELECT p.id FROM school_passes p JOIN school_links s ON s.id=p.school_id
                           WHERE p.request=? AND p.school_id=? AND p.revoked=0 AND s.active=1""",
                        (request,sid)).fetchone()
        return row[0] if row else None


def header_png():
    return Path(__file__).with_name("brand").joinpath("schools.png").read_bytes()


def summary(con,sid):
    return tuple(con.execute("""SELECT count(*),count(bound),coalesce(max(id),0)
        FROM school_passes WHERE school_id=? AND revoked=0""",(sid,)).fetchone())


def invalidate(con, condition, value):
    # Keep historical counts and IDs. Never reuse a pass ID or an old token.
    if condition not in ("school_id","id"):
        raise ValueError(condition)
    where=f"SELECT id FROM school_passes WHERE {condition}=?"
    con.execute(f"UPDATE school_passes SET revoked=1 WHERE {condition}=?",(value,))
    con.execute(f"DELETE FROM grad_queue WHERE pass_id IN ({where})",(value,))
    con.execute(f"UPDATE grad_profiles SET alerts=0 WHERE pass_id IN ({where})",(value,))
    con.execute(f"UPDATE grad_menu SET in_main=1 WHERE pass_id IN ({where})",(value,))


def remove_school(con,sid,expected):
    with con:
        # Acquire a write lock before checking for newly activated invitations.
        if not con.execute("UPDATE school_links SET active=active WHERE id=? AND active=1",(sid,)).rowcount:
            return False
        if summary(con,sid)!=tuple(expected):
            return False
        invalidate(con,"school_id",sid)
        con.execute("UPDATE school_demo_links SET token=NULL WHERE school_id=?", (sid,))
        demo.forget(sid)
        # New schools with the same spelling must get a fresh ID and empty statistics.
        con.execute("UPDATE school_links SET active=0,normalized=? WHERE id=?",
                    ("\x00archived:"+str(sid),sid))
        return True


def remove_pass(con,pid,expected,hide):
    with con:
        if not con.execute("""UPDATE school_passes SET revoked=1 WHERE id=?
                AND (bound IS NOT NULL)=? AND revoked=?
                AND school_id IN (SELECT id FROM school_links WHERE active=1)
                AND id NOT IN (SELECT pass_id FROM removed_school_passes)""",
                (pid,*expected)).rowcount:
            return False
        invalidate(con,"id",pid)
        if hide:
            con.execute("INSERT INTO removed_school_passes VALUES(?)",(pid,))
        return True


def upload(bot, fields, png, mid):
    """One photo message. Swap logo and QR in place without sending extra files."""
    boundary = "school" + secrets.token_hex(16)
    method = "editMessageMedia" if mid else "sendPhoto"
    key = "upload" if mid else "photo"
    parts = []
    for k,v in fields.items():
        value = json.dumps(v,ensure_ascii=False) if isinstance(v,dict) else str(v)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="school.png"\r\nContent-Type: image/png\r\n\r\n'.encode())
    body = b"".join(parts) + png + f"\r\n--{boundary}--\r\n".encode()
    c = bot.FastHTTPS("api.telegram.org",timeout=30)
    try:
        c.request("POST",f"/bot{bot.TOKEN}/{method}",body=body,
                  headers={"Content-Type":f"multipart/form-data; boundary={boundary}"})
        result = json.loads(c.getresponse().read())
    finally:
        c.close()
    if not result.get("ok"):
        raise bot.TgError(result.get("description","Upload failed"))
    return result["result"]


def session(con, uid):
    row = con.execute("SELECT value FROM state WHERE key=?", (f"schools:{uid}",)).fetchone()
    return json.loads(row[0]) if row else None


def show(bot, con, uid, st, notice=""):
    page, *args = st["stack"][-1]
    actions, rows = [], []
    def button(label,*action):
        rows.append([(label,f"sc:{nonce}:{len(actions)}")])
        actions.append(action)
    nonce = secrets.token_hex(8)
    photo = None
    if page=="list":
        offset = args[0]
        text = "🎓 <b>Школы и приглашения</b>\n\nВыбери школу, чтобы создать ссылку для выпускника или посмотреть приглашения."
        button("➕ Добавить школу","add")
        items = con.execute("SELECT * FROM school_links WHERE active=1 ORDER BY id LIMIT 7 OFFSET ?",(offset,)).fetchall()
        for item in items[:6]:
            button(f"{item['title']} · {LABELS[item['prof']]}","school",item["id"])
        if len(items)>6:
            button("Далее →","list",offset+6)
    elif page=="add":
        text = "🎓 <b>Какое направление у группы?</b>"
        for name,prof in ROLES.items():
            button(name.capitalize(),"name",prof)
    elif page=="name":
        text = f"🎓 <b>{LABELS[args[0]].capitalize()}</b>\n\nНапиши название школы одним сообщением до 48 символов."
    elif page in ("school","confirm_school"):
        sid = args[0]
        school = con.execute("SELECT * FROM school_links WHERE id=? AND active=1", (sid,)).fetchone()
        if not school:
            st["stack"]=[["list",0]]
            return show(bot,con,uid,st,"Эта школа уже удалена.\\n\\n")
        if page=="confirm_school":
            counts=summary(con,sid)
            text=(f"🗑 <b>Удалить школу?</b>\n{title(school)}\n\n"
                  f"Действующих приглашений — {counts[0]}. Из них активировано — {counts[1]}.\n\n"
                  "Школа исчезнет из списка. Все ссылки и QR-коды этого направления перестанут работать. "
                  "Выпускники потеряют доступ к этому кабинету и его рассылке. "
                  "Другие направления, анкеты и обычные подписки сохранятся.\n\n"
                  "Повторное создание школы не вернёт доступ по старым ссылкам.")
            button("🗑 Да, удалить школу","remove_school",sid,list(counts))
        else:
            total,new,joined,profiles=report(con,sid)
            text = (f"🎓 <b>{title(school)}</b>\n\nПо приглашениям вошли — {total}\n"
                    f"Впервые открыли бота — {new}\nИз них подписались на канал — {joined}\n"
                    f"Опубликовали анкету — {profiles}\n\nДля каждого выпускника создай отдельную ссылку.")
            button("➕ Одноразовая ссылка","issue",sid)
            button("🎟 Приглашения","passes",sid,0)
            button("👁 Демоверсия","demo",sid)
            button("🗑 Удалить школу","confirm_school",sid)
    elif page=="demo":
        sid=args[0]
        school=con.execute("SELECT * FROM school_links WHERE id=? AND active=1",(sid,)).fetchone()
        if not school:
            st["stack"]=[["list",0]]
            return show(bot,con,uid,st,"Школа недоступна.\n\n")
        token=demo.link(con,sid)
        text=f"👁 <b>Демоверсия</b> · {title(school)}\n\n"
        if token:
            url=f"https://t.me/{bot.BOT_USERNAME}?start=demo_{token}"
            text+=f"Скопируй ссылку для представителей школы. Открывать можно многократно без подписки.\n\n<code>{url}</code>"
            button("Отключить демоссылку","demo_off",sid,token)
        else:
            text+="Ссылки пока нет. Демо не расходует приглашения выпускников."
            button("👁 Создать демоверсию","demo_on",sid)
        text+="\n\n<b>За всё время, включая повторные переходы</b>\n"+demo.report(con,sid)
        button("Обновить статистику","demo_refresh",sid)
    elif page=="passes":
        sid,offset=args
        items=con.execute("SELECT * FROM school_passes WHERE school_id=? AND id NOT IN (SELECT pass_id FROM removed_school_passes) ORDER BY id DESC LIMIT 7 OFFSET ?",
                          (sid,offset)).fetchall()
        if not items and offset:
            st["stack"].pop()
            return show(bot,con,uid,st,notice)
        school=con.execute("SELECT * FROM school_links WHERE id=? AND active=1",(sid,)).fetchone()
        if not school:
            st["stack"]=[["list",0]]
            return show(bot,con,uid,st,"Школа удалена.\n\n")
        text = f"🎟 <b>Приглашения</b>\n{title(school)}"
        if not items:
            text+="\n\nПриглашений пока нет."
        for item in items[:6]:
            status="отозвано" if item["revoked"] else "активировано" if item["bound"] else "свободно"
            button(f"№{item['id']} · {status}","pass",item["id"])
        if len(items)>6:
            button("Далее →","passes",sid,offset+6)
    elif page in ("pass","confirm","confirm_delete"):
        pid=args[0]
        item=con.execute("""SELECT p.*,s.prof,s.title FROM school_passes p JOIN school_links s
                         ON s.id=p.school_id WHERE p.id=? AND s.active=1
                         AND p.id NOT IN (SELECT pass_id FROM removed_school_passes)""",(pid,)).fetchone()
        if not item:
            st["stack"]=[["list",0]]
            return show(bot,con,uid,st,"Приглашение больше недоступно.\n\n")
        expected=[int(item["bound"] is not None),item["revoked"]]
        text=f"🎟 <b>Приглашение №{pid}</b>\n{html.escape(item['title'])} · {LABELS[item['prof']]}\n\n"
        if page in ("confirm","confirm_delete"):
            hide=page=="confirm_delete"
            if item["revoked"]:
                text+="Ссылка уже не действует. Удалить её из списка?"
            else:
                text+="Ссылка и QR-код перестанут работать."
                if item["bound"] is not None:
                    text+=" Выпускник потеряет доступ к этому кабинету и его уведомлениям. Анкета и обычная подписка сохранятся."
                text+="\n\n"+("Приглашение исчезнет из списка." if hide else "Приглашение останется в списке с пометкой «отозвано».")
            button("🗑 Да, удалить ссылку" if hide else "Да, отозвать","remove_pass" if hide else "revoke",pid,expected)
        elif item["revoked"]:
            text+="Приглашение отозвано."
        else:
            if item["bound"]:
                text+="Активировано. Повторный вход доступен только с того же аккаунта."
            else:
                url=f"https://t.me/{bot.BOT_USERNAME}?start=sch_{item['token']}"
                text+=f"Передай ссылку или QR-код одному выпускнику. Первое нажатие «Старт» закрепит приглашение за его аккаунтом.\n\n<code>{url}</code>"
                try:
                    photo=qr_png(url)
                except ImportError:
                    text+="\n\nДля QR-кода установи segno на сервере."
            button("Отозвать приглашение","confirm",pid)
        if page=="pass":
            button("🗑 Удалить ссылку","confirm_delete",pid)
    if len(st["stack"])>1:
        button("← Назад","back")
    if len(st["stack"])>2:
        button("🎓 К списку школ","root")
    mid=st.get("mid")
    fields=dict(chat_id=uid,reply_markup=bot.kb(rows))
    caption=dict(caption=notice+text,parse_mode="HTML")
    if not mid:
        result=upload(bot,dict(fields,**caption),header_png(),None)
        st.update(mid=result["message_id"],logo=result["photo"][-1]["file_id"])
    elif photo is not None or st.get("qr"):
        fields.update(message_id=mid,media=dict(type="photo",media="attach://upload" if photo else st["logo"],**caption))
        if photo:
            upload(bot,fields,photo,mid)
        else:
            bot.tg("editMessageMedia",**fields)
    else:
        bot.tg("editMessageCaption",message_id=mid,**fields,**caption)
    st.update(qr=bool(photo),nonce=nonce,actions=actions)
    with con:
        con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)",(f"schools:{uid}",json.dumps(st)))


def message(bot, con, msg):
    text=msg.get("text") or ""
    cmd=text.split()[:1]==["/schools"]
    if not owner(bot,msg):
        return cmd
    uid=msg["from"]["id"]
    if cmd:
        # A typed command starts a visible card. Only callbacks reuse its message.
        show(bot,con,uid,{"stack":[["list",0]]})
        return True
    st=session(con,uid)
    if not st or st["stack"][-1][0]!="name":
        return False
    if text.startswith("/"):
        with con:
            con.execute("DELETE FROM state WHERE key=?",(f"schools:{uid}",))
        return False
    name=" ".join(text.split())
    if "\x00" in name or not 1<=len(name)<=48 or not any(c.isalnum() for c in name):
        show(bot,con,uid,st,"Проверь название школы.\n\n")
        return True
    prof=st["stack"][-1][1]
    with con:
        con.execute("""INSERT INTO school_links(title,normalized,prof,token) VALUES(?,?,?,?)
                    ON CONFLICT(normalized,prof) DO NOTHING""",(name,name.casefold(),prof,secrets.token_hex(16)))
        sid=con.execute("SELECT id FROM school_links WHERE normalized=? AND prof=?",(name.casefold(),prof)).fetchone()[0]
    st["stack"]=[["list",0],["school",sid]]
    show(bot,con,uid,st)
    return True


def callback(bot,con,cq):
    msg=cq.get("message") or {}
    uid=cq["from"]["id"]
    if not owner(bot,{"from":cq["from"],"chat":msg.get("chat",{})}):
        return bot._answer(cq["id"])
    st=session(con,uid)
    match=re.fullmatch(r"sc:([0-9a-f]{16}):([0-9])",cq.get("data",""))
    if (not st or msg.get("message_id")!=st["mid"] or not match or match[1]!=st["nonce"]
            or int(match[2])>=len(st["actions"])):
        return bot._answer(cq["id"],"Кнопка устарела. Открой /schools.")
    bot._answer(cq["id"])
    action,*args=st["actions"][int(match[2])]
    stack=st["stack"]
    if action=="back":
        stack.pop()
    elif action=="root":
        st["stack"]=[["list",0]]
    elif action in ("demo_on","demo_off","demo_refresh"):
        if stack[-1]!=["demo",args[0]]:
            return
        if action=="demo_on":
            demo.link(con,args[0],create=True)
        elif action=="demo_off" and demo.link(con,args[0])==args[1]:
            demo.revoke(con,args[0])
    elif action=="issue":
        pid=issue(con,args[0],st["nonce"])
        if not pid:
            st["stack"]=[["list",0]]
            return show(bot,con,uid,st,"Школа недоступна.\n\n")
        stack.append(["pass",pid])
    elif action=="remove_school":
        if stack[-1]!=["confirm_school",args[0]]:
            return
        ok=remove_school(con,*args)
        st["stack"]=[["list",0]]
        return show(bot,con,uid,st,"Школа удалена.\n\n" if ok else "Список приглашений изменился. Проверь школу ещё раз.\n\n")
    elif action in ("revoke","remove_pass"):
        hide=action=="remove_pass"
        if stack[-1]!=["confirm_delete" if hide else "confirm",args[0]] or len(args)!=2:
            return
        ok=remove_pass(con,*args,hide)
        stack.pop()
        if not ok:
            return show(bot,con,uid,st,"Статус изменился. Проверь приглашение ещё раз.\n\n")
        if hide:
            stack.pop()
            return show(bot,con,uid,st,"Ссылка удалена.\n\n")
    else:
        stack.append([action,*args])
    show(bot,con,uid,st)
