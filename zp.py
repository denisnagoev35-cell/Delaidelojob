"""Зарплатные вилки калькулятора — по живым вакансиям канала.

Калькулятор: отдельные группы опыта, 30/60/90 дней. Индекс сохраняет прежнюю
методику за 30 дней. При ZP_MODE=off используются прежние данные из texts.py.
ZP_MODE: on — всем; test (по умолчанию) — живые цифры видят только админы; off — выключено.
Админу: /zp — таблица по всем профессиям.
"""
import os
import reposts as RP
import publication_rates as PR
import re, time

MODE = os.environ.get("ZP_MODE", "test").strip().lower()
DAYS = 30
MIN = int(os.environ.get("ZP_MIN", "5"))
UNIT_TXT = {"shift": "за смену", "hour": "в час", "month": "в месяц"}
STEP = {"shift": 500, "hour": 10, "month": 5000}
# хвост, который не вытащить из ставки: проценты и чаевые
EXTRA = {"kalyan": " + % и чаевые", "bar": " + % и чаевые", "barista": " + чаевые", "waiter": " + % и чаевые",
         "cook": "", "hostess": " + чаевые", "staff": ""}

# вакансии начального уровня: для опытных их не берём, для новичков — берём
ENTRY_RE = re.compile(r"помощник|стаж[её]р|стажировк|ученик|без опыта|обучим с нуля|научим с нуля|#пкм|\bпкм\b", re.I)

B = None


def init(bot_module):
    global B
    B = bot_module


def live_for(uid):
    return MODE == "on" or (MODE == "test" and uid in B.ADMIN_IDS)


def _value(r):
    lo, hi = r["sal_min"], r["sal_max"]
    if lo and hi: return (lo + hi) / 2
    return lo or hi


def _q(xs, p):
    xs = sorted(xs); k = (len(xs) - 1) * p; f = int(k); c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _round(v, unit):
    s = STEP[unit]; return int(round(v / s) * s)


def is_entry(r):
    if "offer_text" in r.keys():
        return bool(r["noexp"]) or bool(ENTRY_RE.search(r["title"] or ""))
    head = (r["title"] if "title" in r.keys() and r["title"] else "") + "\n" + "\n".join((r["text"] or "").splitlines()[:3])
    return bool(r["noexp"]) or bool(ENTRY_RE.search(head))


def rows(con, prof, region=None, noexp=None, days=DAYS, level=None):
    """level: None — все; 'entry' — начальный уровень (помощник, стажёр, без опыта); 'senior' — без них."""
    since = 0 if days is None else int(time.time()) - days * 86400
    out, seen = [], set()
    source = (dict(row,date=first) for first,row,_ in RP.history(con,int(time.time())+1)
              if first>=since)
    for r in PR.fixed_rates(source,prof):
        cities = B.PB.row_cities(r)
        if region == "msk" and B.PB.MOSCOW not in cities: continue
        if region == "mo" and not [c for c in cities if c != B.PB.MOSCOW]: continue
        if noexp and not r["noexp"]: continue
        if level == "entry" and not is_entry(r): continue
        if level == "senior" and is_entry(r): continue
        key = (r["message_id"],r["unit"],r["sal_min"],r["sal_max"])
        if key in seen: continue
        seen.add(key); out.append(r)
    return out


# какую часть ставок показываем по опыту: доли от 0 (самая низкая) до 1 (самая высокая)
QUANT = {"none": (0.10, 0.50), "lt1": (0.25, 0.50), "1to3": (0.25, 0.75), "gt3": (0.50, 0.85)}
ORDER = ["none", "lt1", "1to3", "gt3"]


def calc(rs, qs=(0.25, 0.75)):
    """→ (unit, lo, hi, n) по самой частой единице или None."""
    by = {}
    for r in rs:
        v = _value(r)
        if v: by.setdefault(r["unit"], []).append(v)
    if not by: return None
    unit = max(by, key=lambda u: len(by[u])); xs = by[unit]
    if len(xs) < MIN: return None
    return unit, _round(_q(xs, qs[0]), unit), _round(_q(xs, qs[1]), unit), len(xs)


