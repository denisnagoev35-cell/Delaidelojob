"""MAX delivery. SQLite stays on the bot thread. Network work runs separately."""
import json
import html
from urllib.parse import quote
import os
import time
import uuid
import re
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

_pool = ThreadPoolExecutor(2)
_active = {}
API = "https://platform-api2.max.ru"


def request(url, data, mime="application/json", auth=True, *, method=None):
    headers = {"Content-Type": mime}
    if auth:
        headers["Authorization"] = os.environ["MAX_BOT_TOKEN"]
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=18) as res:
        return json.load(res)


def upload(image):
    url = request(API + "/uploads?type=image", b"")["url"]
    if not url.startswith("https://"):
        raise ValueError()
    sep = uuid.uuid4().hex
    ext,mime=("png","image/png") if image.startswith(b"\x89PNG\r\n\x1a\n") else ("jpg","image/jpeg")
    start = (f'--{sep}\r\nContent-Disposition: form-data; name="data"; filename="cover.{ext}"'
             f'\r\nContent-Type: {mime}\r\n\r\n').encode()
    return request(url, start + image + f"\r\n--{sep}--\r\n".encode(),
                   "multipart/form-data; boundary=" + sep, False)


def photo_payload(result):
    token = result.get("token")
    if not token:
        photos = result.get("photos") or {}
        if isinstance(photos, dict) and len(photos) == 1:
            token = next(iter(photos.values())).get("token")
    if not isinstance(token, str) or not token.strip():
        raise ValueError("missing image token")
    return {"token": token}


PLACEMENT_URL = "https://max.ru/u/f9LHodD0cOJa2X3FkCZFdtSm9WNdEhfAhYIcLBftdOsDv7hVrxGX3hVvAB8"
_PLACEMENT = re.compile(r"""(?<![\w./@-])(?:https?://)?t\.me/delaidelojob\?direct(?=$|[\s"'<>),.!])""", re.I)


def placement_links(body):
    if body.get("text"):
        body["text"] = _PLACEMENT.sub(PLACEMENT_URL, body["text"])
    for item in body.get("attachments") or []:
        if item.get("type") == "inline_keyboard":
            for row in item["payload"]["buttons"]:
                for button in row:
                    if _PLACEMENT.fullmatch(button.get("url", "")):
                        button["url"] = PLACEMENT_URL


def deliver(channel, job, download):
    try:
        body = job["body"]
        # Resolve older posts in the delivery thread. Never block Telegram on MAX link lookups.
        deadline=time.monotonic()+15
        for old,mid in (job.pop("lookups",None) or {}).items():
            if time.monotonic()>=deadline:
                break
            try:
                msg=request(API+"/messages/"+quote(mid,safe=""),None)
                if msg.get("body",{}).get("mid")==mid and valid_url(msg.get("url")):
                    body["text"]=re.sub(r'<a href="'+re.escape(old)+r'">([^<]+) · Telegram</a>',
                        lambda m:f'<a href="{html.escape(msg["url"],quote=True)}">{m[1]}</a>',body["text"])
            except Exception:
                pass
        # MAX channels reject notify=false, including on retries of legacy jobs.
        body.pop("notify", None)
        placement_links(body)
        if job["photo"]:
            if job["local"]:
                with open(job["photo"], "rb") as f:
                    data = f.read()
            else:
                data = download(job["photo"], tries=1)
            body["attachments"].insert(0, {"type": "image", "payload": photo_payload(upload(data))})
        if not body.get("attachments"):
            body.pop("attachments", None)
        payload = json.dumps(body, ensure_ascii=False).encode()
    except Exception:
        return "retry", "подготовка фото"
    try:
        result = request(API + "/messages?disable_link_preview=true&chat_id=" + channel, payload)
        message = result["message"]
        mid = message["body"]["mid"]
        url = message.get("url")
        return ("done", mid, url) if url else ("done", mid)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e)
            code = detail.get("code")
            msg = f"{e.code} {code or ''} {detail.get('message') or ''}"
            for secret in (os.getenv("MAX_BOT_TOKEN"), os.getenv("BOT_TOKEN")):
                if secret:
                    msg = msg.replace(secret, "***")
            msg = re.sub(r"https?://\S+|[A-Za-z0-9_=-]{32,}|\d{7,}", "***", " ".join(msg.split()))[:240]
        except Exception:
            code, msg = None, str(e.code)
        if (code == "attachment.not.ready" or "attachment.file.not.processed" in msg) and job.get("photo"):
            if not job.get("_waited"):
                job["_waited"] = True
                job["photo"] = None
                time.sleep(3)
                return deliver(channel, job, download)
            return "retry", msg
        if code == "attachment.not.ready" or e.code == 429:
            return "retry", msg
        return ("error" if 400 <= e.code < 500 else "uncertain"), msg
    except Exception:
        return "uncertain", "нет подтверждения"


def valid_url(url):
    return isinstance(url, str) and bool(re.fullmatch(r"https://(?:www\.)?max\.ru/[^\s<>\"']+", url))


