"""Офлайн-конверсии в Яндекс Метрику — чтобы Директ учился на запуске бота и подписке, а не на клике.

Сайт /zarplata/ (utm_source=yandex) ведёт в бота с меткой yc_<yclid> (номер клика Директа из адреса страницы —
есть всегда, не зависит от загрузки счётчика), а без yclid — ya_<ClientID Метрики>.
Бот отправляет в Метрику две цели (тип «JavaScript-событие»):
  tg_start     — человек запустил бота;
  tg_subscribe — человек подписался на канал (бот проверяет сам 3 дня после запуска).
Префиксы old_ и master_ разделяют кампании в /stats, но не попадают в Метрику.
Нужно в /etc/ddbot.env: YM_COUNTER=113889494, YM_TOKEN=<OAuth-токен с доступом к Метрике>.
Без токена конверсии копятся в очереди и уйдут, когда токен появится.
"""
import http.client
import logging
import os
import re
import time
import uuid

log = logging.getLogger("ddbot.ym")

COUNTER = os.environ.get("YM_COUNTER", "").strip()
TOKEN = os.environ.get("YM_TOKEN", "").strip()
SRC_RE = re.compile(r"^(ya|yc)_(\d{6,30})$")
DIRECT_LABELS = {
    "ya_old": "Директ · Бот приманка",
    "ya_master": "Директ · Мастер",
    "ya_direct": "Директ · без разбивки",
}
YC = "y:"               # в ym_users.cid / ym_queue.cid: «y:<yclid>», иначе — ClientID
T_START, T_SUB = "tg_start", "tg_subscribe"
CHECK_DAYS = 3          # сколько дней после запуска проверять подписку
CHECK_EVERY = 3600      # раз в час
UPLOAD_EVERY = 600      # раз в 10 минут
ALERT_EVERY = 86400     # предупреждать админа об ошибке Метрики не чаще раза в сутки
_next = {"check": 0, "upload": 0}
B = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS ym_users(
  user_id INTEGER PRIMARY KEY, cid TEXT, started INTEGER, subscribed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ym_queue(
  cid TEXT, target TEXT, ts INTEGER, sent INTEGER DEFAULT 0, PRIMARY KEY(cid, target));
"""


def init(bot):
    global B
    B = bot


def enabled():
    return bool(COUNTER and TOKEN)


def parse(payload):
    """Keep campaign attribution separate from the original Metrika identifier."""
    prefix, _, rest = (payload or "").partition("_")
    tagged = prefix in ("old", "master")
    source = "ya_" + prefix if tagged else "ya_direct"
    raw = rest if tagged else payload
    if tagged and raw == "ya_direct":
        return source, None
    m = SRC_RE.fullmatch(raw or "")
    if not m:
        return payload, None
    return source, (YC + m.group(2) if m.group(1) == "yc" else m.group(2))


def _queue(con, cid, target):
    con.execute("INSERT OR IGNORE INTO ym_queue(cid, target, ts) VALUES(?,?,?)", (cid, target, int(time.time())))
    con.commit()


def on_start(con, uid, cid):
    """Запуск бота по ссылке с ClientID. Кто уже был в канале — подпиской не считаем."""
    state = B.member(con, uid, 0)
    already = 1 if state is True else 0
    con.execute("INSERT INTO ym_users(user_id, cid, started, subscribed) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET cid=excluded.cid, started=excluded.started, "
                "subscribed=MAX(subscribed, excluded.subscribed)", (uid, cid, int(time.time()), already))
    con.commit()
    _queue(con, cid, T_START)


def on_subscribed(con, uid):
    row = con.execute("SELECT cid FROM ym_users WHERE user_id=? AND subscribed=0", (uid,)).fetchone()
    if not row:
        return
    con.execute("UPDATE ym_users SET subscribed=1 WHERE user_id=?", (uid,))
    con.execute("INSERT OR IGNORE INTO ym_queue(cid, target, ts) VALUES(?,?,?)", (row["cid"], T_SUB, int(time.time())))
    con.commit()


def _check(con):
    """Подписался на канал, но не вернулся в бота — всё равно засчитываем."""
    since = int(time.time()) - CHECK_DAYS * 86400
    rows = con.execute("SELECT user_id FROM ym_users WHERE subscribed=0 AND started>=? LIMIT 50", (since,)).fetchall()
    for r in rows:
        uid = r["user_id"]
        B.member(con, uid, 0)


def _upload(rows, kind="CLIENT_ID"):
    col = "Yclid" if kind == "YCLID" else "ClientId"
    csv = f"{col},Target,DateTime\n" + "".join(f"{r['cid'][len(YC):] if r['cid'].startswith(YC) else r['cid']},{r['target']},{r['ts']}\n" for r in rows)
    bd = uuid.uuid4().hex
    body = (f'--{bd}\r\nContent-Disposition: form-data; name="file"; filename="conv.csv"\r\n'
            f"Content-Type: text/csv\r\n\r\n{csv}\r\n--{bd}--\r\n").encode()
    c = http.client.HTTPSConnection("api-metrika.yandex.net", timeout=30)
    try:
        c.request("POST", f"/management/v1/counter/{COUNTER}/offline_conversions/upload?client_id_type={kind}",
                  body=body, headers={"Authorization": f"OAuth {TOKEN}",
                                      "Content-Type": f"multipart/form-data; boundary={bd}"})
        r = c.getresponse()
        raw = r.read()
    finally:
        c.close()
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status}: {raw[:300].decode(errors='replace')}")


def _st(con, key, value=None):
    if value is None:
        r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
    con.commit()


def _why(err):
    e = str(err)
    if "invalid_token" in e or "HTTP 401" in e or "HTTP 403" in e:
        return "токен недействителен — нужно перевыпустить YM_TOKEN"
    return e[:200]


def _alert(con, err):
    """Ошибка отправки — сообщить админам, не чаще раза в сутки."""
    last = float(_st(con, "ym_alert") or 0)
    if time.time() - last < ALERT_EVERY:
        return
    wait = con.execute("SELECT COUNT(*) FROM ym_queue WHERE sent=0").fetchone()[0]
    txt = (f"⚠️ Метрика не принимает конверсии: {_why(err)}.\n"
           f"В очереди {wait}. Уйдут, когда отправка заработает (по yclid Метрика берёт ~3 недели после клика).")
    for a in B.ADMIN_IDS:
        try:
            B.send(a, txt.replace("<", "&lt;"))
        except Exception as e:
            log.warning("Метрика: не смог предупредить %s: %s", a, e)
    _st(con, "ym_alert", time.time())


def _recovered(con):
    if float(_st(con, "ym_alert") or 0) <= 0:
        return
    _st(con, "ym_alert", 0)
    for a in B.ADMIN_IDS:
        try:
            B.send(a, "✅ Метрика: конверсии снова уходят.")
        except Exception as e:
            log.warning("Метрика: не смог сообщить %s: %s", a, e)


def tick(con):
    now = time.time()
    if now >= _next["check"]:
        _next["check"] = now + CHECK_EVERY
        _check(con)
    if enabled() and now >= _next["upload"]:
        _next["upload"] = now + UPLOAD_EVERY
        rows = con.execute("SELECT cid, target, ts FROM ym_queue WHERE sent=0 ORDER BY ts LIMIT 500").fetchall()
        groups = {"CLIENT_ID": [r for r in rows if not r["cid"].startswith(YC)],
                  "YCLID": [r for r in rows if r["cid"].startswith(YC)]}
        for kind, part in groups.items():   # отдельной загрузкой на каждый тип идентификатора
            if not part:
                continue
            try:
                _upload(part, kind)
            except Exception as e:
                log.warning("Метрика: не отправил %s конверсий (%s): %s", len(part), kind, e)
                _next["upload"] = now + 1800
                _alert(con, e)
                continue
            con.executemany("UPDATE ym_queue SET sent=1 WHERE cid=? AND target=?",
                            [(r["cid"], r["target"]) for r in part])
            con.commit()
            log.info("Метрика: отправлено %s конверсий (%s)", len(part), kind)
            _recovered(con)


def stats_line(con, since=0):
    n = lambda where, *a: con.execute("SELECT COUNT(*) FROM ym_queue WHERE ts>=? AND " + where, (since, *a)).fetchone()[0]
    starts, subs, wait = n("target=?", T_START), n("target=?", T_SUB), n("sent=0")
    yc = n("target=? AND cid LIKE 'y:%'", T_START)
    return (f"Метрика (Директ): запуски {starts} (по yclid {yc}), подписки {subs}, ждут отправки {wait}"
            + ("" if enabled() else " (нет YM_TOKEN)"))