def money(v): return f"{v:,}".replace(",", " ")


def fmt(prof, res):
    unit, lo, hi, n = res
    s = f"{money(lo)}–{money(hi)} ₽" if lo != hi else f"≈{money(lo)} ₽"
    return f"{s} {UNIT_TXT[unit]}{EXTRA.get(prof, '')}"


def _index_sample(con, prof, region, exp):
    """→ (res, region, level) для одной ступени опыта, без поправок."""
    q = QUANT.get(exp, (0.25, 0.75))
    if exp == "none":     # вакансии начального уровня (помощник, стажёр, без опыта), иначе нижняя часть всех
        tries = [(region, "entry", (0.25, 0.75)), (None, "entry", (0.25, 0.75)), (region, None, q), (None, None, q)]
    elif exp in ("1to3", "gt3"):   # опытным — без вакансий помощников и стажёров
        tries = [(region, "senior", q), (None, "senior", q), (region, None, q), (None, None, q)]
    else:
        tries = [(region, None, q), (None, None, q)]
    for reg, level, qs in tries:
        res = calc(rows(con, prof, reg, level=level), qs)
        if res: return res, reg, level
    return None


def _index_tier(con, prof, region, exp):
    """Ступень опыта с поправкой: не ниже предыдущей ступени (опытный не получает меньше новичка)."""
    t = _index_sample(con, prof, region, exp)
    if not t or exp not in ORDER: return t
    (unit, lo, hi, n), reg, level = t
    i = ORDER.index(exp)
    if i > 0:
        prev = _index_tier(con, prof, region, ORDER[i - 1])
        if prev and prev[0][0] == unit:
            lo, hi = max(lo, prev[0][1]), max(hi, prev[0][2])
    return (unit, lo, hi, n), reg, level


WINDOWS = (30, 60, 90)
HELPER = re.compile(r"\b(?:помощник\w*|стаж[её]р\w*|ученик\w*|пкм|барб[эе]к\w*|хелпер\w*|раннер\w*)\b", re.I)
LEAD = re.compile(r"\b(?:старш(?:ий|ая|его|ей)|шеф[ -]повар\w*|су[ -]шеф\w*|бар[ -]менеджер\w*|шеф[ -]бариста)\b", re.I)
JUNIOR = re.compile(r"\b(?:младш(?:ий|ая|его|ей)|джуниор|junior)\b", re.I)
NOTES = {
    "none": "Уточни, сколько платят во время обучения и когда пересматривают ставку.",
    "lt1": "Спроси, когда можно выйти в самостоятельную смену и как изменится оплата.",
    "1to3": "Сравни фиксированную ставку и продолжительность смены. Отдельно уточни доплаты.",
    "gt3": "Уточни, входит ли в ставку руководство сменой и обучение новичков.",
}


def experience_group(r):
    """Classify the role's own terms. Missing experience is not zero."""
    if r["prof"] == "staff":
        return "all"
    text = r.get("offer_text", r.get("text") or "")
    title = r.get("title") or ""
    if "offer_text" not in r:
        title += " " + next((line for line in text.splitlines() if line.strip() and
                             not line.lstrip().startswith("#")), "")
    noexp, months = r.get("noexp"), r.get("min_exp_months")
    if months is None and not noexp:
        flag, months = B.PB.parse_experience(title + "\n" + text)
        if flag is not None:
            noexp = flag
    if HELPER.search(title):
        return "none"
    if LEAD.search(title):
        return "gt3"
    if noexp or months == 0:
        return "none"
    if months is None:
        duration = re.search(r"\bопыт(?:а|ом)?(?: работы)?\s*[:—–-]?\s*(\d+)\s*(мес\w*|год\w*|лет)\b(?!\s+(?:желател|приветств|будет плюсом))", text, re.I)
        if duration:
            months = int(duration[1]) * (1 if duration[2].lower().startswith("мес") else 12)
    if months is not None:
        return "lt1" if months < 12 else ("1to3" if months < 36 else "gt3")
    if noexp is None and re.search(r"готовы обучить|обучим на месте|готовы обучать новичков", text, re.I):
        return "none"
    if JUNIOR.search(title) or re.search(r"опыт[а-я]* (?:работы )?до (?:1 )?года\b", text, re.I):
        return "lt1"
    return None