def prepare(con):
    con.execute("""CREATE TABLE IF NOT EXISTS max_delivery(
        id TEXT PRIMARY KEY, channel TEXT, job TEXT, status TEXT, attempts INTEGER,
        due INTEGER, result TEXT)""")


def form_link(con,body):
    if os.getenv("ANKETA_MODE","").strip().lower()!="on":
        return
    config=dict(con.execute("SELECT key,value FROM state WHERE key IN ('mx:mode','mx:bot_url','mx:tg_bot')"))
    root=config.get("mx:bot_url","")
    tg=config.get("mx:tg_bot","")
    if config.get("mx:mode")!="live" or not tg or not re.fullmatch(r"https://max\.ru/[a-zA-Z0-9_]+\?start=",root):
        return
    old=f"https://t.me/{tg}?start=anketa"
    new=root+"anketa_post"
    body["text"]=body["text"].replace(f'href="{old}"',f'href="{new}"')
    for item in body.get("attachments",[]):
        if item.get("type")=="inline_keyboard":
            for row in item["payload"]["buttons"]:
                for button in row:
                    if button.get("url")==old:
                        button["url"]=new


def enqueue(con, key, text, photo, local, silent, button, download, warn, *, lookups=None):
    channel = os.getenv("MAX_CHANNEL_ID", "").strip()
    if not channel and not os.getenv("MAX_BOT_TOKEN"):
        return
    if not re.fullmatch(r"-?\d+", channel) or not os.getenv("MAX_BOT_TOKEN"):
        warn("MAX не настроен. Проверь MAX_CHANNEL_ID и MAX_BOT_TOKEN.")
        return
    attachments = []
    if button:
        label, url = button
        attachments.append({"type": "inline_keyboard", "payload": {"buttons": [
            [{"type": "link", "text": label, "url": url}]]}})
    body = {"text": re.sub(r"</?tg-spoiler>| expandable(?=>)", "", text),
            "format": "html", "attachments": attachments}
    form_link(con,body)
    job = json.dumps(dict(body=body, photo=photo, local=local, lookups=lookups))
    prepare(con)
    con.execute("INSERT OR IGNORE INTO max_delivery VALUES(?,?,?,'wait',0,0,'')",
                (key, channel, job))
    con.commit()
    tick(con, download, warn)


def tick(con, download, warn):
    if not os.getenv("MAX_BOT_TOKEN"):
        return
    prepare(con)
    now = int(time.time())
    for key, future in list(_active.items()):
        if not future.done():
            continue
        status, result, *links = future.result()
        if status == "done" and links and valid_url(links[0]):
            con.execute("INSERT OR REPLACE INTO state(key,value) VALUES(?,?)", ("mx:url:"+key, links[0]))
        count = con.execute("SELECT attempts FROM max_delivery WHERE id=?", (key,)).fetchone()[0]
        if status == "retry":
            status = "wait" if count < 4 else "error"
        con.execute("""UPDATE max_delivery SET status=?,result=?,due=?,
                    job=CASE WHEN ?='done' THEN '' ELSE job END WHERE id=?""",
                    (status, result, now + 5 ** count, status, key))
        con.commit()
        del _active[key]
        if status in ("error", "uncertain"):
            note = "проверь канал перед повтором" if status == "uncertain" else "пост не вышел"
            warn(f"MAX {key} — {note} ({result}).")
    for key, in con.execute("SELECT id FROM max_delivery WHERE status='sending' AND due<?", (now,)).fetchall():
        if key not in _active:
            con.execute("UPDATE max_delivery SET status='uncertain' WHERE id=? AND status='sending'", (key,))
            con.commit()
            warn(f"MAX {key} — отправка прервана, проверь канал.")
    for key, channel, job in con.execute("""SELECT id,channel,job FROM max_delivery
            WHERE status='wait' AND due<=? ORDER BY rowid LIMIT ?""",
            (now, 2-len(_active))).fetchall():
        if con.execute("""UPDATE max_delivery SET status='sending',attempts=attempts+1,
                        due=? WHERE id=? AND status='wait'""", (now+180, key)).rowcount:
            con.commit()
            _active[key] = _pool.submit(deliver, channel, json.loads(job), download)
        else:
            con.commit()


def retry_failed(con, key):
    with con:
        return con.execute("""UPDATE max_delivery SET status='wait',due=0,attempts=0
            WHERE id=? AND status='error' AND job<>''""", (key,)).rowcount


if __name__ == "__main__":
    import argparse
    import sqlite3
    parser = argparse.ArgumentParser()
    parser.add_argument("queue_id", type=int)
    parser.add_argument("--db", default="data/ddbot.sqlite3")
    args = parser.parse_args()
    db = sqlite3.connect("file:" + args.db + "?mode=rw", uri=True)
    key = f"queue-{args.queue_id}"
    if retry_failed(db, key):
        print("Повтор только в MAX. Жду ответ…", flush=True)
    for _ in range(45):
        row = db.execute("SELECT status,result FROM max_delivery WHERE id=?", (key,)).fetchone()
        if not row or row[0] not in ("wait", "sending"):
            break
        time.sleep(1)
    print(key, *(row or ["не найден"]))
