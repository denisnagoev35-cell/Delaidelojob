"""MAX private dialogs. Only Telegram can provision and manage this adapter."""
import hashlib
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
from urllib.parse import quote
from http.server import BaseHTTPRequestHandler, HTTPServer
import max_delivery as api
import max_metrics as metrics

log = logging.getLogger(__name__)
HOME = ("🏠 Главное меню", "home")
SCHEMA = """
CREATE TABLE IF NOT EXISTS mx_wait(uid INTEGER PRIMARY KEY, nonce TEXT, due INTEGER, expires INTEGER);
CREATE TABLE IF NOT EXISTS mx_test_cleanup(platform TEXT,uid INTEGER,mid TEXT,due INTEGER,PRIMARY KEY(platform,uid,mid));
CREATE TABLE IF NOT EXISTS mx_draft(uid INTEGER, flow TEXT, saved INTEGER, data TEXT, PRIMARY KEY(uid,flow));
CREATE TABLE IF NOT EXISTS mx_people(uid INTEGER PRIMARY KEY, source TEXT, first_seen INTEGER,
 last_seen INTEGER, dialog TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS mx_events(uid INTEGER, ts INTEGER, kind TEXT);
CREATE TABLE IF NOT EXISTS mx_seen(id TEXT PRIMARY KEY, ts INTEGER);
CREATE TABLE IF NOT EXISTS mx_alerts(uid INTEGER, kind TEXT, query TEXT, cursor INTEGER, PRIMARY KEY(uid,kind));
CREATE TABLE IF NOT EXISTS mx_cards(mid TEXT PRIMARY KEY, uid INTEGER, ids TEXT, buttons TEXT, created INTEGER, day INTEGER);
CREATE TABLE IF NOT EXISTS mx_inbox(id TEXT PRIMARY KEY, body TEXT, ts INTEGER);
""" + metrics.SCHEMA


def now():
    return int(time.time())


def get(c, key, default=""):
    row = c.execute("SELECT value FROM state WHERE key=?", ("mx:"+key,)).fetchone()
    return row[0] if row else default


def put(c, key, value):
    c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", ("mx:"+key, str(value)))
    c.commit()


def call(path, body=None):
    return api.request(api.API+path, None if body is None else json.dumps(body).encode())


def message_body(text, buttons):
    rows = []
    for label, action in buttons:
        btn = {"type":"link","url":action} if action.startswith("https://") else {"type":"callback","payload":action}
        rows.append([dict(btn, text=label)])
    data = {"text":text, "format":"html"}
    if rows:
        data["attachments"] = [{"type":"inline_keyboard","payload":{"buttons":rows}}]
    return data


def send(uid, text, buttons=()):
    return call("/messages?user_id="+str(uid)+"&disable_link_preview=true",
                message_body(text,buttons))


def menu_screen(c,uid,text,buttons,*,lower=False):
    # Only IDs returned by our own menu sends are eligible for edits.
    key="menu:"+str(uid)
    saved=json.loads(get(c,key,"{}"))
    mid=saved.get("mid")
    previous=mid
    if mid and not lower and now()-saved["created"] < 7*86400-60:
        payload=message_body(text,buttons)
        payload["notify"]=False
        payload.setdefault("attachments",[])
        path=api.API+"/messages?message_id="+quote(mid,safe="")
        for attempt in range(2):
            delay=saved.get("edited",0)+0.55-time.time()
            if delay>0:
                time.sleep(min(delay,0.55))
            try:
                result=api.request(path,json.dumps(payload).encode(),method="PUT")
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code==429 and not attempt:
                    time.sleep(1)
                    continue
                if exc.code not in (403,404,410):
                    raise
                break
            if result.get("success") is False:
                raise RuntimeError("MAX menu edit rejected")
            saved["edited"]=time.time()
            put(c,key,json.dumps(saved))
            return mid,saved["created"]
    response=send(uid,text,buttons)
    mid=response.get("message",{}).get("body",{}).get("mid")
    if isinstance(mid,str) and mid:
        stamp=now()
        put(c,key,json.dumps({"mid":mid,"created":stamp}))
        if lower and previous and previous!=mid:
            try:
                api.request(api.API+"/messages?message_id="+quote(previous,safe=""),None,method="DELETE")
                c.execute("DELETE FROM mx_cards WHERE mid=?",(previous,))
                c.commit()
            except Exception:
                log.info("Could not retire prior MAX menu")
        return mid,stamp


def notify(uid, text):
    try:
        send(-uid, text, [HOME])
    except Exception as exc:
        log.warning("MAX notification failed: %s", type(exc).__name__)


def summary(c, since=0):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='mx_people'").fetchone():
        return []
    n = c.execute("SELECT count(*) FROM mx_people WHERE source!='pilot' AND first_seen>=?", (since,)).fetchone()[0]
    tg = c.execute("SELECT count(*) FROM users WHERE first_seen>=?", (since,)).fetchone()[0]
    counts = dict(c.execute("SELECT kind,count(distinct uid) FROM mx_events WHERE ts>=? GROUP BY kind",(since,)))
    lines = ["", "<b>Аккаунты · без объединения пользователей</b>",
             f"Всего {tg+n} · Telegram {tg} · MAX {n}",
             "MAX · уникальные пользователи за период",
             " · ".join(f"{k} {counts.get(k,0)}" for k in ("Расчёт","Сравнение","Подбор","Анкета","Работодатель"))]
    for src,num in c.execute("SELECT source,count(*) FROM mx_people WHERE source!='pilot' AND first_seen>=? GROUP BY source ORDER BY 2 DESC LIMIT 12",(since,)):
        lines.append(f"MAX · {html.escape(src)} — {num}")
    return lines


def refresh_link(b,c):
    name=call("/me")["username"].lstrip("@")
    if not re.fullmatch(r"[a-zA-Z0-9_]+",name):
        raise ValueError("Invalid MAX username")
    root=f"https://max.ru/{name}?start="
    put(c,"bot_url",root)
    put(c,"tg_bot",b.BOT_USERNAME.lstrip("@"))
    return root


def links(b,c,uid):
    if get(c,"mode")!="live":
        return b.send(uid,"Публичный режим MAX выключен.")
    try:
        root=refresh_link(b,c)
    except Exception:
        return b.send(uid,"Не удалось получить ссылку через MAX. Повтори /maxlinks позже.")
    form=b.AN.MODE=="on"
    employer=b.AN.EMP_MODE=="on"
    lines=["👋 <b>Добро пожаловать в «Делай Дело JOB»</b>",
           "Работа и подработка в ресторанах, кафе, барах и кальянных Москвы и области.",
           "<b>Ищешь работу?</b>",
           f'💰 <a href="{root}salary_pin">Узнать свою ставку</a> и сравнить её с предложениями работодателей.',
           f'🔎 <a href="{root}jobs_pin">Подобрать вакансии</a> по опыту, графику и ставке. После подбора можно включить уведомления.']
    if form:
        lines.append(f'📝 <a href="{root}anketa_pin">Оставить анкету</a> в MAX. Бот опубликует её в Telegram без имени и телефона.')
    lines.extend(["<b>Поиск по профессии</b>",
                  "#км #пкм #универсал #бармен #бариста #официант #повар #хостес #администратор #менеджер #хозперсонал",
                  "<b>Что ещё публикуем?</b>\nПн — ТОП-10 вакансий недели\nПт — «Общепит в цифрах»\nРаз в месяц — индекс зарплат HoReCa.",
                  "<b>Ищете сотрудника?</b>"])
    if employer:
        lines.append(f'🔍 <a href="{root}kandidaty_pin">Найти кандидатов</a> в MAX. Для запроса контакта понадобится Telegram.')
    lines.append(f'📢 <a href="{api.PLACEMENT_URL}">Разместить вакансию</a>')
    b.send(uid,"\n\n".join(lines))
    ads=[("Яндекс Директ","salary_ya_direct"),("Telegram Ads","salary_tgads"),
         ("Сайт","salary_site"),("Подбор с сайта","jobs_site")]
    if form:
        ads.append(("Анкета из вакансии","anketa_post"))
    b.send(uid,"<b>Ссылки MAX · первый запуск</b>\n\n"+"\n\n".join(
        f"{label}\n<code>{root}{tag}</code>" for label,tag in ads)+
        "\n\nИсточники — /maxstats. Закреп выше отправлен только тебе."+
        ("" if form else "\n⚠️ Публичные анкеты выключены. Проверь ANKETA_MODE.")+
        ("" if employer else "\n⚠️ Поиск кандидатов выключен. Проверь EMP_MODE."))