def samples(con, prof, now):
    # RP.history groups reposts in 30-day blocks. Deduplicate across blocks too.
    seen = set()
    posts = []
    for first, post, _ in RP.history(con, now + 1):
        if first < now - WINDOWS[-1] * 86400:
            continue
        key = RP.key(post)
        if key not in seen:
            seen.add(key)
            posts.append(dict(post, date=first))
    return [(experience_group(r), r) for r in PR.fixed_rates(posts, prof, salary_groups=True) if _value(r)]


def estimate(pool, prof, region, exp, now, *, overall=False):
    group = "all" if prof == "staff" else exp
    for reg in ([region, None] if region else [None]):
        by_unit = {}
        for level, r in pool:
            if not overall and level != group:
                continue
            cities = B.PB.row_cities(r)
            if reg == "msk" and B.PB.MOSCOW not in cities:
                continue
            if reg == "mo" and not any(c in B.PB.CITIES for c in cities):
                continue
            by_unit.setdefault(r["unit"], []).append(r)
        for days in WINDOWS:
            options = []
            for unit, records in by_unit.items():
                eligible = [r for r in records if r["date"] >= now - days * 86400]
                # One observation per publication per role, level and unit.
                unique = {r["message_id"]: r for r in eligible}
                if len(unique) >= MIN:
                    options.append((unit, list(unique.values())))
            if options:
                unit, chosen = max(options, key=lambda pair: len(pair[1]))
                values = [_value(r) for r in chosen]
                lo, hi = (round(_q(values, q)) for q in (.25, .75))
                return (unit, lo, hi, len(values)), reg, days, chosen
    return None


def tier(con, prof, region, exp):
    now = int(time.time())
    return estimate(samples(con, prof, now), prof, region, exp, now)


def example_rates(pool, prof, region, exp, now, *, overall=False):
    """Actual offers only. Never infer a salary range from a small sample."""
    group = "all" if prof == "staff" else exp
    matches = sorted((r for level, r in pool if overall or level == group),
                     key=lambda r: (r["date"], r["message_id"]), reverse=True)
    for reg in ([region, None] if region else [None]):
        rates, seen = [], set()
        for r in matches:
            cities = B.PB.row_cities(r)
            if reg == "msk" and B.PB.MOSCOW not in cities:
                continue
            if reg == "mo" and not any(c in B.PB.CITIES for c in cities):
                continue
            if r["date"] < now - 90 * 86400 or r["message_id"] in seen:
                continue
            seen.add(r["message_id"])
            rate = B.PB.salary_str(r)
            if rate not in rates:
                rates.append(rate)
            if len(rates) == 3:
                break
        if rates:
            return dict(examples=rates, days=90, region=reg)
    return None


def rate_cell(t):
    (unit, lo, hi, n), reg, days, _ = t
    return dict(sum=_cell(lo, hi) + " ₽", unit=UNIT_TXT[unit], n=n, days=days, region=reg)


def offer_context(pool, prof, region, exp, now, *, overall=False):
    t = estimate(pool, prof, region, exp, now, overall=overall)
    if t:
        return rate_cell(t)
    return example_rates(pool, prof, region, exp, now, overall=overall)


def grouped_context(pool, prof, region, now):
    """Do not present reversed ranges from different samples as career progression."""
    levels = ["none"] if prof == "staff" else ORDER
    result, ranges = {}, {}
    for exp in levels:
        t = estimate(pool, prof, region, exp, now)
        if t:
            ranges[exp] = t[0]
            result[exp] = rate_cell(t)
        else:
            result[exp] = example_rates(pool, prof, region, exp, now)
    conflicts = set()
    for i, exp in enumerate(levels):
        if exp not in ranges:
            continue
        unit, lo, hi, _ = ranges[exp]
        for prev in levels[:i]:
            if prev in ranges:
                other, low, high, _ = ranges[prev]
                if unit == other and (lo < low or hi < high):
                    conflicts.update((prev, exp))
    for exp in conflicts:
        result[exp] = example_rates(pool, prof, region, exp, now)
    return result


