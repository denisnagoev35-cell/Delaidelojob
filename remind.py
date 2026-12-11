"""Одно персональное напоминание тем, кто ушёл из бота, не вступив в канал.

Один раз на человека, через сутки после последнего действия, только 12:00–20:00 МСК.
Перед отправкой — живая проверка подписки через Telegram: кто уже в канале, тому не пишем,
а молча пропускаем. Выключить: REMIND_MODE=off в /etc/ddbot.env
(test — напоминания уходят только админам, для проверки текста).
"""
import os, time, html, logging, json

log = logging.getLogger("remind")
MODE = os.environ.get("REMIND_MODE", "on").strip().lower()
AFTER_SEC = 24 * 3600        # сколько ждать после последнего действия
WINDOW_MSK = (12, 20)        # с 12:00 до 20:00 по Москве
PER_TICK = 10                # не больше стольких за один заход
EVERY_SEC = 600              # как часто проверяем очередь

SCHEMA = """
CREATE TABLE IF NOT EXISTS remind(user_id INTEGER PRIMARY KEY, status TEXT, ts INTEGER);
"""
# status: sent — напомнили; optout — «не напоминать»; subscribed — оказался в канале; blocked — бот заблокирован

WHO = {"kalyan": "кальянщиков", "bar": "барменов", "barista": "бариста", "waiter": "официантов",
       "cook": "поваров", "hostess": "хостес и администраторов", "staff": "хозперсонала"}

B = None
_next = 0


def init(bot_module):
    global B
    B = bot_module


def enabled():
    return MODE in ("on", "test")


def _count_week(con, prof):
    p = B.T.PROFESSIONS[prof]
    return len(B.fresh_vacancies(con, p["tag"], limit=1000, max_age_days=7, alt=B.ALT_TAGS.get(prof, ())))


def record_flow(con, uid, kind, **fields):
    con.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"rm_flow:{uid}", json.dumps({"kind": kind, **fields}, ensure_ascii=False)))
    con.commit()


def record_action(con, uid, data):
    if data in ("restart", "salary:start"):
        record_flow(con, uid, "salary_begin")
    elif data == "home:start":
        record_flow(con, uid, "home")
    elif data.startswith("p:") and data[2:] in WHO:
        record_flow(con, uid, "salary_region", prof=data[2:])
    elif data.startswith("r:"):
        _, p, r = (data.split(":") + ["", "", ""])[:3]
        if p in WHO and r in B.T.REGIONS:
            record_flow(con, uid, "salary_exp", prof=p, region=r)
    elif data.startswith("e:"):
        _, p, r, e = (data.split(":") + ["", "", "", ""])[:4]
        if p in WHO and r in B.T.REGIONS and e in B.T.EXPERIENCE:
            record_flow(con, uid, "salary_result", prof=p, region=r, exp=e)
    elif data.startswith("f:") and data[2:] in WHO:
        record_flow(con, uid, "salary_gate", prof=data[2:])
    elif (data == "pb:start" or data.startswith("pb:")) and B.podbor_allowed(uid):
        record_flow(con, uid, "podbor")
    elif data == "sb:on" and B.podbor_allowed(uid):
        record_flow(con, uid, "mail")
    elif data == "sb:off":
        record_flow(con, uid, "other")
    elif data == "emp" or data.startswith(("an:", "ae:", "iv:", "po:", "p:")):
        record_flow(con, uid, "other")


def flow(con, u):
    r = con.execute("SELECT value FROM state WHERE key=?", (f"rm_flow:{u['id']}",)).fetchone()
    if r:
        try:
            return json.loads(r["value"])
        except ValueError:
            return {"kind": "other"}
    # Existing waiting requests can be recovered from the event history without inventing a step.
    r = con.execute("""SELECT type,data FROM events WHERE user_id=? AND type IN
        ('start','profession','preset','salary_region','salary_experience','result','need_sub','full',
         'pb_start','pb_p','pb_w','pb_e','pb_s','pb_g','podbor','sub_on','sub_off','employer',
         'anketa_publish','anketa_followup') ORDER BY rowid DESC LIMIT 1""", (u["id"],)).fetchone()
    if not r:
        return {"kind": "other"}
    kind, data = r["type"], r["data"] or ""
    if kind in ("result", "need_sub"):
        prof = data.split(":")[0]
        return {"kind": "salary_result" if kind == "result" else "salary_gate", "prof": prof}
    if kind == "profession":
        return {"kind": "salary_region", "prof": data}
    if kind == "preset":
        parts = data.split(":")
        if len(parts) == 2:
            return {"kind": "salary_preset", "prof": parts[0], "exp": parts[1]}
    if kind == "salary_region" and data in B.T.REGIONS:
        return {"kind": "salary_exp", "prof": u["profession"], "region": data}
    if kind.startswith("pb_") or kind == "podbor":
        return {"kind": "podbor"}
    if kind == "sub_on":
        return {"kind": "mail"}
    # We don't retroactively send a generic reminder to historical /start-only users.
    return {"kind": "other"}


