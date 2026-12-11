"""Durable delivery attempts for vacancy and employer mailings.

A known rejection is retryable. If a request may have reached Telegram but its
reply is lost, we retain an uncertain record and never blindly send the same
item again. Telegram Bot API does not provide an idempotency key for sends.
"""
import time
import logging

log=logging.getLogger("ddbot.delivery")
SCHEMA="""
CREATE TABLE IF NOT EXISTS mail_delivery(
 kind TEXT, user_id INTEGER, item_id INTEGER, status TEXT, ts INTEGER,
 PRIMARY KEY(kind,user_id,item_id));
CREATE TABLE IF NOT EXISTS mail_jobs(
 kind TEXT, slot TEXT, user_id INTEGER, next_try INTEGER,
 PRIMARY KEY(kind,slot,user_id));
"""

def recover(con):
    recovered=con.execute("UPDATE mail_delivery SET status='uncertain' WHERE status='sending'").rowcount
    if recovered:
        log.warning("recovered %s unconfirmed delivery records; no automatic duplicate",recovered)
    con.execute("""INSERT OR IGNORE INTO mail_delivery
        SELECT CASE type WHEN 'sub_sent' THEN 'vac' ELSE 'emp' END,
        user_id, CAST(data AS INTEGER),'sent',ts FROM events
        WHERE type IN ('sub_sent','emp_sent') AND data!='' AND data NOT GLOB '*[^0-9]*'""")
    con.commit()

def seen(con,kind,uid,item):
    return bool(con.execute("SELECT 1 FROM mail_delivery WHERE kind=? AND user_id=? AND item_id=?",
                            (kind,uid,item)).fetchone())

def claim(con,kind,uid,items):
    now=int(time.time())
    chosen=[]
    for item in items:
        if con.execute("INSERT OR IGNORE INTO mail_delivery VALUES(?,?,?,'sending',?)",
                       (kind,uid,item,now)).rowcount:
            chosen.append(item)
    con.commit()
    return chosen

def finish(con,kind,uid,items,status):
    con.executemany("UPDATE mail_delivery SET status=?,ts=? WHERE kind=? AND user_id=? AND item_id=?",
                    [(status,int(time.time()),kind,uid,item) for item in items])

def release(con,kind,uid,items):
    con.executemany("DELETE FROM mail_delivery WHERE kind=? AND user_id=? AND item_id=? AND status='sending'",
                    [(kind,uid,item) for item in items])
    con.commit()

def record_uncertain(con,kind,uid,items):
    finish(con,kind,uid,items,"uncertain")
    con.commit()
    log.warning("delivery uncertain: %s user=%s item_ids=%s; automatic duplicate suppressed",kind,uid,items)

def terminal(exc):
    return any(w in str(exc).lower() for w in ("blocked","deactivated","chat not found"))

def run_slot(con,kind,slot,state_key,queue_table,active_table,sender):
    """Snapshot the users scheduled for this slot, persist, retry only failed jobs."""
    now=int(time.time())
    done=con.execute("SELECT value FROM state WHERE key=?",(state_key,)).fetchone()
    if not done or done["value"]!=slot:
        con.execute("DELETE FROM mail_jobs WHERE kind=? AND slot!=?",(kind,slot))
        con.execute(f"INSERT OR IGNORE INTO mail_jobs SELECT ?,?,q.user_id,? FROM {queue_table} q "
                    f"JOIN {active_table} s ON s.user_id=q.user_id WHERE s.active=1 GROUP BY q.user_id",
                    (kind,slot,now))
        con.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (state_key,slot))
        con.commit()
    for row in con.execute("SELECT user_id FROM mail_jobs WHERE kind=? AND slot=? AND next_try<=? ORDER BY user_id",
                           (kind,slot,now)).fetchall():
        uid=row["user_id"]
        try:
            sender(con,uid)
        except Exception:
            log.exception("digest %s user=%s; queue retained",kind,uid)
            con.execute("UPDATE mail_jobs SET next_try=? WHERE kind=? AND slot=? AND user_id=?",
                        (now+300,kind,slot,uid))
        else:
            con.execute("DELETE FROM mail_jobs WHERE kind=? AND slot=? AND user_id=?",(kind,slot,uid))
        con.commit()