def admin(b,c,msg):
    raw=(msg.get("text") or "").strip()
    cmd=raw.split("@")[0].strip()
    if raw and raw.split()[0].split("@")[0]=="/maxstats":
        cmd="/maxstats"
    if cmd not in ("/maxpilot","/maxoff","/maxstats","/maxon","/maxhook","/maxcheck","/maxlinks"):
        return False
    uid = msg.get("from",{}).get("id")
    if uid not in b.ADMIN_IDS or msg.get("chat",{}).get("id") != uid:
        return True
    if not os.getenv("MAX_BOT_TOKEN"):
        b.send(uid,"Нет MAX_BOT_TOKEN.")
        return True
    if cmd == "/maxlinks":
        links(b,c,uid)
    elif cmd == "/maxcheck":
        import max_check
        max_check.begin(b,c,uid)
    elif cmd == "/maxstats":
        ts=now()
        since,title,_=b.stats_period(raw,ts)
        lines=["Режим MAX · "+get(c,"mode","off")]+metrics.report(c,since,title,ts)
        for block in metrics.chunks(lines):
            b.send(uid,block)
    elif cmd == "/maxoff":
        put(c,"check","")
        put(c,"mode","off")
        c.execute("DELETE FROM mx_inbox")
        put(c,"pilot","")
        put(c,"invite","")
        b.send(uid,"Диалоги MAX остановлены. Публикации в канал продолжаются.")
    elif cmd == "/maxhook":
        url=os.getenv("MAX_WEBHOOK_URL","")
        if not hook_ready.is_set() or not re.fullmatch(r"https://[a-zA-Z0-9.-]+/maxhook",url):
            b.send(uid,"Нужны MAX_WEBHOOK_URL вида https://домен/maxhook и MAX_WEBHOOK_SECRET. Проверь HTTPS и прокси.")
            return True
        try:
            with hook_lock:
                if any(row.get("url") != url for row in subscriptions()):
                    b.send(uid,"У бота есть другой webhook. Подписки не менялись.")
                    return True
                response=register_hook(url)
            b.send(uid,"Webhook зарегистрирован. Проверь /maxpilot." if response.get("success") else "MAX не подтвердил регистрацию.")
        except Exception as exc:
            b.send(uid,f"Не удалось зарегистрировать webhook. Код {getattr(exc,'code','—')}")
    elif cmd == "/maxon":
        if get(c,"mode")!="pilot" or not os.getenv("MAX_WEBHOOK_SECRET") or get(c,"verified")!=hook_id() or not hook_ready.is_set():
            b.send(uid,"Сначала проверь webhook MAX через /maxpilot.")
        else:
            tester=get(c,"pilot")
            if tester:
                c.execute("DELETE FROM mx_alerts WHERE uid=?",(tester,))
                c.execute("DELETE FROM mx_people WHERE uid=? AND source='pilot'",(tester,))
                c.execute("DELETE FROM mx_events WHERE uid=? AND kind='pilot'",(tester,))
            put(c,"mode","live")
            b.send(uid,"Пользовательские диалоги MAX открыты.")
    elif get(c,"mode") == "live":
        b.send(uid,"MAX уже работает. /maxstats")
    else:
        try:
            name = call("/me")["username"]
            if not os.getenv("MAX_WEBHOOK_SECRET") and call("/subscriptions").get("subscriptions"):
                b.send(uid,"У MAX уже подключён webhook. Проверь настройки перед тестом.")
                return True
        except Exception:
            b.send(uid,"Не удалось проверить подключение MAX.")
            return True
        code = secrets.token_hex(12)
        put(c,"check","")
        put(c,"pilot","")
        put(c,"verified","")
        put(c,"invite",code)
        put(c,"expires",now()+900)
        put(c,"mode","pilot")
        b.send(uid,f'Закрытый тест на один аккаунт. <a href="https://max.ru/{name}?start={code}">Открыть MAX</a>'
                   f'\nЕсли меню не появилось, отправь боту в MAX <code>/start {code}</code> в течение 15 минут.'
                   '\nАнкета в тесте идёт только администраторам Telegram. /maxoff — остановить.')
    return True


def membership(uid):
    channel=os.getenv("MAX_CHANNEL_ID","").strip()
    if not re.fullmatch(r"-?\d+",channel):
        return None
    try:
        rows=call(f"/chats/{channel}/members?user_ids={uid}")["members"]
        if not isinstance(rows,list):
            return None
        if not rows:
            return False
        return True if any(int(r["user_id"])==uid for r in rows) else None
    except Exception as exc:
        log.warning("MAX membership check failed: %s",type(exc).__name__)
        return None


def channel_link(c):
    configured=os.getenv("MAX_CHANNEL_URL","").strip()
    if re.fullmatch(r"https://max\.ru/[^\s]+",configured):
        return configured
    channel=os.getenv("MAX_CHANNEL_ID","").strip()
    if not re.fullmatch(r"-?\d+",channel):
        return ""
    key="join:"+channel
    cached=json.loads(get(c,key,"{}"))
    if cached.get("until",0)>now():
        return cached["url"]
    try:
        url=call("/chats/"+channel).get("link") or ""
        if re.fullmatch(r"https://max\.ru/[^\s]+",url):
            put(c,key,json.dumps(dict(url=url,until=now()+1800)))
            return url
    except Exception as exc:
        log.warning("MAX channel link unavailable: %s",type(exc).__name__)
    return ""


def locked_feature(action,s):
    if action in ("home","alerts","form","salary","employer") or action.startswith("off="):
        return
    if action in ("subjobs","subemp","weekly"):
        return "Уведомления"
    if action=="week":
        return "Обзор недели"
    if action in ("jobs","same") or action.startswith("view="):
        return "Подбор вакансий"
    trail=s.get("trail",[])
    if action=="back":
        trail=trail[:-1]
        if not trail or (trail[-1].startswith("exp=") and trail[0]=="salary"):
            return
    if s.get("flow")=="jobs":
        return "Подбор вакансий"
    if action=="compare" or "compare" in trail:
        return "Сравнение ставок"
    if "week" in trail:
        return "Обзор недели"


