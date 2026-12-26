"""Conservative identity for paid reposts. Never change channel messages."""
from functools import lru_cache
import hashlib
import html
import re
import unicodedata

WINDOW = 30 * 86400
FOOTER = re.compile(
    r"^(?:(?:ищешь работу\??\s+оставь анкету|разместить вакансию)\s*:|"
    r"оставить анкету\s*·\s*💼\s*разместить вакансию\s*$)", re.I)
TOKEN = re.compile(r"@\w+|\d+(?:[.:,]\d+)+|\w+|[%₽$€/+]", re.U)


@lru_cache(maxsize=4096)
def normalized(text):
    text = unicodedata.normalize("NFKC",html.unescape(text)).casefold().replace("ё","е")
    text = re.sub(r"(?m)^📝 оставить анкету[ \t]*\r?\n💼 разместить вакансию[ \t\r]*$", "", text)
    blocks = []
    for line in text.splitlines():
        line = re.sub(r"^[^\w@#+]+","",line)
        if FOOTER.match(line):
            continue
        line = re.sub(r"(?<!\w)#(?:повар|официант|бармен|бариста|хостес|кальянщик|администратор|курьер|хозперсонал)\b", "", line)
        line = re.sub(r"(?<=\d)[ \t]+(?=\d{3}\b)", "", line)
        line = re.sub(r"(?<=\d)\s*[-–—‑]\s*(?=\d)", " – ", line)
        line = re.sub(r"(?<=\d)\s*([.,:])\s*(?=\d)", r"\1", line)
        # Keep word order within each clause, in particular street numbers,
        # shifts and which figure belongs to which job. Ignore decorative icons.
        for part in re.split(r"[;•·]|(?<!\d),|,(?!\d)", line):
            words = [x.rstrip(".") for x in TOKEN.findall(part)]
            if words:
                blocks.append(tuple(words))
    return tuple(sorted(blocks))


@lru_cache(maxsize=2048)
def bindings(text):
    # Moving an address from one role to another is not a cosmetic reordering.
    from podbor import structured_offers
    offers = structured_offers(text)
    if len(offers) < 2:
        return ()
    return tuple(sorted(repr((o["prof"],o["sal_min"],o["sal_max"],o["unit"],
                               sorted(o["cities"]),o["metro"],o["schedule"],o["noexp"]))
                        for o in offers))


@lru_cache(maxsize=4096)
def fingerprint(text, terms):
    return hashlib.sha256(repr((normalized(text),terms,bindings(text))).encode()).hexdigest()


def key(row):
    """Use the original stored row, before projecting onto a particular role."""
    r = dict(row)
    body = normalized(r.get("text") or "")
    if not body:
        return "id:" + str(r["message_id"])
    roles = tuple(sorted((r.get("profs") or r.get("prof") or "").split()))
    cities = tuple(sorted((r.get("cities") or r.get("city") or "").casefold().split("|")))
    metro = tuple(sorted(m.strip() for m in (r.get("metro") or "").casefold().split(",")))
    terms = (roles,cities,metro,r.get("sal_min"),r.get("sal_max") or r.get("sal_min"),
             r.get("unit"),r.get("schedule"),r.get("noexp"))
    return fingerprint(r["text"],terms)


def history(con, end):
    """One group per 30 days from first publication, ordered newest group first.

    Return the original date for reporting and the newest row for availability.
    Include older anchors even if the caller only needs a recent reporting period.
    """
    latest = {}
    groups = []
    for row in con.execute("""SELECT v.*,p.text,p.closed FROM vac v JOIN posts p USING(message_id)
            WHERE v.date<? AND coalesce(v.kind,'vacancy')='vacancy'
            ORDER BY v.date,v.message_id""",(end,)):
        k = key(row)
        group = latest.get(k)
        if group is None or row["date"]-group[0] >= WINDOW:
            group = [row["date"],row,1]
            latest[k] = group
            groups.append(group)
        else:
            group[1] = row
            group[2] += 1
    return reversed(groups)


def stored(con, mid):
    return con.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id) WHERE message_id=?",
                       (mid,)).fetchone()


def replace_queued(con, table, owner, row):
    """Replace older queued copies without affecting other employers or users."""
    column = {"sub_queue":"user_id","grad_queue":"pass_id"}[table]
    mid = row["message_id"]
    k = key(row)
    old = con.execute(f"""SELECT v.*,p.text FROM {table} q JOIN vac v USING(message_id)
        JOIN posts p USING(message_id) WHERE q.{column}=? AND v.message_id!=?
        AND v.date BETWEEN ? AND ?""",(owner,mid,row["date"]-WINDOW+1,row["date"]+WINDOW-1))
    copies = [r for r in old if key(r)==k]
    if any((r["date"],r["message_id"]) > (row["date"],mid) for r in copies):
        return False
    con.executemany(f"DELETE FROM {table} WHERE {column}=? AND message_id=?",
                    [(owner,r["message_id"]) for r in copies])
    return True