def pick(con, prof, region, exp):
    if prof not in EXTRA:
        return None
    now = int(time.time())
    pool = samples(con, prof, now)
    data = grouped_context(pool, prof, region, now).get("none" if prof == "staff" else exp)
    general = not data
    if general:
        data = offer_context(pool, prof, region, exp, now, overall=True)
    if not data:
        return "Пока мало данных", "За 90 дней не нашли ставок по профессии."
    where = {"msk": "Москва", "mo": "Подмосковье"}.get(data["region"], "Москва и МО")
    source = f"{where} · за {data['days']} дней"
    if "examples" in data:
        label = "Примеры по профессии без разбивки по опыту" if general else "Ставки из отдельных вакансий"
        value = label + " · " + " / ".join(data["examples"])
    else:
        value = ("По профессии без разбивки по опыту · " if general else "") + data["sum"] + " " + data["unit"]
        source += f" · вакансий: {data['n']}"
    if general:
        source += ". Условия зависят от опыта, графика и доплат."
    elif "examples" in data:
        source += ". Сравни длительность смены и доплаты."
    return value, source


def short(res):
    unit, lo, hi, n = res
    u = {"shift": "/смена", "hour": "/час", "month": "/мес"}[unit]
    return (f"{money(lo)}–{money(hi)}" if lo != hi else money(lo)) + f" ₽{u}"


def table(con):
    lines = ["💰 <b>Зарплаты по вакансиям канала</b> (30 дней, середина ставок)",
             f"Режим: {MODE} · порог: {MIN} вакансий", ""]
    for k, p in B.T.PROFESSIONS.items():
        if k not in EXTRA: continue
        parts = []
        for reg, title in ((None, "всё"), ("msk", "Мск"), ("mo", "МО")):
            res = calc(rows(con, k, reg))
            n = len(rows(con, k, reg))
            parts.append(f"{title}: {short(res)} ({res[3]})" if res else f"{title}: мало ({n})")
        tiers = []
        now = int(time.time())
        pool = samples(con, k, now)
        for e in ORDER:
            t = estimate(pool, k, None, e, now)
            tiers.append(f"{short(t[0])} ({t[2]} дн.)" if t else "—")
        parts.append("опыт: " + " / ".join(tiers) + " (без опыта / до года / 1–3 / 3+)")
        lines.append(f"<b>{p['name']}</b>")
        lines.append("   " + " · ".join(parts))
    return "\n".join(lines)


# ---------- «Индекс зарплат HoReCa» (/zp_post) ----------
INDEX_PROFS = [("kalyan", "Кальянщик", "кальянщикам", "кальянщиков"), ("bar", "Бармен", "барменам", "барменов"),
               ("waiter", "Официант", "официантам", "официантов"), ("cook", "Повар", "поварам", "поваров"),
               ("hostess", "Хостес/админ", "хостес и администраторам", "хостес и администраторов"), ("barista", "Бариста", "бариста", "бариста"),
               ("staff", "Хозперсонал", "хозперсоналу", "хозперсонала")]
UNIT_HEAD = {"shift": "₽ за смену", "hour": "₽ за час", "month": "₽ в месяц"}


def _cell(lo, hi):
    return f"{money(lo)}–{money(hi)}" if lo != hi else f"≈ {money(lo)}"


def index_data(con, region=None):
    """Строки индекса: профессия, единица, вилки до года / 1–3 / 3+; профессии без данных — пропускаем."""
    out, ids = [], set()
    for k, name, dat, gen in INDEX_PROFS:
        ts = [_index_tier(con, k, region, e) for e in ("lt1", "1to3", "gt3")]
        if not all(ts):
            continue
        units = {t[0][0] for t in ts}
        if len(units) != 1:
            continue
        unit = units.pop()
        for reg, level in {(t[1],t[2]) for t in ts}:
            ids.update(r["message_id"] for r in rows(con,k,reg,level=level) if r["unit"]==unit)
        out.append({"prof": k, "name": name, "dat": dat, "gen": gen, "unit": unit,
                    "t": [(t[0][1], t[0][2]) for t in ts], "cells": [_cell(t[0][1], t[0][2]) for t in ts]})
    return out, len(ids)