def check_waiting(b,c):
    ts=now()
    with c:
        c.execute("DELETE FROM mx_wait WHERE expires<=?",(ts,))
    for uid,nonce,expires in c.execute("SELECT uid,nonce,expires FROM mx_wait WHERE due<=? ORDER BY due LIMIT 2",(ts,)).fetchall():
        row=c.execute("SELECT dialog FROM mx_people WHERE uid=?",(uid,)).fetchone()
        state=json.loads(row[0]) if row else {}
        if state.get("nonce")!=nonce or not state.get("gate") or get(c,"mode")!="live":
            with c:
                c.execute("DELETE FROM mx_wait WHERE uid=?",(uid,))
            continue
        with c:
            delay=10 if expires-ts>1680 else 60
            c.execute("UPDATE mx_wait SET due=? WHERE uid=?",(ts+delay,uid))
        dialog(b,c,uid,nonce+":retry",automatic=True)


def dialog(b,c,u,action="",text="",source="direct",*,lower=False,automatic=False):
    ts = now()
    live=get(c,"mode")=="live"
    if live and source=="pilot":
        source="direct"
    fresh=c.execute("INSERT OR IGNORE INTO mx_people(uid,source,first_seen,last_seen) VALUES(?,?,?,?)",(u,source,ts,ts)).rowcount
    raw,last = c.execute("SELECT dialog,last_seen FROM mx_people WHERE uid=?",(u,)).fetchone()
    s = json.loads(raw) if last>ts-86400 else {}
    c.commit()
    if live and fresh:
        initial=membership(u)
        metrics.observe(c,u,initial,ts,first=True)
    lower=lower or bool(text)
    replay=False
    roots=("salary","jobs","form","employer")
    def draft(flow):
        row=c.execute("SELECT data FROM mx_draft WHERE uid=? AND flow=? AND saved>?",(u,flow,ts-86400)).fetchone()
        return json.loads(row[0]) if row else None

    def event(kind):
        if replay or get(c,"mode")=="pilot":
            return
        c.execute("INSERT INTO mx_events VALUES(?,?,?)",(u,ts,kind))
        c.commit()

    def screen(title, options=(), step="", menu=True, profiles=None):
        nonce = secrets.token_hex(5)
        opts = list(options)
        in_ad_quiz = s.get("ad_entry") and s.get("flow")=="salary" and (
            action=="salary" or action.startswith(("prof=","reg=")))
        if action in roots and not in_ad_quiz:
            saved=draft(action)
            if saved and saved.get("pilot_mode")==get(c,"mode") and opts:
                opts.insert(0,("↩️ Продолжить с прошлого шага","resume"))
        trail=s.get("trail",[])
        ad_result = s.get("ad_entry") and s.get("flow")=="salary" and action.startswith("exp=")
        if menu and not (in_ad_quiz or ad_result) and len(trail)>1 and not action.startswith("view="):
            opts.append(("⬅️ Назад","back"))
        if menu and not in_ad_quiz:
            opts.append(HOME)
        c.commit()
        buttons=[(label,a if a.startswith("https://") or a=="home" else nonce+":"+a) for label,a in opts]
        ref=menu_screen(c,u,title,buttons,lower=lower)
        if live and not replay and not s.get("gate") and s.get("flow")=="salary":
            if action=="salary":
                metrics.step(c,u,1)
            elif action.startswith("prof="):
                metrics.step(c,u,2)
            elif action.startswith("reg="):
                metrics.step(c,u,3)
            elif action.startswith("exp="):
                metrics.step(c,u,4)
                event("Расчёт")
        if ref:
            c.execute("DELETE FROM mx_cards WHERE mid=?",(ref[0],))
            if profiles:
                track_cards(c,u,ref[0],ref[1],profiles,buttons)
        if not s.get("gate") and len(trail)>1 and trail[-1] not in ("remove","delete","publish","subscribed","off","input:name","input:phone") and not trail[-1].startswith("view="):
            # Persist choices, never contact details or executable confirmations.
            keep=("experience","budget","flow","trail","ad_entry","prof","place","reg","exp","schedule","salary","consent","unit","hours","rate","shifts")
            data={k:s[k] for k in keep if k in s}
            data["pilot_mode"]=get(c,"mode")
            c.execute("INSERT OR REPLACE INTO mx_draft VALUES(?,?,?,?)",(u,s["flow"],ts,json.dumps(data)))
        s.update(step=step, nonce=nonce, allowed=[a for _,a in opts if not a.startswith("https://")])
        c.execute("UPDATE mx_people SET dialog=?, last_seen=? WHERE uid=?", (json.dumps(s),ts,u))
        c.commit()


    def choose(title, field, choices):
        return screen(title, [(label,field+"="+key) for key,label in choices.items()])

    def save_alert(kind, fields, cursor):
        c.execute("INSERT OR REPLACE INTO mx_alerts VALUES(?,?,?,?)",
                  (u,kind,json.dumps({k:s[k] for k in fields}),cursor))
        c.commit()
        s.setdefault("trail",[]).append("subscribed")
        return screen("🔔 Уведомления включены. Настроить их можно в разделе «Уведомления».")

    if re.fullmatch(r"candidate:[0-9]{1,15}",action or ""):
        aid=action.split(":")[1]
        if not c.execute("SELECT 1 FROM mx_cards m, json_each(m.ids) x WHERE m.uid=? AND x.value=? "
                         "AND m.created>? LIMIT 1",(u,int(aid),ts-7*86400)).fetchone():
            return send(u,"Подборка устарела. Откройте свежие анкеты из меню.",[HOME])
        s={"flow":"employer","trail":["employer"]}
        action="ecard="+aid
    elif action and action not in ("home","salary","form","jobs","employer","alerts"):
        nonce,_,key = action.partition(":")
        if nonce!=s.get("nonce") or key not in s.get("allowed",[]):
            return
        action = key
    if text=="/menu" or (text=="/start" and not action):
        action="home"
    pending=s.get("gate")
    if automatic and (not pending or action!="retry" or get(c,"mode")!="live"):
        return
    if pending and text!="/stop" and (action=="retry" or not action):
        action=pending["action"]
        text=""
    elif pending and action=="result":
        s.pop("gate")
        s["trail"]=s["trail"][:4]
        s["flow"]="salary"
        s["step"]=""
        replay=True
    if pending and not automatic:
        with c:
            c.execute("DELETE FROM mx_wait WHERE uid=?",(u,))
    if action=="resume":
        saved=draft(s.get("flow"))
        if saved and saved.get("pilot_mode")==get(c,"mode"):
            s=saved
            replay=True
            action=s["trail"][-1]
        else:
            action="home"
    feature=locked_feature(action,s) if text!="/stop" and action!="result" else None
    if feature and get(c,"mode")=="live":
        status=initial if fresh and live else membership(u)
        if not fresh:
            metrics.observe(c,u,status,ts)
        if status is not True:
            if automatic:
                return
            url=channel_link(c)
            if action=="jobs":
                s.clear()
            s["gate"]=dict(action=action,replay=replay)
            if status is None:
                title="Не удалось проверить подписку в MAX. Попробуй ещё раз через минуту."
            else:
                title=f"🔒 <b>{feature} для подписчиков</b>\n\nПодпишись на «Делай Дело JOB» в MAX. В канале каждый день выходят вакансии Москвы и Подмосковья."
            if not url:
                title+="\n\nСсылка временно недоступна. Найди канал «Делай Дело JOB» через поиск MAX."
            title+="\n\nПосле подписки раздел откроется автоматически. Проверяю в течение 30 минут."
            opts=[("📢 Открыть канал",url)] if url else []
            opts.append(("🔓 Проверить подписку","retry"))
            trail=s.get("trail",[])
            if len(trail)>=4 and trail[0]=="salary" and trail[3].startswith("exp="):
                opts.append(("⬅️ К расчёту зарплаты","result"))
            opts.append(HOME)
            screen(title,opts,menu=False)
            with c:
                c.execute("INSERT OR REPLACE INTO mx_wait VALUES(?,?,?,?)",(u,s["nonce"],ts+6,ts+1800))
            return
        if pending:
            with c:
                c.execute("DELETE FROM mx_wait WHERE uid=?",(u,))
            if pending["action"]==action:
                replay=pending["replay"]
                if not action and s.get("trail"):
                    replay=True
    s.pop("gate",None)
    if action=="back":
        if len(s.get("trail",[]))>1:
            s["trail"].pop()
            replay=True
        else:
            action="home"
    if replay:
        action=s["trail"][-1]
        s["step"]=""
        if action.startswith("input:"):
            field=action[6:]
            s["step"]=field
            text=str(s[field])
        if (action.startswith("exp=") or action=="input:shifts") and s["trail"][0]=="salary":
            s["flow"]="salary"
        if action=="consent":
            action="professions"
    elif action in ("home","alerts") or text=="/stop":
        s.clear()
    elif action.startswith("off="):
        s["trail"]=["alerts","off"]
    elif action.startswith("schedule=") and (s.get("trail") or [""])[-1].startswith("view="):
        s["trail"].pop()
        replay=True
    elif action and action not in roots and action not in ("zero","subjobs","subemp","weekly"):
        s.setdefault("trail",[]).append(action)
    if text=="/stop":
        c.execute("DELETE FROM mx_alerts WHERE uid=?",(u,))
        s.clear()
        return screen("Все уведомления отключены.")
    profs = {k:v["emoji"]+" "+v["name"] for k,v in b.T.PROFESSIONS.items()}
    def professions():
        if s["flow"]=="salary" and s.get("ad_entry"):
            return choose("💰 <b>Узнай, сколько ты можешь зарабатывать</b>\n\n"
                          "Сравни свою ставку с предложениями в вакансиях Москвы и Подмосковья.\n\n"
                          "Выбери свою профессию 👇","prof",profs)
        return choose("Кем хочешь работать?" if s["flow"]!="employer" else "Кого ищете?","prof",profs)

    if action=="home" or (not action and not s.get("step")):
        s.clear()
        opts = [("💰 Рассчитать зарплату","salary"),("🔎 Подобрать вакансии","jobs")]
        if b.AN.MODE=="on" or get(c,"mode")=="pilot":
            active=c.execute("SELECT 1 FROM anketa WHERE user_id=? AND active=1 LIMIT 1",(-u,)).fetchone()
            opts.append(("📝 Управлять анкетой" if active else "📝 Создать анкету","form"))
        if b.AN.EMP_MODE=="on" or get(c,"mode")=="pilot":
            opts.append(("💼 Я работодатель","employer"))
        opts.append(("🔔 Уведомления","alerts"))
        return screen('👋 <b>Делай Дело JOB</b>\nРабота в общепите Москвы и области.\n\n'
                      f'С чего начнём?\n\n🔒 <a href="{b.T.PRIVACY_URL}">Какие данные мы собираем и зачем</a>',opts,menu=False)
    if action=="alerts":
        labels = {"jobs":"Вакансии","weekly":"Обзор недели","employer":"Новые анкеты"}
        opts = [("🔔 Подписки на анкеты","esubs") if k=="employer" else ("Отключить · "+labels[k],"off="+k)
                for k, in c.execute("SELECT kind FROM mx_alerts WHERE uid=?",(u,))]
        if any(a=="esubs" for _,a in opts):
            opts.append(("Отключить все уведомления об анкетах","off=employer"))
        return screen("Активные подписки" if opts else "Подписок нет. Их можно включить после подбора или расчёта.",opts)
    if action.startswith("off="):
        c.execute("DELETE FROM mx_alerts WHERE uid=? AND kind=?",(u,action[4:]))
        return screen("Уведомления отключены.")
    if action in roots:
        ad_entry = s.get("ad_entry",False) if replay else (
            source.startswith("salary_") and source not in ("salary_pin","salary_site"))
        s.clear()
        s.update(flow=action,trail=[action])
        if action=="salary" and ad_entry:
            s["ad_entry"]=True
        if action=="form":
            if b.AN.MODE!="on" and get(c,"mode")!="pilot":
                return screen("Анкеты пока недоступны.")
            row=c.execute("SELECT data FROM anketa WHERE user_id=? AND active=1",(-u,)).fetchone()
            intro=b.AN.public_text(json.loads(row[0]))+"\n\n" if row else ""
            opts=[("Согласен, заполнить","consent")]
            if row:
                opts.append(("Удалить анкету","remove"))
            if get(c,"mode")=="pilot":
                return screen("Закрытый тест. Используй вымышленные данные. Администраторы увидят только обезличенное превью. В чате ничего не появится.",[("Тестовая анкета","consent")])
            return screen(intro+f'Анкета появится в Telegram @delaijobchat. Имя и телефон получат только работодатели, запросившие контакт через бота. Удалить анкету можно здесь.\n<a href="{b.AN.CONSENT_URL}">Согласие на обработку данных</a>',opts)
        if action=="employer":
            if b.AN.EMP_MODE!="on" and get(c,"mode")!="pilot":
                return screen("Поиск пока недоступен.")
            return screen(b.T.EMPLOYER,[("📢 Разместить вакансию",api.PLACEMENT_URL),
                                        ("🔎 Найти сотрудника","find"),("🔔 Мои подписки","esubs"),
                                        ("📋 Все анкеты","eall")])
        return professions()
    if action=="esubs":
        s["flow"]="employer"
    if s.get("flow")=="employer":
        import employer_max
        return employer_max.handle(b,c,u,s,action,text,ts,screen,candidates,event,live,replay)
    if action=="remove":
        return screen("Снять анкету и удалить данные анкеты?",[("Да, удалить","delete")])
    if action=="delete":
        if get(c,"mode")!="live":
            return screen("Снятие недоступно в тесте.")
        c.execute("DELETE FROM mx_draft WHERE uid=? AND flow='form'",(u,))
        ok=b.AN.delete_all(c,-u)
        s.clear()
        return screen("Анкета снята." if ok else "Данные удалены. Снятие публикации ещё проверяется.")
    if action=="professions":
        return professions()
    if action=="consent":
        s["consent"]=ts
        return professions()
    if action=="find":
        return professions()
    flow=s["flow"]
    if action.startswith("prof="):
        s["prof"]=action[5:]
        if flow=="salary":
            title="📍 <b>Где ты работаешь или планируешь работать?</b>" if s.get("ad_entry") else "Где работаешь?"
            return choose(title,"reg",b.T.REGIONS)
        places={"msk":"Москва","any":"Москва и область"}
        if flow=="jobs":
            places["mo"]="Только область"
        return choose("Где ищем?","place",places)
    if action.startswith(("reg=","place=")):
        k,v=action.split("=")
        s[k]=v
        return choose("Сколько у тебя опыта?","exp",b.T.EXPERIENCE)
    if action.startswith("exp="):
        s["exp"]=action[4:]
        if flow=="salary":
            p=b.T.PROFESSIONS[s["prof"]]
            estimate=b.ZP.pick(c,s["prof"],s["reg"],s["exp"]) if b.ZP.MODE!="off" else None
            value,src=estimate or (p.get("range_by_exp",{}).get(s["exp"]) or p["range"],p["source"])
            title=f'<b>{profs[s["prof"]]} · {b.T.REGIONS[s["reg"]]}</b>\n{b.T.EXPERIENCE[s["exp"]]}\n\n💰 <b>{html.escape(value)}</b>\n{html.escape(src)}'
            if s.get("ad_entry"):
                title=(f'💰 <b>{html.escape(value)}</b>\n{html.escape(src)}\n\n'
                       f'{profs[s["prof"]]} · {b.T.REGIONS[s["reg"]]}\nОпыт работы · {b.T.EXPERIENCE[s["exp"]]}\n\n'
                       '<b>Тебе платят выше или ниже рынка?</b>\n'
                       'Укажи ставку и график, чтобы сравнить оплату с вакансиями. '
                       'Или подбери вакансии по своей профессии.')
                return screen(title,[("📊 Сравнить мою ставку","compare"),("🔎 Подобрать вакансии","same"),("📈 Обзор недели","week")])
            return screen(title,[("📊 Сравнить свою ставку","compare"),("🔎 Вакансии по профессии","same"),("📈 Обзор недели","week")])
        return screen("Минимальная ставка за смену в рублях? Пришли число.",[("Не важно","zero")],"salary")
    if action=="week":
        card=b.WK.card(b,b.WK.snapshot(c,ts),s["prof"],s["reg"])
        return screen(card[0] if card else "За неделю пока мало публикаций для обзора.",[("Получать по понедельникам","weekly")])
    if action=="weekly":
        return save_alert("weekly",["prof","reg"],ts)
    if action=="compare":
        return choose("Как тебе платят?","unit",b.ZP.UNIT_TXT)
    if action.startswith("unit="):
        s["unit"]=action[5:]
        return screen("Введи ставку в рублях без чаевых и процентов.",step="rate")
    if action=="same":
        s.update(flow="jobs",place=s["reg"])
        return screen("Минимальная ставка за смену в рублях? Пришли число.",[("Не важно","zero")],"salary")
    if action=="zero" or s.get("step") in ("salary","hours","rate","shifts"):
        field="salary" if action=="zero" else s["step"]
        lo,hi={"salary":(0,100000),"hours":(1,24),"rate":(1,5000000),"shifts":(1,31)}[field]
        n="0" if action=="zero" else text.replace(" ","")
        if not re.fullmatch(r"[0-9]{1,7}",n) or not lo<=int(n)<=hi:
            return screen(f"Введи целое число от {lo} до {hi}.",step=field)
        if not replay:
            s.setdefault("trail",[]).append("input:"+field)
        s[field]=int(n)
        if field=="rate":
            return screen("Сколько часов в смене?",step="hours")
        if field=="hours":
            return screen("Сколько смен в месяц?",step="shifts")
        if field=="shifts":
            event("Сравнение")
            snap=b.RC.current(c)
            result=b.RC.report(s,snap)[0].split("\nСумму твоей ставки")[0].rstrip() if snap else "Индекс ставок ещё не подготовлен."
            if s.get("ad_entry"):
                return screen(result+"\n\n🔎 <b>Посмотреть вакансии?</b>\nПрофессию, регион и опыт я уже учёл. Осталось выбрать ставку и график.",
                              [("🔎 Подобрать вакансии","same")])
            return screen(result)
        return choose("Какой график подходит?","schedule",b.PB_SCHED_NAMES)
    if action.startswith("schedule="):
        s["schedule"]=action[9:]
        if flow=="jobs":
            event("Подбор")
            buttons=[]
            result=jobs(b,c,s,buttons=buttons)
            return screen(result,buttons+[("🔔 Новые вакансии","subjobs"),("Изменить параметры","jobs")])
        return screen("Как тебя зовут? Напиши только имя.",step="name")
    if action.startswith("view="):
        mid=int(action[5:])
        row=c.execute("SELECT text FROM posts WHERE message_id=? AND closed=0",(mid,)).fetchone()
        opts=[("Вернуться к подборке","schedule="+s["schedule"])]
        if not row:
            return screen("Вакансия уже закрыта.",opts)
        raw=row[0]
        url=post_url(c,mid)
        if url:
            opts.append(("Открыть пост в MAX",url))
        elif len(raw)>3400:
            opts.append(("Оригинал в Telegram",b.post_link(mid)))
        if len(raw)>3400:
            raw=raw[:3400]+"…"
        return screen(html.escape(raw),opts)
    if action=="subjobs":
        return save_alert("jobs",["prof","place","exp","salary","schedule"],ts)
    if s.get("step")=="name":
        if not b.AN.NAME_RE.fullmatch(text):
            return screen("Напиши имя без цифр и ссылок.",step="name")
        if not replay:
            s.setdefault("trail",[]).append("input:name")
        s["name"]=text.title()
        return screen("Введи свой номер телефона с +7. В публикации его не будет.",step="phone")
    if s.get("step")=="phone":
        phone=re.sub(r"[\s()-]","",text)
        if not re.fullmatch(r"(?:\+7|8)\d{10}",phone):
            return screen("Проверь номер. Нужен формат +7 и ещё 10 цифр.",step="phone")
        s.setdefault("trail",[]).append("input:phone")
        s["phone"]="+7"+phone[-10:]
        s["sched"]=s["schedule"]
        pilot=get(c,"mode")=="pilot"
        s["pilot"]=pilot
        label="Тест · только администраторы" if pilot else "Опубликовать в Telegram"
        return screen(b.AN.public_text(s)+f'\n\n🔒 {s["name"]} · {s["phone"]}\nПодтверждаю, что номер мой.',[(label,"publish"),("Заполнить заново","form")])
    if action=="publish":
        pilot=get(c,"mode")=="pilot"
        if get(c,"mode") not in ("pilot","live") or pilot!=s["pilot"] or not (pilot or b.AN.MODE=="on"):
            return screen("Режим изменился. Открой анкету заново.")
        d={k:s[k] for k in ("prof","exp","place","salary","sched","name","phone","consent")}
        c.execute("DELETE FROM mx_draft WHERE uid=? AND flow='form'",(u,))
        d.update(uid=-u,platform="max",consent_v=b.AN.CONSENT_VERSION)
        s.clear()
        c.execute("UPDATE mx_people SET dialog='{}' WHERE uid=?",(u,))
        c.commit()
        if pilot:
            for aid in b.ADMIN_IDS:
                b.send(aid,b.AN.public_text(d,test=True))
            return screen("Тестовая анкета отправлена администраторам. В чате её нет.")
        if b.AN.publish(c,-u,None,d,max_user=True):
            event("Анкета")
            return screen("Анкета опубликована в @delaijobchat. О запросах контакта сообщу здесь.")
        return screen("Не удалось подтвердить публикацию. Проверь статус анкеты или обратись к администратору.",[("📝 Проверить анкету","form")])
    return screen("Начни заново.")


