"""Membership observations, separate from legacy subscription counters."""
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS membership(
 user_id INTEGER PRIMARY KEY, baseline INTEGER, baseline_at INTEGER,
 current INTEGER, observed_at INTEGER, joined_at INTEGER, left_at INTEGER,
 inferred INTEGER DEFAULT 0, first_left INTEGER, attempted_at INTEGER);
CREATE TABLE IF NOT EXISTS pending_full(
 user_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, profession TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS membership_events(
 user_id INTEGER, ts INTEGER, member INTEGER, PRIMARY KEY(user_id, ts, member));
"""

def migrate(con):
    if con.execute("SELECT 1 FROM state WHERE key='membership_pending_migration_v2'").fetchone():
        return
    # The last need_sub must be later (including insertion order on second ties) than any full.
    con.execute("""INSERT OR IGNORE INTO pending_full(user_id,chat_id,profession)
        SELECT e.user_id,e.user_id,e.data FROM events e JOIN users u ON u.id=e.user_id
        WHERE e.type='need_sub' AND e.data IS NOT NULL AND e.data!=''
          AND e.rowid=(SELECT MAX(x.rowid) FROM events x WHERE x.user_id=e.user_id
                       AND x.type IN ('need_sub','full','start','remind_off'))""")
    con.execute("INSERT INTO state(key,value) VALUES('membership_pending_migration_v2','1')")
    con.commit()


def status(m):
    st = m.get("status")
    if st in ("creator", "administrator", "member"):
        return True
    if st in ("left", "kicked"):
        return False
    if st == "restricted" and "is_member" in m:
        return bool(m["is_member"])
    return None

def observe(con, uid, state, ts=None, previous=None, initial=False):
    """Never infer a join date from a snapshot; an explicit transition has a date."""
    if state is None:
        return False
    ts = int(time.time()) if ts is None else ts
    u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        return False
    con.execute("INSERT OR IGNORE INTO membership(user_id) VALUES(?)", (uid,))
    r = con.execute("SELECT * FROM membership WHERE user_id=?", (uid,)).fetchone()
    if r["observed_at"] is not None and ts < r["observed_at"]:
        # Earlier explicit events can establish an exact transition missed by a later snapshot.
        if previous is None:
            return False
    baseline = r["baseline"]
    if baseline is None and initial:
        baseline = int(state)
        con.execute("UPDATE membership SET baseline=?, baseline_at=? WHERE user_id=?", (baseline, ts, uid))
    joined = False
    if state and previous is False and ts >= u["first_seen"] and baseline != 1 and (not u["subscribed"] or (r["inferred"] and r["joined_at"] is None and r["baseline"] == 0)):
        joined = not u["subscribed"]
        con.execute("UPDATE membership SET joined_at=COALESCE(joined_at,?), inferred=0 WHERE user_id=?", (ts, uid))
        if not joined:
            con.execute("UPDATE users SET sub_at=COALESCE(sub_at,?) WHERE id=?", (ts, uid))
    elif state and baseline == 0 and not u["subscribed"] and previous is None:
        # Known nonmember at entry, now member; conversion known but date unknown.
        joined = True
        con.execute("UPDATE membership SET inferred=1 WHERE user_id=?", (uid,))
    if previous is not None and previous != state:
        con.execute("INSERT OR IGNORE INTO membership_events VALUES(?,?,?)", (uid, ts, int(state)))
        if not state:
            con.execute("UPDATE membership SET left_at=?, first_left=CASE WHEN joined_at IS NOT NULL AND ?>=joined_at THEN COALESCE(first_left,?) ELSE first_left END WHERE user_id=?", (ts, ts, ts, uid))
    elif not state and r["current"] == 1:
        # Snapshot identifies departure, not its time; retention becomes uncertain.
        con.execute("UPDATE membership SET inferred=1 WHERE user_id=?", (uid,))
    if r["observed_at"] is None or ts >= r["observed_at"]:
        con.execute("UPDATE membership SET current=?, observed_at=? WHERE user_id=?", (int(state), ts, uid))
        con.execute("UPDATE users SET member=?, member_at=? WHERE id=?", (int(state), ts, uid))
    if joined:
        con.execute("UPDATE users SET subscribed=1, sub_at=COALESCE(sub_at,?) WHERE id=?", (ts if previous is False else None, uid))
        con.execute("INSERT INTO events VALUES(?,?,?,?)", (ts, uid, "subscribed", "chat_member" if previous is False else "membership_check"))
    con.commit()
    return joined

def retention(con, days, now=None, since=0, source=None):
    """Continuous first-spell retention, only cohorts old enough; uncertain rows excluded."""
    now = int(time.time()) if now is None else now
    span = days * 86400
    sql = "SELECT joined_at, first_left, inferred, observed_at FROM membership WHERE joined_at BETWEEN ? AND ?"
    args = [since, now-span]
    if source is not None:
        sql += " AND user_id IN (SELECT id FROM users WHERE source=? AND first_seen>=?)"
        args.extend([source, since])
    rows = con.execute(sql, args).fetchall()
    known = [r for r in rows if not r["inferred"] and (r["first_left"] is not None or (r["observed_at"] or 0)>=r["joined_at"]+span)]
    return sum(r["first_left"] is None or r["first_left"]>=r["joined_at"]+span for r in known), len(known), len(rows)-len(known)
