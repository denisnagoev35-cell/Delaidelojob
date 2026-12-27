"""End-to-end pilot probe. Synthetic rows exist only in a private in-memory db."""
import json
import secrets
from contextlib import closing

import max_dialogs as mx


def temporary(c,uid,message,platform="tg"):
    if not isinstance(message,dict):
        return
    mid=message.get("message_id") if platform=="tg" else message.get("message",{}).get("body",{}).get("mid")
    if mid:
        with c:
            c.execute("INSERT OR REPLACE INTO mx_test_cleanup VALUES(?,?,?,?)",(platform,uid,str(mid),mx.now()+900))


def cleanup(b,c):
    for platform,uid,mid in c.execute("SELECT platform,uid,mid FROM mx_test_cleanup WHERE due<=? LIMIT 2",(mx.now(),)).fetchall():
        try:
            if platform=="tg":
                b.remove_prompt(uid,int(mid))
            else:
                mx.api.request(mx.api.API+"/messages?message_id="+mx.quote(mid,safe=""),None,method="DELETE")
        except Exception:
            mx.log.info("Test card cleanup unavailable")
        with c:
            c.execute("DELETE FROM mx_test_cleanup WHERE platform=? AND uid=? AND mid=?",(platform,uid,mid))


def profile():
    return dict(prof="kalyan", exp="lt1", place="msk", salary=6000, sched="shift")


def begin(b,c,admin):
    pilot=mx.get(c,"pilot")
    if admin not in b.ADMIN_IDS or mx.get(c,"mode")!="pilot" or not pilot.isdigit():
        b.send(admin,"Сначала открой закрытый тест через /maxpilot.")
        return
    record=dict(admin=admin,uid=int(pilot),token=secrets.token_hex(10),
                expires=mx.now()+900,step="pending")
    mx.put(c,"check",json.dumps(record))
    temporary(c,admin,b.send(admin,"🧪 Проверь MAX. Придут тестовая вакансия и анкета. Нажми кнопку под анкетой. На проверку есть 15 минут."))


def take(b,c,stage,next_stage,uid=None,admin=None,token=None):
    raw=mx.get(c,"check")
    if not raw:
        return
    r=json.loads(raw)
    if (r["step"]!=stage or r["expires"]<=mx.now() or r["admin"] not in b.ADMIN_IDS
            or mx.get(c,"mode")!="pilot" or str(r["uid"])!=mx.get(c,"pilot")
            or (uid is not None and r["uid"]!=uid) or (admin is not None and r["admin"]!=admin)
            or (token is not None and r["token"]!=token)):
        return
    # Compare-and-swap before network I/O: a replay must never send a second card.
    with c:
        if c.execute("UPDATE state SET value=? WHERE key='mx:check' AND value=?",
                     (json.dumps(dict(r,step=next_stage)),raw)).rowcount:
            return r


def seed(b,c,uid,ts):
    c.executescript(mx.SCHEMA)
    mx.put(c,"mode","pilot")
    mx.put(c,"pilot",uid)
    text="💨 Кальянщик — 6 000 ₽ за смену\n📍 Москва\nГрафик 2/2 · можно без опыта"
    c.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(1,?,?,?,0)",(ts,text,"#км"))
    b.PB.store(c,1,ts,text,dict(prof="kalyan",profs=["kalyan"],city="Москва",
               cities=["Москва"],unit="shift",sal_min=6000,sal_max=6000,schedule="2/2",noexp=1),"rules")
    c.execute("INSERT INTO anketa(user_id,data,created,active) VALUES(?,?,?,1)",(uid,json.dumps(profile()),ts))
    for kind in ("jobs","employer"):
        query=dict(prof="kalyan",place="msk",exp="lt1",salary=5000,schedule="any")
        c.execute("INSERT INTO mx_alerts VALUES(?,?,?,?)",(uid,kind,json.dumps(query),ts-1000))
    c.commit()


def run(b,c):
    r=take(b,c,"pending","running")
    if not r:
        return
    try:
        with closing(b.db_connect(":memory:")) as sandbox:
            seed(b,sandbox,r["uid"],mx.now())
            sent=mx.alerts(b,sandbox,probe=dict(r,cleanup=lambda msg: temporary(c,r["uid"],msg,"max")))
        if sent!={"jobs","employer"}:
            raise RuntimeError("Incomplete matches")
        take(b,c,"running","preview",token=r["token"])
    except Exception as exc:
        take(b,c,"running","failed",token=r["token"])
        b.send(r["admin"],f"⚠️ Проверка MAX · {type(exc).__name__} {getattr(exc,'code','')}. Одна из карточек могла прийти.")


def preview(b,c,uid,token,cid):
    r=take(b,c,"preview","contact",uid=uid,token=token)
    try:
        mx.call("/answers?callback_id="+mx.quote(cid,safe=""),{"notification":"Проверь Telegram" if r else "Тест завершён или устарел"})
    except Exception:
        pass
    if r:
        markup=b.kb([[("🧪 Проверить запрос контакта","mxcheck:"+token)]])
        temporary(c,r["admin"],b.AN.post(r["admin"],profile(),None,True,pilot_markup=markup))


def contact(b,c,cq):
    admin=cq["from"]["id"]
    chat=cq.get("message",{}).get("chat",{}).get("id")
    token=cq["data"].partition(":")[2]
    r=take(b,c,"contact","done",admin=admin,token=token) if admin==chat else None
    b._answer(cq["id"],None if r else "Проверка устарела или уже выполнена.")
    if r:
        try:
            result=mx.send(r["uid"],"🧪 Тест · твоей анкетой заинтересовались!\nЗаведение — кофейня «Пример».\nКонтакты не передавались.")
        except Exception:
            b.send(admin,"⚠️ MAX не подтвердил уведомление о запросе контакта.")
            return
        temporary(c,r["uid"],result,"max")
        temporary(c,admin,b.send(admin,"✅ MAX принял уведомление о запросе контакта. Проверь его в диалоге. Публикаций в общем чате не было."))