def post_url(c,mid,*,deferred=None):
    """Match by publication ID only. Titles and dates are not unique."""
    key=get(c,"post:"+str(mid))
    if not key:
        row=c.execute("SELECT id FROM post_queue WHERE message_id=? AND status='done'",(mid,)).fetchone()
        if not row:
            return None
        key="queue-"+str(row[0])
    url=get(c,"url:"+key)
    if api.valid_url(url):
        return url
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='max_delivery'").fetchone():
        return None
    row=c.execute("SELECT result FROM max_delivery WHERE id=? AND status='done'",(key,)).fetchone()
    if not row or not row[0] or int(get(c,"retry_url:"+key,"0"))>now():
        return None
    if deferred is not None:
        deferred[mid]=row[0]
        return None
    try:
        msg=call("/messages/"+quote(row[0],safe=""))
        url=msg.get("url")
        if msg.get("body",{}).get("mid")==row[0] and api.valid_url(url):
            put(c,"url:"+key,url)
            return url
    except Exception as exc:
        log.warning("MAX post URL lookup: %s",type(exc).__name__)
    put(c,"retry_url:"+key,now()+600)
    return None


def card_place(title,place):
    """Drop a repeated venue, never a partial match or a branch address."""
    def words(value):
        return re.findall(r"\w+",value.casefold().replace("ё","е"))
    heading=words(title)
    if not heading:
        return place
    parts=place.split(" · ")
    if len(parts)>1 and words(parts[0])==heading:
        return " · ".join(parts[1:])
    return place