def scenario(con, u):
    f = flow(con, u)
    kind = f.get("kind")
    prof = f.get("prof")
    if con.execute("SELECT 1 FROM anketa WHERE user_id=? AND active=1", (u["id"],)).fetchone():
        return None
    active = con.execute("SELECT active, paused_at FROM subs WHERE user_id=?", (u["id"],)).fetchone()
    if active and active["active"]:
        # The mailing was already requested; never offer to enable it again.
        if active["paused_at"] and kind in ("podbor","mail"):
            return "mail_wait"
        return None
    if kind in ("salary_begin", "salary_region", "salary_exp", "salary_preset"):
        return "salary_continue" if not prof or prof in WHO else None
    if kind in ("salary_result", "salary_gate") and prof in WHO:
        return "salary_join"
    if kind in ("podbor","mail") and B.podbor_allowed(u["id"]):
        st = B.pb_get(con, u["id"])
        if st.get("prof") == "courier":
            return None
        if st.get("done") and st.get("prof") in WHO:
            return "mail_offer"
        return "podbor_continue"
    if kind == "home":
        return "home"
    return None


def text(con, u, kind=None):
    kind = kind or scenario(con, u)
    if kind == "salary_continue":
        return "👋 Ты не закончил расчёт зарплаты. Давай узнаем, сколько можешь зарабатывать?"
    if kind == "podbor_continue":
        return "👋 Ты начал искать работу, но не закончил подборку. Давай продолжим?"
    if kind == "mail_offer":
        return "🔔 Хочешь получать новые вакансии под свой запрос? Подключи рассылку — бот будет присылать их автоматически."
    if kind == "mail_wait":
        return "🔔 Твоя рассылка вакансий ждёт тебя. Подпишись на канал — бот включит её автоматически."
    if kind == "home":
        return "👋 Всё ещё ищешь работу в HoReCa? Помогу подобрать вакансии и узнать реальные зарплаты в Москве и МО."
    prof = flow(con, u).get("prof") or u["profession"]
    p = B.T.PROFESSIONS[prof]
    reg = B.T.REGIONS.get(u["region"] or "", "")
    head = f"{p['name']} · {reg}" if reg else p["name"]
    n = _count_week(con, prof)
    if n:
        word = B.plural(n, "вакансия", "вакансии", "вакансий")
        line = f"За неделю в канале вышло <b>{n} {word} для {WHO[prof]}</b> — со ставками и адресами."
    else:
        line = "Новые вакансии выходят в канале каждый день — со ставками и адресами."
    return (f"👋 Привет! Ты смотрел зарплату: <b>{html.escape(head)}</b>.\n\n{line}\n"
            "Полный разбор зарплаты тоже ждёт тебя: подпишись на канал — бот пришлёт его автоматически.")


def markup(prof=None, kind="salary_join"):
    action = {
        "salary_continue": ("💰 Продолжить расчёт", "rm:salary"),
        "podbor_continue": ("🔎 Продолжить подбор", "rm:podbor"),
        "mail_offer": ("🔔 Включить рассылку", "rm:mail"),
        "home": ("🔎 Открыть бот", "home:start"),
        "mail_wait": ("📢 Открыть канал", B.CHANNEL_INVITE),
        "salary_join": ("📢 Открыть канал", B.CHANNEL_INVITE),
    }[kind]
    return B.kb([[action], [("🔕 Не напоминать", "rm:off")]])


def _mark(con, uid, status):
    con.execute("INSERT INTO remind(user_id, status, ts) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET status=excluded.status, ts=excluded.ts",
                (uid, status, int(time.time())))
    con.commit()


