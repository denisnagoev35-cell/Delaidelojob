"""Saved vacancy searches. Reuse existing events, delivery ledger and search."""
from collections import Counter
from html import escape
import json
import logging
import time

import delivery as DL
import podbor as PB

WEEK = 7 * 86400
log = logging.getLogger("ddbot.search")


def requested(con, sub):
    # created survives changes of filters. sub_on also covers reactivation.
    ts = con.execute("SELECT max(ts) FROM events WHERE user_id=? AND type='sub_on'",
                     (sub["user_id"],)).fetchone()[0]
    return max(ts or 0, sub["created"] or 0)


def title(bot, query):
    exp = bot.T.EXPERIENCE.get(query.get("exp"))
    return escape(bot.query_title(query) + (" · " + exp if exp else ""))


def describe(bot, con, sub):
    uid = sub["user_id"]
    q = json.loads(sub["query"])
    label = f"<code>{uid}</code> · {title(bot,q)}"
    if not sub["active"]:
        return label + "\n🔕 Выключена"
    m = con.execute("SELECT * FROM membership WHERE user_id=?", (uid,)).fetchone()
    if bot.pending_blocked(con, uid):
        state = "Бот не может написать пользователю"
    elif not m or not m["observed_at"] or (m["attempted_at"] or 0) > m["observed_at"]:
        state = "Нет подтверждения от Telegram"
    elif not m["current"]:
        state = "Вне канала по последней проверке"
    else:
        state = "В канале по последней проверке"
    status = "⏸ Пауза" if sub["paused_at"] is not None else "🔔 Включена"
    start = requested(con, sub)
    sent, last = con.execute("""SELECT count(*),max(ts) FROM mail_delivery WHERE user_id=?
        AND kind='vac' AND status='sent' AND ts>=?""", (uid,start)).fetchone()
    queue = con.execute("SELECT count(*) FROM sub_queue WHERE user_id=?", (uid,)).fetchone()[0]
    exact, near = PB.match(con, q)
    stamp = lambda ts: time.strftime("%d.%m.%Y %H:%M",time.gmtime(ts+10800)) if ts else "—"
    lines = [label, f"{status} · {state}", f"Запрос с {stamp(start)} · отправлено вакансий {sent} · очередь {queue}",
             f"Открытые за 7 дней · точных {len(exact)} · похожих {len(near)}"]
    batches = con.execute("SELECT data FROM events WHERE user_id=? AND type='sub_experience' AND ts>=?",
                          (uid,start)).fetchall()
    if batches:
        lines.append(f"Отправлено в сводках с уточнением опыта — {sum(len(json.loads(x[0])) for x in batches)}")
    if last:
        lines.append("Последняя отправка по запросу · " + stamp(last))
    if exact and not sent:
        earlier = sum(r["date"] < start for r,_ in exact)
        lines.append(f"До запроса {earlier} · с момента запроса {len(exact)-earlier}")
    if not exact:
        reasons = Counter(d for _, diffs in near for d in diffs)
        lines.append("Частые отличия · " + ", ".join(f"{escape(d)} ({n})" for d,n in reasons.most_common(2))
                     if reasons else "Нет открытых вакансий по профессии за неделю")
    return "\n".join(lines)


def report(bot, con, chat):
    rows = con.execute("SELECT * FROM subs ORDER BY active DESC,user_id").fetchall()
    active = [s for s in rows if s["active"]]
    paused = sum(s["paused_at"] is not None for s in active)
    queue = con.execute("SELECT count(*) FROM sub_queue").fetchone()[0]
    msg = (f"🔔 <b>Рассылка · активны {len(active)} из {len(rows)}</b>\n"
           f"Из них на паузе {paused} · в очереди вакансий {queue}\n"
           "Включая тестовые запросы. Время МСК. Показаны текущие совпадения.\nПодробно — /rass ID")
    for sub in rows:
        try:
            block = describe(bot, con, sub)
        except (ValueError, KeyError, TypeError):
            block = f"<code>{sub['user_id']}</code> · не удалось разобрать запрос"
        if len((msg + block).encode("utf-16-le")) > 7600:
            bot.send(chat, msg)
            msg = "🔔 <b>Рассылка · продолжение</b>"
        msg += "\n\n" + block
    bot.send(chat, msg)