def jobs(b,c,s,after=0,buttons=None):
    exact,near=b.PB.match(c,s)
    rows=[(r,d) for r,d in exact if r["date"]>after]
    if after and not rows:
        return ""
    if not rows:
        rows=near
    lines=["🔎 Подходящие вакансии" if exact else "Точных совпадений нет. Похожие вакансии:" if rows else "За 7 дней совпадений нет."]
    for r,diff in rows[:4]:
        if buttons is not None:
            buttons.append((f"Вакансия {len(buttons)+1} · подробнее","view="+str(r["message_id"])))
        title=b.vac_title(r["text"],title=r["title"])
        url=post_url(c,r["message_id"])
        href=html.escape(url or b.post_link(r["message_id"]),quote=True)
        suffix="" if url else " · Telegram"
        place=card_place(title,b.PB.place_str(r))
        details=" · ".join(filter(None,[place[:140],b.PB.salary_str(r)[:100]]))
        lines.append(f'<a href="{href}">{html.escape(title[:120])}{suffix}</a>\n'
                     +html.escape(details))
        if diff:
            lines[-1]+="\n<i>"+html.escape("; ".join(diff)[:140])+"</i>"
    return "\n\n".join(lines)


def candidates(b,rows):
    lines=["Анкеты · ссылки для связи через Telegram" if rows else "Подходящих анкет пока нет."]
    for r,d in rows[:4]:
        lines.append(b.AN.emp_line(r,d)+f'\n<a href="https://t.me/{b.BOT_USERNAME}?start=c_{r["id"]}">Связаться</a>')
    return "\n\n".join(lines)