def due(con, now=None):
    now = now or int(time.time())
    rows = con.execute(
        """SELECT u.* FROM users u LEFT JOIN remind r ON r.user_id=u.id
        LEFT JOIN membership m ON m.user_id=u.id
        WHERE r.user_id IS NULL AND u.subscribed=0 AND u.last_seen<=?
        AND NOT EXISTS(SELECT 1 FROM membership_events e WHERE e.user_id=u.id AND e.member=1)
        AND COALESCE(m.baseline,0)!=1 AND COALESCE(m.inferred,0)=0
        ORDER BY u.last_seen DESC""", (now - AFTER_SEC,)).fetchall()
    out = []
    for u in rows:
        if MODE == "test" and u["id"] not in B.ADMIN_IDS:
            continue
        if scenario(con, u):
            out.append(u)
            if len(out) >= PER_TICK:
                break
    return out


def recover(con):
    con.execute("UPDATE remind SET status='uncertain' WHERE status='sending'")
    con.commit()


def tick(con):
    global _next
    if not enabled() or time.time() < _next:
        return
    _next = time.time() + EVERY_SEC
    h = B.msk_now().tm_hour
    if not (WINDOW_MSK[0] <= h < WINDOW_MSK[1]):
        return
    for u in due(con):
        uid = u["id"]
        m = B.member(con, uid, 0)
        if m is None:
            continue
        if m:
            _mark(con, uid, "subscribed")
            continue
        kind = scenario(con, u)
        if not kind:
            continue
        body,keyboard=text(con,u,kind),markup(kind=kind)
        _mark(con,uid,"sending")
        try:
            B.send(uid,body,keyboard)
        except B.TgUncertain as e:
            log.warning("reminder confirmation lost for %s: %s",uid,e)
            _mark(con,uid,"uncertain")
            continue
        except B.TgError as e:
            if any(w in str(e) for w in ("blocked","deactivated","chat not found")):
                _mark(con, uid, "blocked")
            else:
                con.execute("DELETE FROM remind WHERE user_id=? AND status='sending'",(uid,))
                con.commit()
                log.warning("remind %s: %s", uid, e)
            continue
        if kind == "salary_join":
            prof = flow(con, u).get("prof")
            inserted = con.execute("INSERT OR IGNORE INTO pending_full VALUES(?,?,?)", (uid, uid, prof)).rowcount
            if inserted:
                con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)", (f"rm_pending:{uid}", prof))
        _mark(con, uid, "sent")
        B.event(con, uid, "remind", "scenario:" + kind)


def callback(con, uid, chat_id, mid, data):
    if data == "rm:off":
        r = con.execute("SELECT value FROM state WHERE key=?", (f"rm_pending:{uid}",)).fetchone()
        if r:
            con.execute("DELETE FROM pending_full WHERE user_id=? AND profession=?", (uid, r["value"]))
            con.execute("DELETE FROM state WHERE key=?", (f"rm_pending:{uid}",))
        _mark(con, uid, "optout")
        B.event(con, uid, "remind_off")
        try:
            B.edit(chat_id, mid, "Хорошо, больше не напоминаю 👌\nКанал с вакансиями всегда тут: @delaidelojob")
        except B.TgError:
            pass
    elif data == "rm:salary":
        f = flow(con, B.get_user(con, uid))
        kind, prof = f.get("kind"), f.get("prof")
        if kind == "salary_exp" and prof in WHO and f.get("region") in B.T.REGIONS:
            reg = f["region"]
            B.edit(chat_id, mid, B.T.ASK_EXP, B.kb([[(name, f"e:{prof}:{reg}:{key}")] for key,name in B.T.EXPERIENCE.items()]))
        elif kind in ("salary_region","salary_preset") and prof in WHO:
            exp = f.get("exp")
            rows = [[(name, f"e:{prof}:{key}:{exp}" if exp in B.T.EXPERIENCE else f"r:{prof}:{key}") for key,name in B.T.REGIONS.items()]]
            B.edit(chat_id, mid, B.T.ASK_REGION, B.kb(rows))
        elif kind in ("salary_result","salary_gate") and prof in WHO:
            B.edit(chat_id, mid, B.T.NEED_SUB, B.kb([[("🔓 Открыть полный разбор", f"f:{prof}")]]))
        else:
            B.edit(chat_id, mid, B.salary_welcome(), B.professions_kb(uid, con, back=True))
        B.event(con, uid, "remind_return", "salary")
    elif data == "rm:podbor" and B.podbor_allowed(uid):
        st = B.pb_get(con, uid)
        if st.get("done") and st.get("prof") in WHO:
            B.pb_show(con, uid, chat_id, mid, st)
        elif st.get("wait") == "city":
            B.edit(chat_id, mid, "🏙 Напиши город, например: <b>Химки</b>")
        elif st.get("prof") not in WHO:
            B.edit(chat_id, mid, "Кем хочешь работать?", B.pb_prof_kb())
        else:
            step = next((step for field,step in (("place","p"),("exp","w"),("salary","e"),("schedule","s")) if field not in st), "s")
            B.PB_NEXT[step](chat_id, mid)
        B.event(con, uid, "remind_return", "podbor")
    elif data == "rm:mail" and B.podbor_allowed(uid):
        st = B.pb_get(con, uid)
        if st.get("done") and st.get("prof") in WHO:
            active = con.execute("SELECT active FROM subs WHERE user_id=?", (uid,)).fetchone()
            if not active or not active["active"]:
                B.sub_callback(con, uid, chat_id, mid, "sb:on")
            else:
                B.pb_show(con, uid, chat_id, mid, st)
            B.event(con, uid, "remind_return", "mail")



