"""Private school administration. Student links select a preset, never a permission."""
import html
import io
import json
from pathlib import Path
import os
import re
import secrets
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
        return con.execute("SELECT id FROM school_passes WHERE request=? AND school_id=?",
                           (request,sid)).fetchone()[0]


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
        text = "🎓 <b>Школы и приглашения</b>\n\nВыбери школу и направление или добавь новую пару."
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
    elif page=="school":
        sid = args[0]
        school = con.execute("SELECT * FROM school_links WHERE id=?", (sid,)).fetchone()
        total,new,joined,profiles=report(con,sid)
        text = (f"🎓 <b>{title(school)}</b>\n\nПо ссылкам вошли — {total} чел.\nВпервые в боте — {new}\n"
                f"Из новых подписались — {joined}\nИз новых опубликовали анкету — {profiles}\n\n"
                "Для каждого выпускника создай отдельное приглашение.")
        button("➕ Одноразовая ссылка","issue",sid)
        button("🎟 Приглашения","passes",sid,0)
    elif page=="passes":
        sid,offset=args
        items=con.execute("SELECT * FROM school_passes WHERE school_id=? ORDER BY id DESC LIMIT 7 OFFSET ?",
                          (sid,offset)).fetchall()
        text = "🎟 <b>Приглашения</b>" if items else "Приглашений пока нет."
        for item in items[:6]:
            status="отозвано" if item["revoked"] else "активировано" if item["bound"] else "свободно"
            button(f"№{item['id']} · {status}","pass",item["id"])
        if len(items)>6:
            button("Далее →","passes",sid,offset+6)
    elif page in ("pass","confirm"):
        pid=args[0]
        item=con.execute("""SELECT p.*,s.prof,s.title FROM school_passes p JOIN school_links s
                         ON s.id=p.school_id WHERE p.id=?""",(pid,)).fetchone()
        text=f"🎟 <b>Приглашение №{pid}</b>\n{html.escape(item['title'])} · {LABELS[item['prof']]}\n\n"
        if item["revoked"]:
            text+="Приглашение отозвано."
        elif page=="confirm":
            text+="Отозвать приглашение? Ссылка и QR-код перестанут работать."
            button("Да, отозвать","revoke",pid)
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
    if len(st["stack"])>1:
        button("← Назад","back")
    if len(st["stack"])>2:
        button("🎓 К списку школ","root")
    mid=st.get("mid")
    fields=dict(chat_id=uid,reply_markup=bot.kb(rows))
    caption=dict(caption=notice+text,parse_mode="HTML")
    if not mid:
        result=upload(bot,dict(fields,**caption),Path(__file__).with_name("brand").joinpath("logo.png").read_bytes(),None)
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
    st=session(con,uid)
    if cmd:
        if st:
            st["stack"]=[["list",0]]
            try:
                show(bot,con,uid,st)
                return True
            except bot.TgError as exc:
                if not any(k in str(exc).lower() for k in ("message to edit not found","message can't be edited")):
                    raise
        show(bot,con,uid,{"stack":[["list",0]]})
        return True
    if not st or st["stack"][-1][0]!="name":
        return False
    if text.startswith("/"):
        with con:
            con.execute("DELETE FROM state WHERE key=?",(f"schools:{uid}",))
        return False
    name=" ".join(text.split())
    if not 1<=len(name)<=48 or not any(c.isalnum() for c in name):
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
    elif action=="issue":
        stack.append(["pass",issue(con,args[0],st["nonce"])])
    elif action=="revoke":
        with con:
            con.execute("UPDATE school_passes SET revoked=1 WHERE id=?", (args[0],))
        stack.pop()
    else:
        stack.append([action,*args])
    show(bot,con,uid,st)