def track_cards(c,uid,mid,created,rows,buttons):
    ids=[r["id"] for r,_ in rows[:4]]
    c.execute("INSERT OR REPLACE INTO mx_cards VALUES(?,?,?,?,?,?)",
              (mid,uid,json.dumps(ids),json.dumps(buttons),created,(now()+10800)//86400))


def refresh_cards(b,c):
    ts=now()
    day=(ts+10800)//86400
    cutoff=ts-b.AN.EMP_DAYS*86400
    with c:
        c.execute("DELETE FROM mx_cards WHERE created<=?",(ts-7*86400+60,))
    # Work in small batches. Keep only the IDs, never a copy of the applicant's data.
    changed=c.execute("""SELECT mid,uid,ids,buttons FROM mx_cards AS m
        WHERE day<>? OR EXISTS(SELECT 1 FROM json_each(m.ids) AS j
          LEFT JOIN anketa AS a ON a.id=j.value
          WHERE a.id IS NULL OR a.active<>1 OR a.created<?)
        ORDER BY (day=?) DESC,created LIMIT 8""",(day,cutoff,day)).fetchall()
    for mid,uid,ids,buttons in changed:
        rows=[]
        for aid in json.loads(ids):
            r=c.execute("SELECT id,data,created FROM anketa WHERE id=? AND active=1 AND created>=?",(aid,cutoff)).fetchone()
            if r:
                rows.append((r,json.loads(r["data"])))
        opts=json.loads(buttons)
        valid={str(r["id"]) for r,_ in rows}
        detail=any(":econtact=" in a for _,a in opts)
        opts=[(label,a) for label,a in opts if not (":econtact=" in a or ":ecard=" in a)
              or a.split("=")[-1] in valid]
        opts=[(label,a) for label,a in opts if not a.startswith("candidate:") or a[10:] in valid]
        if detail and not rows:
            opts=[(label,a) for label,a in opts if not a.startswith("https://t.me/")]
        text=(b.AN.emp_full(rows[0][0]) if detail else candidates(b,rows)) if rows else "В этой подборке больше нет активных анкет."
        payload=message_body(text,opts)
        payload["notify"]=False
        try:
            result=api.request(api.API+"/messages?message_id="+quote(mid,safe=""),
                               json.dumps(payload).encode(),method="PUT")
            if result.get("success") is False:
                continue
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in (404,410):
                log.warning("MAX card refresh: HTTP %s",error.code)
                continue
            rows=[]
        except Exception as error:
            log.warning("MAX card refresh: %s",type(error).__name__)
            continue
        with c:
            if rows:
                c.execute("UPDATE mx_cards SET ids=?,day=? WHERE mid=?",
                          (json.dumps([r["id"] for r,_ in rows]),day,mid))
            else:
                c.execute("DELETE FROM mx_cards WHERE mid=?",(mid,))


def alerts(b,c,*,probe=None):
    sent=set()
    if probe and c.execute("PRAGMA database_list").fetchone()[2]:
        raise ValueError("Probe requires memory database")
    ts=now()
    local=time.gmtime(ts+10800)
    if not probe and not 10<=local.tm_hour<22:
        return
    snap=None
    for uid,kind,raw,cursor in c.execute("SELECT * FROM mx_alerts WHERE cursor<=? ORDER BY cursor LIMIT 20",(ts-900,)).fetchall():
        if probe and uid!=probe["uid"]:
            continue
        if get(c,"mode")!="live" and str(uid)!=get(c,"pilot"):
            continue
        q=json.loads(raw)
        text=""
        if kind=="weekly":
            if local.tm_wday==0 and cursor<ts-(ts+10800)%86400:
                snap=snap or b.WK.snapshot(c,ts)
                card=b.WK.card(b,snap,q["prof"],q["reg"])
                text=card[0] if card else ""
        elif kind=="jobs":
            text=jobs(b,c,q,cursor)
        else:
            # Keep unshown IDs across ticks, rechecking active status and filters.
            pending=set(q.get("pending",[]))
            last=q.get("last_id")
            high=c.execute("SELECT COALESCE(MAX(id),0) FROM anketa WHERE active=1").fetchone()[0]
            eligible=[]
            for row,d in reversed(b.AN.emp_find(c,q)):
                if row["user_id"]==-uid:
                    continue
                fresh=row["id"]>last if last is not None else row["created"]>cursor
                if fresh and q.get("starts"):
                    fresh=any(row["id"]>q["starts"].get(b.AN.emp_key(x),0) and b.AN.emp_matches(d,x)
                              for x in b.AN.emp_queries(q))
                if row["id"] in pending or fresh:
                    eligible.append((row,d))
            eligible.sort(key=lambda pair:pair[0]["id"])
            rows=eligible[:4]
            q["pending"]=[row["id"] for row,_ in eligible[4:]]
            q["last_id"]=max(last or 0,high)
            if rows:
                text=candidates(b,rows)
        if text and not probe and get(c,"mode")=="live":
            status=membership(uid)
            metrics.observe(c,uid,status,now())
            if status is None:
                continue
            if not status:
                text=""
        # Claim before network I/O; never blindly repeat a notification on timeout.
        if kind=="employer":
            updated=json.dumps(q)
            claim=c.execute("UPDATE mx_alerts SET query=?,cursor=? WHERE uid=? AND kind=? AND cursor=? AND query=?",
                            (updated,ts,uid,kind,cursor,raw))
        else:
            claim=c.execute("UPDATE mx_alerts SET cursor=? WHERE uid=? AND kind=? AND cursor=?",(ts,uid,kind,cursor))
        c.commit()
        if not claim.rowcount:
            continue
        if text:
            if probe:
                # The isolated database has no real channel or applicant IDs.
                text=re.sub(r"<a [^>]+>Связаться</a>", "", text)
                text=re.sub(r"<a [^>]+>(.*?) · Telegram</a>", r"\1", text)
                text=text.replace("Анкеты · ссылки для связи через Telegram","Новая анкета")
                buttons=[("Отправить тестовую анкету в Telegram","check:"+probe["token"])] if kind=="employer" else []
                response=send(uid,"🧪 Тест · "+text.strip(),buttons)
                if "cleanup" in probe:
                    probe["cleanup"](response)
                sent.add(kind)
                continue
            try:
                buttons=([(f"Анкета №{r['id']} в MAX",f"candidate:{r['id']}") for r,_ in rows]
                         if kind=="employer" else [])+[HOME]
                response=send(uid,text,buttons)
                if kind=="employer":
                    mid=response.get("message",{}).get("body",{}).get("mid")
                    if isinstance(mid,str) and mid:
                        track_cards(c,uid,mid,ts,rows,buttons)
                        c.commit()
            except urllib.error.HTTPError as error:
                if kind=="employer" and error.code==429:
                    q["pending"]=[row["id"] for row,_ in rows]+q["pending"]
                    with c:
                        c.execute("UPDATE mx_alerts SET query=? WHERE uid=? AND kind=? AND query=? AND cursor=?",
                                  (json.dumps(q),uid,kind,updated,ts))
                log.warning("MAX alert failed: %s HTTP %s",kind,error.code)
            except Exception:
                log.warning("MAX alert failed: %s",kind)
    return sent


def unpack(update):
    kind=update.get("update_type")
    msg=update.get("message") or {}
    cb=update.get("callback") or {}
    if kind=="bot_started":
        user=update.get("user") or {}
    elif kind in ("message_created","message_callback"):
        if (msg.get("recipient") or {}).get("chat_type")!="dialog":
            return
        user=(cb.get("user") if kind=="message_callback" else msg.get("sender")) or {}
    else:
        return
    uid=user.get("user_id")
    if user.get("is_bot") or not isinstance(uid,int) or uid<=0:
        return
    body=msg.get("body") or {}
    text=(body.get("text") or "").strip()[:200] if kind=="message_created" else ""
    payload=update.get("payload") or ""
    if text.startswith("/start "):
        payload=text[7:].strip()
        text="/start"
    identity=cb.get("callback_id") or body.get("mid") or update.get("timestamp")
    key=hashlib.sha256(f"{uid}:{kind}:{identity}".encode()).hexdigest()
    return key,[uid,kind,payload,text,cb.get("callback_id"),cb.get("payload") or ""]


def ingest(c,updates):
    with c:
        for upd in updates:
            row=unpack(upd)
            if row and get(c,"mode")=="pilot" and str(row[1][0])!=get(c,"pilot") and not (row[1][2] and row[1][2]==get(c,"invite")):
                continue
            if row and not c.execute("SELECT 1 FROM mx_seen WHERE id=?",(row[0],)).fetchone():
                c.execute("INSERT OR IGNORE INTO mx_inbox VALUES(?,?,?)",(row[0],json.dumps(row[1]),now()))


def process(b,c,args):
    uid,kind,payload,text,cid,action=args
    mode=get(c,"mode")
    if mode not in ("pilot","live"):
        return
    if mode=="pilot":
        if payload and payload==get(c,"invite") and now()<int(get(c,"expires","0")):
            put(c,"pilot",uid)
            put(c,"invite","")
            if hook_ready.is_set():
                put(c,"verified",hook_id())
        if get(c,"pilot")!=str(uid):
            return
        payload="pilot"
    if kind=="message_callback" and not cid:
        return
    if cid and mode=="pilot" and action.startswith("check:"):
        import max_check
        return max_check.preview(b,c,uid,action[6:],cid)
    if cid:
        row=c.execute("SELECT dialog FROM mx_people WHERE uid=?",(uid,)).fetchone()
        current=json.loads(row[0]) if row else {}
        nonce,_,key=action.partition(":")
        stale=action!="home" and not re.fullmatch(r"candidate:[0-9]{1,15}",action) and (nonce!=current.get("nonce") or key not in current.get("allowed",[]))
        try:
            answer={"notification":"Кнопка устарела. Открой /menu."} if stale else {}
            call("/answers?callback_id="+quote(cid,safe=""),answer)
        except Exception:
            log.warning("MAX callback expired")
        if stale:
            return
    elif kind=="bot_started" or text=="/start":
        action={"anketa":"form","kandidaty":"employer","jobs":"jobs"}.get(payload.partition("_")[0],"salary" if payload.startswith("salary") else "home")
    source=payload if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",payload) else "direct"
    if (kind=="bot_started" or (cid and action=="home")) and get(c,"menu:"+str(uid)):
        return dialog(b,c,uid,action,text,source,lower=True)
    dialog(b,c,uid,action,text,source)


def connect(b):
    c=sqlite3.connect(b.DB_PATH,timeout=10)
    c.row_factory=sqlite3.Row
    return c


hook_ready=threading.Event()


def hook_id():
    return hashlib.sha256(os.environ["MAX_WEBHOOK_SECRET"].encode()).hexdigest()


HOOK_TYPES = ("bot_started", "message_created", "message_callback")
hook_lock = threading.Lock()


def subscriptions():
    data = call("/subscriptions")
    rows = data.get("subscriptions") if isinstance(data, dict) else None
    if (not isinstance(rows, list) or data.get("success") is False or data.get("error")
            or any(not isinstance(row, dict) or not row.get("url") for row in rows)):
        raise ValueError("Invalid MAX subscriptions response")
    return rows


def register_hook(url):
    return call("/subscriptions", {"url": url, "secret": os.environ["MAX_WEBHOOK_SECRET"],
                                   "update_types": list(HOOK_TYPES)})


def hook_problem(rows, url):
    if not rows:
        return "Подписка на события отсутствует."
    if len(rows) != 1 or rows[0]["url"] != url:
        return "В MAX другой адрес или несколько подписок. Проверь настройки вручную."
    kinds = rows[0].get("update_types")
    if kinds is not None and (not isinstance(kinds, list) or not set(HOOK_TYPES).issubset(kinds)):
        return "Для диалогов подключены не все события. Проверь /maxhook."
    return ""


def check_hook(c):
    """Only restore a missing registration for an already verified live bot."""
    url = os.getenv("MAX_WEBHOOK_URL", "")
    if not hook_ready.is_set():
        return "Локальный обработчик событий не запущен."
    if not os.getenv("MAX_WEBHOOK_SECRET") or get(c, "verified") != hook_id():
        return "Настройки приёма событий не подтверждены. Проверь /maxpilot."
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/maxhook", url):
        return "Проверь адрес MAX_WEBHOOK_URL."
    with hook_lock:
        rows = subscriptions()
        if rows or get(c, "mode") != "live" or get(c, "verified") != hook_id():
            return hook_problem(rows, url)
        # Record the incident before POST. A timeout can mean MAX accepted it.
        put(c, "hook_missing", "1")
        register_hook(url)
        return hook_problem(subscriptions(), url)


def hook_tick(b, c):
    if get(c, "mode") != "live":
        return
    try:
        problem = check_hook(c)
    except Exception as exc:
        log.warning("MAX subscription check: %s", type(exc).__name__)
        problem = "Не удалось проверить подписку через API. Повторю через 5 минут."
    if get(c, "mode") != "live":
        return
    missing = get(c, "hook_missing") == "1"
    log.info("MAX webhook subscription: %s", "attention" if problem else "restored" if missing else "ok")
    if missing and problem:
        problem = "Подписка была потеряна. " + problem
    # Per-admin state survives restarts. One notice for an immediate repair.
    retry = False
    for aid in b.ADMIN_IDS:
        key = "hook_notice:" + str(aid)
        previous = get(c, key)
        if problem:
            if previous == "alert":
                continue
            text = "⚠️ MAX · " + problem
            state = "alert"
        elif missing and previous != "restored":
            text = "✅ MAX · Подписка на события пропала и теперь восстановлена. MAX подтвердил регистрацию."
            state = "restored"
        elif previous == "alert":
            text = "✅ MAX · Проверка снова проходит. Подписка на события зарегистрирована."
            state = ""
        else:
            continue
        try:
            b.send(aid, text)
        except Exception as exc:
            log.warning("MAX subscription notice: %s", type(exc).__name__)
            if not isinstance(exc, getattr(b, "TgUncertain", ())):
                retry = True
                continue
        put(c, key, state)
    if missing and not problem and not retry:
        with c:
            c.execute("DELETE FROM state WHERE key='mx:hook_missing' OR key GLOB 'mx:hook_notice:*' AND value='restored'")
    return 300 if problem or retry else 1800


def monitor_hook(b):
    c = connect(b)
    hook_ready.wait(10)
    due = 0
    while True:
        try:
            if get(c, "mode") != "live":
                due = 0
            elif time.monotonic() >= due:
                interval = hook_tick(b, c) or 10
                due = time.monotonic() + interval
        except Exception as exc:
            c.rollback()
            log.warning("MAX subscription monitor: %s", type(exc).__name__)
            due = time.monotonic() + 300
        time.sleep(10)


def webhook(b):
    secret=os.environ["MAX_WEBHOOK_SECRET"]
    if not re.fullmatch(r"[A-Za-z0-9-]{32,128}",secret):
        log.error("Invalid MAX webhook secret length or alphabet")
        return
    c=connect(b)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            if self.path!="/maxhook" or not secrets.compare_digest(self.headers.get("X-Max-Bot-Api-Secret",""),secret):
                return self.send_error(403)
            try:
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=524288:
                    return self.send_error(413)
                update=json.loads(self.rfile.read(size))
                if get(c,"mode") in ("pilot","live"):
                    ingest(c,[update])
            except Exception:
                return self.send_error(503)
            self.send_response(200)
            self.end_headers()
    server=HTTPServer(("127.0.0.1",int(os.getenv("MAX_WEBHOOK_PORT","8793"))),Handler)
    hook_ready.set()
    try:
        server.serve_forever()
    finally:
        hook_ready.clear()
        server.server_close()


def track_membership(b):
    # Background checks use a separate SQLite connection and never block the inbox.
    c=connect(b)
    seeded=False
    while True:
        try:
            if get(c,"mode")!="live":
                seeded=False
                time.sleep(10)
                continue
            if not seeded:
                metrics.seed_existing(c,now())
                seeded=True
            busy=metrics.poll_one(c,membership,now())
            time.sleep(1 if busy else 10)
        except Exception as exc:
            c.rollback()
            log.warning("MAX analytics: %s",type(exc).__name__)
            time.sleep(30)


def worker(b):
    c=connect(b)
    hook=bool(os.getenv("MAX_WEBHOOK_SECRET"))
    if hook:
        threading.Thread(target=webhook,args=(b,),daemon=True).start()
    if get(c,"mode")=="live":
        try:
            refresh_link(b,c)
        except Exception:
            log.warning("MAX username refresh failed")
    maintenance=warned=next_check=0
    while True:
        try:
            mode=get(c,"mode","off")
            if c.execute("SELECT 1 FROM mx_test_cleanup WHERE due<=? LIMIT 1",(now(),)).fetchone():
                import max_check
                max_check.cleanup(b,c)
            if mode=="off" or (mode=="live" and (not hook or get(c,"verified")!=hook_id())):
                time.sleep(2)
                continue
            if mode=="pilot" and get(c,"check"):
                import max_check
                max_check.run(b,c)
            if not hook:
                marker=get(c,"marker")
                path="/updates?timeout=4&limit=50"+("&marker="+quote(marker,safe="") if marker else "")
                batch=call(path)
                if get(c,"mode")=="pilot":
                    ingest(c,batch["updates"])
                if batch.get("marker") is not None:
                    put(c,"marker",batch["marker"])
            for key,raw in c.execute("SELECT id,body FROM mx_inbox ORDER BY rowid LIMIT 50").fetchall():
                with c:
                    c.execute("DELETE FROM mx_inbox WHERE id=?",(key,))
                    fresh=c.execute("INSERT OR IGNORE INTO mx_seen VALUES(?,?)",(key,now())).rowcount
                if fresh:
                    process(b,c,json.loads(raw))
            if mode=="live" and now()>=next_check:
                next_check=now()+2
                check_waiting(b,c)
            if now()-maintenance>=60:
                maintenance=now()
                with c:
                    c.execute("DELETE FROM mx_draft WHERE saved<=?",(now()-86400,))
                    c.execute("DELETE FROM mx_seen WHERE ts<?",(now()-7*86400,))
                    c.execute("UPDATE mx_people SET dialog='{}' WHERE last_seen<? AND dialog!='{}'",(now()-86400,))
                refresh_cards(b,c)
                alerts(b,c)
            if hook:
                time.sleep(.25)
        except Exception as exc:
            c.rollback()
            log.warning("MAX worker: %s",type(exc).__name__)
            if now()-warned>600:
                warned=now()
                for aid in b.ADMIN_IDS:
                    try:
                        b.send(aid,f"⚠️ MAX · ошибка диалога {type(exc).__name__} · {getattr(exc,'code','')}")
                    except Exception:
                        pass
            time.sleep(3)


def start(b,c):
    if os.getenv("MAX_BOT_TOKEN"):
        c.executescript(SCHEMA)
        threading.Thread(target=worker,args=(b,),daemon=True,name="max-dialogs").start()
        threading.Thread(target=monitor_hook,args=(b,),daemon=True,name="max-hook-monitor").start()
        threading.Thread(target=track_membership,args=(b,),daemon=True,name="max-membership").start()