def check(bot, con, sub, now):
    uid = sub["user_id"]
    if (not sub["active"] or sub["paused_at"] is not None or sub["ping_at"] is not None
            or not bot.podbor_allowed(uid) or bot.pending_blocked(con, uid)):
        return
    start = requested(con, sub)
    ready = con.execute("SELECT max(ts) FROM events WHERE user_id=? AND type='sub_ready'",(uid,)).fetchone()[0]
    last = con.execute("SELECT max(ts) FROM mail_delivery WHERE user_id=? AND kind='vac'",(uid,)).fetchone()[0]
    # One notice per quiet spell, reset by activation, query change or delivery.
    epoch = max(start, ready or 0, last or 0)
    if not epoch or now-epoch < WEEK or DL.seen(con,"no_match",uid,epoch):
        return
    if con.execute("SELECT 1 FROM sub_queue WHERE user_id=?",(uid,)).fetchone():
        return
    q = json.loads(sub["query"])
    exact, near = PB.match(con, q)
    if exact or bot.member(con,uid,0) is not True:
        return
    text = ("🔔 <b>Продолжаю искать работу для тебя</b>\n\n" + title(bot,q) +
            "\n\nСреди открытых вакансий за последние 7 дней точных совпадений пока нет.")
    buttons = []
    if near:
        n = len(near)
        noun = bot.plural(n,"похожая вакансия","похожие вакансии","похожих вакансий")
        text += f"\n\nЕсть {n} {noun}. В подборке видно, чем отличаются условия."
        buttons.append([("🔎 Похожие вакансии",f"sb:near:{epoch}")])
    text += "\n\nКак только появится подходящая вакансия, пришлю её сюда."
    buttons += [[("⚙️ Изменить условия",f"sb:filters:{epoch}")], [("✅ Оставить как есть",f"sb:unchanged:{epoch}")],
                [("🔕 Выключить рассылку",f"sb:stop:{epoch}")]]
    ids = DL.claim(con,"no_match",uid,[epoch])
    if not ids:
        return
    try:
        bot.send(uid,text,bot.kb(buttons))
    except bot.TgUncertain:
        DL.record_uncertain(con,"no_match",uid,ids)
    except bot.TgError as exc:
        DL.release(con,"no_match",uid,ids)
        if isinstance(exc, bot.TgBlocked):
            bot.set_pending_blocked(con,uid,True)
        elif DL.terminal(exc):
            con.execute("UPDATE subs SET active=0 WHERE user_id=?",(uid,))
            con.commit()
        log.warning("search notice %s: %s",uid,exc)
    else:
        DL.finish(con,"no_match",uid,ids,"sent")
        con.commit()


_next_check = 0


def tick(bot, con, hour):
    global _next_check
    now = int(time.time())
    if not bot.QUIET_TO <= hour < bot.QUIET_FROM or now < _next_check:
        return
    _next_check = now + 3600
    # Retain queued items for the same rolling window as the selection.
    with con:
        con.execute("""DELETE FROM sub_queue WHERE message_id IN
            (SELECT message_id FROM vac WHERE date<?)""",(now-WEEK,))
    rows = con.execute("""SELECT s.* FROM subs s JOIN users u ON u.id=s.user_id
        WHERE s.active=1 AND s.paused_at IS NULL AND s.created<=? AND u.last_seen>=?""",
        (now-WEEK,now-bot.INACTIVE_DAYS*86400)).fetchall()
    for sub in rows:
        try:
            check(bot,con,sub,now)
        except Exception:
            log.exception("search notice for %s",sub["user_id"])


