"""Read-only pay and date projections for the weekly list and salary statistics."""
import datetime as dt
import json
import re
import podbor as PB

ONE_OFF = re.compile(r"\b(?:разов\w*|одноразов\w*)\s+(?:смен|выход|работ)|\bподмен[ауы]\b", re.I)
NUM_DATE = re.compile(r"(?<![\d.])(\d{1,2}(?:\s*[,–-]\s*\d{1,2})*)\.(0?[1-9]|1[012])(?:\.(20\d\d|\d\d))?(?!\d)")
MSK = dt.timezone(dt.timedelta(hours=3))


def shift_label(text, stamp, now):
    """Empty for regular work, None for past or unconfirmed one-offs."""
    if not ONE_OFF.search(text):
        return ""
    anchor = dt.datetime.fromtimestamp(stamp, MSK).date()
    today = dt.datetime.fromtimestamp(now, MSK).date()
    dates = set()
    for line in text.splitlines():
        if not (ONE_OFF.search(line) or "⏰" in line or "⭐" in line):
            continue
        line = line.replace("—", "–")
        for pattern in (PB.SHIFT_DATE, NUM_DATE):
            for m in pattern.finditer(line):
                month = PB.MONTHS[m[2].lower()] if pattern is PB.SHIFT_DATE else int(m[2])
                years = [2000+int(m[3])%100] if m[3] else range(anchor.year-1,anchor.year+2)
                for d in re.findall(r"\d+",m[1]):
                    options = []
                    for y in years:
                        try:
                            options.append(dt.date(y,month,int(d)))
                        except ValueError:
                            continue
                    if options:
                        dates.add(min(options,key=lambda x:abs((x-anchor).days)))
    future = sorted(d for d in dates if d >= today)
    return "разовая смена " + ", ".join(d.strftime("%d.%m") for d in future) if future else None


def rates(row, prof=None):
    """Never assign a pooled amount to several roles or change the cached parser output."""
    text = row["text"] or ""
    offers = PB.structured_offers(text)
    stored = PB.row_profs(row)
    if prof and prof not in stored and not any(o["prof"] == prof for o in offers):
        return
    try:
        manual = json.loads(row["manual"] or "{}") if "manual" in row.keys() else {}
    except (ValueError,TypeError):
        manual = {}
    manual_pay = bool(manual.keys() & {"sal_min","sal_max","unit"})
    if not offers:
        # Legacy single-role records without structured headings retain their saved rate.
        if len(stored)!=1 or (not manual_pay and any(
                PB.PAY_DELIM.search(line) and not line.lstrip().startswith(("📍","⏰","•","💰"))
                for line in text.splitlines())):
            return
        offers = [None]
    for o in offers:
        role = o["prof"] if o else stored[0]
        if prof and prof != role:
            continue
        v = dict(row, prof=role, profs=" "+role+" ")
        override = manual_pay and (not o or o["pay_heads"]==1)
        if o:
            if o["salary_conflict"] and not override:
                continue
            v.update({k:o[k] for k in ("title","noexp","bonus_kind","offer_text","shift_hours")})
            if not override:
                v.update({k:o[k] for k in ("sal_min","sal_max","unit")})
            if not manual.keys() & {"city","metro"}:
                if o["cities"]:
                    metro = o["metro"] or (row["metro"] if o["pay_heads"]==1 else None)
                    v.update(city=o["cities"][0],cities="|".join(o["cities"]),metro=metro)
                elif len(PB.location_lines(text))>1:
                    continue
        else:
            v.update(noexp=PB.parse_noexp(text),bonus_kind=None)
        if v["unit"] not in PB.UNIT_TXT or not (v["sal_min"] or v["sal_max"]):
            continue
        pay = o["heading_pay"] if o else ""
        v["rate_header"] = pay
        terms = pay + "\n" + v.get("offer_text",text)
        if v["bonus_kind"] and "tips" in v["bonus_kind"]:
            positive = re.sub(r"\bбез\s+(?:чаев\w*|чая)\b", "", terms, flags=re.I)
            if not PB.TIPS_RE.search(positive):
                v["bonus_kind"] = ",".join(k for k in v["bonus_kind"].split(",") if k!="tips")
        base = re.search(r"\b(?:выход|ставка|фикс|оклад)\s*[:—-]?\s*(\d[\d ]*)\s*₽",pay,re.I)
        if base and not override and v["unit"]=="shift":
            fixed = int(base[1].replace(" ",""))
            if 0 < fixed < (v["sal_min"] or 0):
                v.update(sal_min=fixed,sal_max=fixed)
        v["total_pay"] = not override and not base and bool(
            re.search(r"%\s*(?:от\s+\w+\s*)?\+\s*(?:ставк|оклад)|(?:ставк\w*|оклад)\s*\+\s*%",terms,re.I)
            and re.match(r"от\s+\d",pay,re.I) and "%" not in pay)
        v["hour_variants"] = [] if override else re.findall(
            r"(\d[\d ]*)\s*₽\s*(?:за\s+)?(?:смену\s+)?(\d{1,2})\s*ч\b",pay,re.I)
        v["average_only"] = not override and not base and bool(re.search(
            r"средний доход\s*[:—-]?\s*"+r"\s*".join(str(v["sal_min"]))+r"\s*₽",terms,re.I))
        v["shift_eq"] = PB.shift_equiv(v["sal_min"],v["sal_max"],v["unit"])
        yield PB.apply_confirmed(row, v)


def fixed_rates(source, prof):
    for post in source:
        if ONE_OFF.search(post["text"] or ""):
            continue
        for r in rates(post,prof):
            if not (r["total_pay"] or r["average_only"] or len(r["hour_variants"])>1):
                yield r
