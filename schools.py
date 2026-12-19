"""Private school administration. Student links select a preset, never a permission."""
import html
import io
import logging
import os
import re
import secrets
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS school_links(
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, normalized TEXT NOT NULL,
 prof TEXT NOT NULL, token TEXT UNIQUE NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 UNIQUE(normalized,prof));
CREATE TABLE IF NOT EXISTS school_visits(
 school_id INTEGER NOT NULL, user_id INTEGER NOT NULL, first_at INTEGER NOT NULL,
 is_new INTEGER NOT NULL, PRIMARY KEY(school_id,user_id));
CREATE UNIQUE INDEX IF NOT EXISTS school_new_once ON school_visits(user_id) WHERE is_new=1;
"""
ROLES = {"бариста":"barista", "бармен":"bar", "официант":"waiter"}
LABELS = {v:k for k,v in ROLES.items()}
HELP = ("🎓 <b>Школы</b>\n\nДобавить школу или получить её QR-код\n"
        "<code>/schools add бариста Название школы</code>\n"
        "Направления — бариста, бармен, официант.\n\n"
        "Отчёт и ссылка — /schools 1\nПовторить QR — /schools qr 1\n"
        "Отключить ссылку — /schools off 1\nВыдать новую — /schools renew 1\n"
        "Замени 1 на номер школы.")

def owner(bot, msg):
    uid = msg.get("from", {}).get("id")
    chat = msg.get("chat", {})
    return (chat.get("type") == "private" and chat.get("id") == uid
            and uid in bot.ADMIN_IDS and str(uid) == os.getenv("SCHOOL_OWNER_ID", "").strip())

def resolve(con, payload):
    if re.fullmatch(r"sch_[a-f0-9]{32}", payload):
        return con.execute("SELECT id,prof FROM school_links WHERE active=1 AND token=?",
                           (payload[4:],)).fetchone()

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

def command(bot, con, msg):
    if not owner(bot, msg):
        return
    uid = msg["from"]["id"]
    args = msg["text"].split(maxsplit=3)[1:]
    op = args[0] if args else "list"
    if op == "list" and (not args or len(args)==2 and re.fullmatch("[0-9]{1,8}",args[1])):
        offset = int(args[1]) if args else 0
        rows = con.execute("SELECT * FROM school_links WHERE id>? ORDER BY id LIMIT 16",
                           (offset,)).fetchall()
        lines = [HELP, ""]
        for r in rows[:15]:
            lines.append(title(r) + (" — /schools " if r["active"] else " ⏸ /schools ") + str(r["id"]))
        if len(rows)>15:
            lines.append(f"Дальше — /schools list {rows[14]['id']}")
        return bot.send(uid, "\n".join(lines))
    if op == "add" and len(args)==3 and args[1].casefold() in ROLES:
        name = " ".join(args[2].split())
        if not 1 <= len(name) <= 64 or not any(c.isalnum() for c in name):
            return bot.send(uid, "Укажи название школы до 64 символов.")
        prof = ROLES[args[1].casefold()]
        with con:
            con.execute("""INSERT INTO school_links(title,normalized,prof,token) VALUES(?,?,?,?)
                        ON CONFLICT(normalized,prof) DO NOTHING""",
                        (name,name.casefold(),prof,secrets.token_hex(16)))
        row = con.execute("SELECT * FROM school_links WHERE normalized=? AND prof=?",
                          (name.casefold(),prof)).fetchone()
    else:
        if len(args)==1 and op.isascii() and op.isdecimal():
            op, args = "show", ["show",op]
        if (len(args)!=2 or op not in ("show","qr","off","renew")
                or not re.fullmatch("[1-9][0-9]{0,7}",args[1])):
            return bot.send(uid, HELP)
        sid = int(args[1])
        with con:
            if op=="off":
                con.execute("UPDATE school_links SET active=0 WHERE id=?",(sid,))
            elif op=="renew":
                con.execute("UPDATE school_links SET active=1,token=? WHERE id=? AND active=0",
                            (secrets.token_hex(16),sid))
        row = con.execute("SELECT * FROM school_links WHERE id=?", (sid,)).fetchone()
        if not row:
            return bot.send(uid, "Школа не найдена. Список — /schools")
    sid = row["id"]
    total, new, joined, profiles = report(con, sid)
    url = f"https://t.me/{bot.BOT_USERNAME}?start=sch_{row['token']}"
    status = url if row["active"] else f"Ссылка отключена. Новая — /schools renew {sid}"
    bot.send(uid, f"🎓 <b>{title(row)}</b>\n\nЗапустили по ссылке — {total} чел.\n"
             f"Впервые в боте — {new}\nИз новых подписались — {joined}\n"
             f"Из новых опубликовали анкету — {profiles}\n\n{status}")
    if row["active"] and op in ("add","renew","qr"):
        try:
            png = qr_png(url)
            bot.PO._send_doc(uid, f"school-{sid}.png", png,
                             f"Делай Дело JOB · {LABELS[row['prof']]}\n{url}", mime="image/png")
        except Exception:
            logging.getLogger("ddbot").exception("School QR generation or delivery failed, id=%d",sid)
            bot.send(uid, f"Ссылка сохранена. Отправку QR-кода подтвердить не удалось. Повторить — /schools qr {sid}")