def index_facts(rows_, prev=None):
    """2–3 вывода по цифрам (без нейросети) + динамика к прошлому месяцу."""
    sh = [r for r in rows_ if r["unit"] == "shift"]
    out = []
    if sh:
        top = max(sh, key=lambda r: r["t"][2][1])
        out.append(f"Больше всего платят опытным: {top['dat']} 3+ года — до {money(top['t'][2][1])} ₽ за смену")
        st = max(sh, key=lambda r: r["t"][0][0])
        if st is not top:
            out.append(f"Самый высокий старт — {st['dat']}: от {money(st['t'][0][0])} ₽ за смену в первый год")
        rest = [r for r in sh if r is not top and r is not st]
        nar = min(rest, key=lambda r: r["t"][2][1] - r["t"][0][0]) if rest else None
        if nar:
            out.append(f"Меньше всего разброс у {nar['gen']}: {money(nar['t'][0][0])}–{money(nar['t'][2][1])} ₽")
    if prev:
        for r in rows_:
            p = prev.get(r["prof"])
            if not p or p.get("unit") != r["unit"]:
                continue
            mid, pmid = sum(r["t"][1]) / 2, sum(p["t"][1]) / 2
            dlt = _round(mid - pmid, r["unit"])
            if abs(dlt) >= STEP[r["unit"]]:
                out.append(f"{r['name']} (1–3 года): {'+' if dlt > 0 else '−'}{money(abs(dlt))} ₽ к прошлому месяцу")
    return out


def why(con, prof, exp="1to3", region=None):
    """Какие вакансии попали в ступень: № поста, ставка, единица, «новичок?» — для проверки цифр (/zp_why)."""
    t = tier(con, prof, region, exp)
    if not t:
        return "Данных нет."
    res, reg, days, rs = t
    vals = sorted(((_value(r), r) for r in rs if _value(r) and r["unit"] == res[0]), key=lambda x: x[0])
    head = (f"{prof} · {exp} · {days} дн. · {reg or 'Москва и МО'}: "
            f"{money(res[1])}–{money(res[2])} ({UNIT_TXT[res[0]]}), {res[3]} вакансий")
    return head + "\n" + "\n".join(f"№{r['message_id']} — {money(int(v))} ₽" + (" · новичок" if is_entry(r) else "")
                                    for v, r in vals[:40])


# ---------- выгрузка для сайта /zarplata/ ----------
# Тот же расчёт, что в боте, — в файл, который отдаёт веб-сервер (24delaidelo.ru/api/zp.json).
# Сайт берёт цифры оттуда; файла нет — показывает вшитые.
EXPORT_PATH = os.environ.get("ZP_EXPORT", "/opt/ddbot/data/pub/zp.json")
EXPORT_EVERY = 6 * 3600


def public_jobs(con, now):
    """Only public post IDs, known cities, roles and formatted pay. No free text."""
    allowed = set(B.PB.CITIES) | {B.PB.MOSCOW}
    seen, jobs = set(), []
    for _, post, _ in RP.history(con, now + 1):
        key = RP.key(post)
        if key in seen:
            continue
        seen.add(key)
        mid = post["message_id"]
        if post["closed"] != 0 or mid <= 0 or post["date"] < now - 14 * 86400:
            continue
        for r in PR.fixed_rates([post], None):
            cities = sorted(allowed.intersection(B.PB.row_cities(r)))
            if cities and r["prof"] in EXTRA:
                jobs.append(dict(id=mid, date=post["date"], prof=r["prof"],
                                 cities=cities, pay=B.PB.salary_str(r)))
    return sorted(jobs, key=lambda j: (j["date"], j["id"]), reverse=True)