def detail(bot, con, chat, uid):
    """Explain today's matches without assuming what the parser saw at publication."""
    sub = con.execute("SELECT * FROM subs WHERE user_id=?", (uid,)).fetchone()
    if not sub or not sub["active"]:
        return bot.send(chat,"Активного запроса с таким ID нет.")
    start = requested(con,sub)
    q = json.loads(sub["query"])
    exact, near = PB.match(con,q)
    lines = [describe(bot,con,sub), "", "<b>Точные совпадения за 7 дней</b>"]
    if not exact:
        lines.append("Нет")
    for r,_ in exact:
        mid = r["message_id"]
        stamp = time.strftime("%d.%m %H:%M",time.gmtime(r["date"]+10800))
        delivery = DL.previous(con,uid,mid)
        queued = con.execute("SELECT 1 FROM sub_queue WHERE user_id=? AND message_id=?",(uid,mid)).fetchone()
        status = "до запроса" if r["date"] < start else "с момента запроса"
        if delivery:
            status += " · " + {"sent":"отправлена","uncertain":"исход неизвестен",
                                 "sending":"отправка начата"}.get(delivery["status"],"статус неизвестен")
            if delivery["item_id"] != mid:
                status += f" · повтор №{delivery['item_id']}"
            if delivery["ts"] < start:
                status += " по прежнему запросу"
        elif queued:
            status += " · в очереди"
        elif r["date"] >= start:
            status += " · нет записи об отправке и в очереди"
        lines.append(f'<a href="{bot.post_link(mid)}">№{mid}</a> · {stamp} · {status}')
    unknown = [(r,d) for r,d in near if PB.EXPERIENCE_UNKNOWN in d]
    if unknown:
        lines += ["","<b>Опыт не удалось определить</b>"]
        for r,d in unknown:
            mid = r["message_id"]
            reason = "только опыт" if len(d)==1 else "есть и другие отличия"
            delivery = DL.previous(con,uid,mid)
            if delivery:
                reason += " · " + ("отправлена" if delivery["status"]=="sent" else "отправка не подтверждена")
                if delivery["item_id"] != mid:
                    reason += f" · повтор №{delivery['item_id']}"
            elif r["date"] < start:
                reason += " · до запроса"
            lines.append(f'<a href="{bot.post_link(mid)}">№{mid}</a> · {reason}')
    lines += ["","Условия сверены сейчас. На момент публикации они могли отличаться."]
    msg = ""
    for line in lines:
        if len((msg+line).encode("utf-16-le")) > 7600:
            bot.send(chat,msg.rstrip())
            msg = ""
        msg += line + "\n"
    bot.send(chat,msg.rstrip())


def experience_enabled(con, uid):
    return not con.execute("SELECT 1 FROM state WHERE key=?", (f"exp_off:{uid}",)).fetchone()


def experience_hint(con, uid, q):
    if q.get("exp") in ("none","lt1","1to3","gt3") and experience_enabled(con,uid):
        return "Если нужно уточнить только опыт, пришлю такие вакансии отдельно в 20:00 МСК. "
    return ""


def toggle_experience(bot, con, uid, mid, enabled):
    sub = con.execute("SELECT active FROM subs WHERE user_id=?", (uid,)).fetchone()
    if not sub or not sub["active"]:
        return bot.edit(uid,mid,"Рассылка выключена.",bot.kb([[bot.PODBOR_BTN]]))
    key = f"exp_off:{uid}"
    with con:
        if enabled:
            con.execute("DELETE FROM state WHERE key=?", (key,))
        else:
            con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?, '1')", (key,))
    text = ("Снова буду присылать дополнительную сводку." if enabled else
            "Теперь буду присылать только точные совпадения.")
    button = ("🔕 Только точные совпадения","sb:exp_off") if enabled else ("🔔 Вернуть сводку","sb:exp_on")
    # Keep the original links accessible after opting out.
    return bot.send(uid,text+" Остальные настройки рассылки сохранены.",bot.kb([[button]]))