def stats_line(con, since=0):
    """Use the original send event, not the last status timestamp, for both totals and detail."""
    rows = con.execute("""
        WITH sent AS (
            SELECT e.user_id, e.ts AS sent_at, e.data AS kind
            FROM events e WHERE e.type='remind'
            AND e.rowid=(SELECT MIN(x.rowid) FROM events x WHERE x.user_id=e.user_id AND x.type='remind')
            UNION ALL
            SELECT r.user_id, CASE WHEN r.status='sent' THEN r.ts END, NULL
            FROM remind r WHERE r.status IN ('sent','optout')
            AND NOT EXISTS(SELECT 1 FROM events e WHERE e.user_id=r.user_id AND e.type='remind')
        ), classified AS (
            SELECT s.user_id,
                CASE
                    WHEN s.kind LIKE 'scenario:%' THEN SUBSTR(s.kind,10)
                    WHEN s.kind IS NOT NULL THEN 'salary'
                    ELSE 'other'
                END AS kind,
                CASE WHEN s.sent_at IS NOT NULL AND (
                    EXISTS(SELECT 1 FROM events e WHERE e.user_id=s.user_id AND
                        e.type='subscribed' AND e.ts>=s.sent_at)
                    OR (u.subscribed=1 AND u.sub_at>=s.sent_at)
                ) THEN 1 ELSE 0 END AS joined
            FROM sent s LEFT JOIN users u ON u.id=s.user_id
            WHERE ?=0 OR s.sent_at>=?
        )
        SELECT kind, COUNT(*) sent, SUM(joined) joined
        FROM classified GROUP BY kind ORDER BY kind
    """, (since,since)).fetchall()
    n = sum(r["sent"] for r in rows)
    back = sum(r["joined"] for r in rows)
    already = con.execute("SELECT COUNT(*) FROM remind WHERE status='subscribed' AND ts>=?", (since,)).fetchone()[0]
    opted = con.execute("SELECT COUNT(*) FROM remind WHERE status='optout' AND ts>=?", (since,)).fetchone()[0]
    if not n and not already and not opted:
        return "Напоминания: пока не отправлялись"
    base = (f"Напоминания: отправлено {n} → вступили после {back} · "
            f"уже были в канале {already} · отказались {opted}")
    labels = {"salary":"Зарплата", "salary_continue":"Продолжение расчёта", "salary_join":"Полный разбор",
              "podbor_continue":"Продолжение подбора", "mail_offer":"Предложение рассылки",
              "mail_wait":"Вступление для рассылки", "home":"Главное меню", "other":"Остальные"}
    if rows:
        # Each person belongs to one category and detail adds up to the total.
        base += "\n" + "\n".join(
            f"• {labels.get(r['kind'],'Остальные')}: отправлено {r['sent']} → вступили {r['joined']}"
            for r in rows)
    return base