def comparison(records, cutoff):
    """Compare medians only when the leading unit matches in both periods."""
    periods = [[], []]
    for r in records:
        periods[int(r["date"] < cutoff)].append(r)
    samples = [calc(period) for period in periods]
    if not all(samples) or samples[0][0] != samples[1][0]:
        return None
    unit = samples[0][0]
    result = {"unit": UNIT_TXT[unit]}
    for name, period in zip(("current", "previous"), periods):
        values = [_value(r) for r in period if r["unit"] == unit and _value(r)]
        result[name] = dict(median=round(_q(values, .5)), n=len(values))
    return result


def export_data(con):
    out, examples, overall = {}, {}, {}
    now = int(time.time())
    for prof in EXTRA:
        pool = samples(con, prof, now)
        reference = offer_context(pool, prof, None, None, now, overall=True)
        if reference:
            overall[prof] = reference
        for exp, data in grouped_context(pool, prof, None, now).items():
            if data:
                section = examples if "examples" in data else out
                section.setdefault(prof, {})[exp] = data
    ids = {prof: {r["message_id"] for r in rows(con, prof)} for prof in EXTRA}
    n_all = len(set().union(*ids.values()))
    trends = {}
    for prof in EXTRA:
        trend = comparison(rows(con, prof, days=2 * DAYS), now - DAYS * 86400)
        if trend:
            trends[prof] = trend
    return {"updated": now, "days": DAYS, "vacancies": n_all, "profs": out,
            "examples": examples, "overall": overall,
            "experience_version": 2, "minimum": MIN, "jobs": public_jobs(con, now), "trends": trends,
            "counts": {prof: len(posts) for prof, posts in ids.items()}}


def export(con, path=None):
    """Пишем атомарно (через .tmp), права 644 — чтобы веб-сервер мог прочитать."""
    import json, tempfile
    path = path or EXPORT_PATH
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o755, exist_ok=True)
    data = export_data(con)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return data


def export_tick(con):
    if MODE != "on":
        return
    r = con.execute("SELECT value FROM state WHERE key='zp_export'").fetchone()
    if r and time.time() - float(r[0]) < EXPORT_EVERY and os.path.exists(EXPORT_PATH):
        return
    export(con)
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES('zp_export', ?)", (str(time.time()),))
    con.commit()


# ---------- публикация на GitHub Pages (репозиторий данных, отдельный от сайта и бота) ----------
# GH_ZP_REPO=owner/repo, GH_ZP_TOKEN — fine-grained token только к этому репозиторию (Contents: RW).
# Раз в сутки кладём zp.json в корень; сайт /zarplata/ читает https://<owner>.github.io/<repo>/zp.json.
GH_REPO = os.environ.get("GH_ZP_REPO", "").strip()
GH_TOKEN = os.environ.get("GH_ZP_TOKEN", "").strip()
GH_EVERY = 24 * 3600


def _gh(method, path, body=None):
    import json, urllib.request
    req = urllib.request.Request(f"https://api.github.com{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ddbot-zp"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def gh_push(data):
    """PUT zp.json в репозиторий данных. → True, если записали."""
    import json, base64
    if not (GH_REPO and GH_TOKEN):
        return False
    path = f"/repos/{GH_REPO}/contents/zp.json"
    st, cur = _gh("GET", path)
    body = {"message": "zp.json: зарплаты по вакансиям канала",
            "content": base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).decode()}
    if st == 200 and cur.get("sha"):
        body["sha"] = cur["sha"]
    st, _ = _gh("PUT", path, body)
    if st not in (200, 201):
        raise RuntimeError(f"GitHub PUT zp.json: HTTP {st}")
    return True


def gh_tick(con):
    if MODE != "on" or not (GH_REPO and GH_TOKEN):
        return
    r = con.execute("SELECT value FROM state WHERE key='zp_gh'").fetchone()
    if r and time.time() - float(r[0]) < GH_EVERY:
        return
    # отметку ставим до отправки: при ошибке повторим через сутки, а не каждые 25 с
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES('zp_gh', ?)", (str(time.time()),))
    con.commit()
    gh_push(export_data(con))