def experience_summary(bot, con, uid):
    """One evening batch per user. Reserve vacancy IDs in the shared delivery ledger."""
    now = int(time.time())
    local = bot.msk_now()
    if local.tm_hour != 20 or not bot.podbor_allowed(uid) or bot.pending_blocked(con,uid):
        return
    sub = con.execute("""SELECT * FROM subs WHERE user_id=? AND active=1
                         AND paused_at IS NULL AND ping_at IS NULL""", (uid,)).fetchone()
    if not sub or not experience_enabled(con,uid):
        return
    day = int(time.strftime("%Y%m%d",local))
    if DL.seen(con,"exp_day",uid,day):
        return
    q = json.loads(sub["query"])
    start = requested(con,sub)
    if not start or q.get("exp") not in ("none","lt1","1to3","gt3"):
        return
    _, near = PB.match(con,q)
    def heading(single):
        name = "Ещё одна вакансия для тебя" if single else "Ещё несколько вакансий для тебя"
        intro = ("Вакансия подходит под твой запрос, но работодатель не указал точные требования к опыту."
                 if single else
                 "Эти вакансии подходят под твой запрос, но работодатели не указали точные требования к опыту.")
        return (f"🔎 <b>{name}</b>\n\n<i>{title(bot,q)}</i>\n\n{intro}\n\n"
                "Возможно, твоего опыта достаточно — уточни при отклике.\n\n"
                "<i>Твои настройки поиска сохранены. Вакансии с полным совпадением "
                "я продолжу присылать отдельно.</i>")

    ids = []
    text = ""
    header_size = max(len(heading(one).encode("utf-16-le")) for one in (True,False))
    for row, diffs in near:
        mid = row["message_id"]
        if (diffs != [PB.EXPERIENCE_UNKNOWN] or not start <= row["date"] <= now
                or DL.seen(con,"vac",uid,mid)):
            continue
        item = bot.vac_line(row)
        if header_size + len((text+"\n\n"+item).encode("utf-16-le")) > 7600:
            break
        ids.append(mid)
        text += "\n\n"+item
        if len(ids) == 10:
            break
    if not ids:
        return
    member = bot.member(con,uid,0)
    if member is None:
        raise bot.TgError("membership unavailable")
    if not member:
        bot.pause_sub(con,sub)
        return
    text = heading(len(ids)==1) + text
    markup = bot.kb([[("🔕 Только точные совпадения","sb:exp_off")]])
    # Acquire both reservations in one SQLite transaction, including across restart.
    stamps = [("exp_day",uid,day,now)] + [("vac",uid,i,now) for i in ids]
    with con:
        if any(DL.seen(con,k,u,i) for k,u,i,_ in stamps):
            return
        con.executemany("INSERT INTO mail_delivery VALUES(?,?,?,'sending',?)",stamps)
        for mid in ids:
            DL.remember(con,uid,mid)
    try:
        bot.send(uid,text,markup)
    except bot.TgUncertain:
        status = "uncertain"
    except bot.TgError as exc:
        with con:
            con.executemany("""DELETE FROM mail_delivery WHERE kind=? AND user_id=?
                AND item_id=? AND status='sending'""",[s[:3] for s in stamps])
        if isinstance(exc, bot.TgBlocked):
            bot.set_pending_blocked(con,uid,True)
            return
        if DL.terminal(exc):
            with con:
                con.execute("UPDATE subs SET active=0 WHERE user_id=?", (uid,))
            return
        raise
    else:
        status = "sent"
    with con:
        DL.finish(con,"exp_day",uid,[day],status)
        DL.finish(con,"vac",uid,ids,status)
        if status=="sent":
            con.execute("INSERT INTO events VALUES(?,?,?,?)",(now,uid,"sub_experience",json.dumps(ids)))
