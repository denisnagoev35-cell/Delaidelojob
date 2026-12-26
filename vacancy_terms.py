"""Conservative source-backed terms for a single opening."""
import re

RATE = r"(\d{2,6})\s*(?:₽|руб\.?|р\.?)\s*(?:/|за )\s*(час|ч|смену|месяц)"
SEP = r"\s*[-–—:]\s*(?:(?:оплата|ставка) )?"
NEW = r"(?:для кандидатов )?без опыта(?: работы)?"
EXPERIENCED = r"(?:для кандидатов )?с опытом(?: работы)?( от (?:\d+|одного) (?:года|лет|месяцев))?"
STAGE = r"(?:на (?:период|время) (?:обучения|стажировки)|после (?:успешного прохождения |успешной )?(?:аттестации|обучения|стажировки))"
UNIT = {"ч":"час", "час":"час", "смену":"смену", "месяц":"мес"}


def tiers(lines):
    found = []
    for line in lines:
        pair = re.fullmatch(NEW + SEP + RATE + " (" + STAGE + r")[,;] (" + STAGE + ")" + SEP + RATE, line, re.I)
        if pair:
            a,u,first,second,b,v = pair.groups()
            found.extend([(a,u,"без опыта, "+first), (b,v,second)])
            continue
        m = re.fullmatch("(" + NEW + "|" + EXPERIENCED + "|" + STAGE + ")" + SEP + RATE, line, re.I)
        if m:
            label,_,a,u = m.groups()
            label = re.sub(r"^для кандидатов ", "", label.lower()).replace(" опыта работы", " опыта")
            found.append((a,u,label))
    return list(dict.fromkeys((int(a),UNIT[u.lower()],label) for a,u,label in found))


def _label(text):
    text = re.sub(r"^(?:для )?(?:кандидатов |сотрудников )?", "", text.casefold())
    text = re.sub(r"^новичк(?:ов|ам|и)$", "без опыта", text)
    if re.fullmatch(r"опытн(?:ых|ым|ые)(?: (?:кандидат|сотрудник|специалист|работник)(?:ов|ам|и))?", text):
        return "с опытом"
    text = text.replace("опытом работы", "опытом").replace("опыта работы", "опыта")
    text = re.sub(r"от (?:(?:одного|1) )?года$", "от года", text)
    return re.sub(r"после (?:успешного прохождения |успешной )аттестации", "после аттестации", text)


def _qualifiers(text):
    """Match the audience and pay stage together, preserving any extra terms."""
    text = " ".join(text.split())
    parts = re.split(rf"\b({STAGE})\b", text, flags=re.I)
    return frozenset(_label(part.strip(" ,")) for part in parts if part.strip(" ,"))


def _rate_echo(value, covered):
    # Compare one whole clause against a single rate. Do not mix qualifiers
    # across tiers, or drop extra amounts, premiums or shift conditions.
    value = re.sub(r"^(?:оплата|ставка)\s*:?\s*", "", value, flags=re.I)
    rates = list(re.finditer(r"(?<![\d.,])" + RATE + r"\b", value, re.I))
    if len(rates) != 1:
        return False
    rate = rates[0]
    parts = (value[:rate.start()], value[rate.end():])
    qualifiers = frozenset().union(*(_qualifiers(x.strip(" –—-:")) for x in parts))
    return (int(rate[1]), UNIT[rate[2].lower()], qualifiers) in covered


def _without_echo(text, covered, medical):
    """Remove only complete restatements. Keep unknown qualifiers and other benefits."""
    pieces = re.split(r"([;,]\s+)", text)
    kept = []
    for i in range(0, len(pieces), 2):
        part = pieces[i].strip(" .")
        if medical and re.fullmatch(
                r"(?:полная )?(?:оплата|компенсация|возмещение) (?:всех )?"
                r"(?:(?:расходов|затрат) на |стоимости )?(?:оформлени[ея] )?"
                r"(?:мед\.?\s*книжки|медицинской книжки)", part, re.I):
            continue
        value = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", part)
        if covered and _rate_echo(value, covered):
            continue
        if kept:
            kept.append(pieces[i-1])
        kept.append(pieces[i])
    return "".join(kept).strip()


_SHIFT = r"\d{1,2}/\d{1,2}"
_OPTIONS = rf"{_SHIFT}(?:(?:\s*[,;]\s*|\s+или\s+){_SHIFT})+"
_CHOICE = r"на (?:выбор|ваше усмотрение|усмотрение сотрудника)"
_FREE = re.compile(r"(?:возможность )?бесплатно пользоваться услугами (.+)", re.I)


def _choice(role, lines):
    # Only an explicit offer to the applicant, never an employer's discretion.
    matches = set()
    for line in lines:
        match = re.fullmatch(rf"(?:график(?: работы)?\s*[:–—-]?\s*)?({_OPTIONS})"
                             rf"\s*[,;–—-]?\s*{_CHOICE}", line, re.I)
        if match:
            matches.add(tuple(dict.fromkeys(re.findall(_SHIFT, match[1]))))
    if len(matches) != 1:
        return
    options = matches.pop()
    schedule = str(role.get("schedule") or "").strip()
    if len(options) < 2:
        return
    if schedule and (not re.fullmatch(rf"(?:{_OPTIONS}|{_SHIFT})(?:\s*[,;–—-]?\s*{_CHOICE})?", schedule, re.I)
                     or not set(re.findall(_SHIFT, schedule)).issubset(options)):
        return
    role["schedule"] = ", ".join(options[:-1]) + " или " + options[-1] + " — на выбор"


def _polish(items):
    result = []
    for item in items:
        if not isinstance(item, str):
            continue
        if re.fullmatch(r"стабильн(?:ая (?:заработная плата|зарплата|зп)|ый доход)", item.strip(" .;!"), re.I):
            continue
        free = _FREE.fullmatch(item)
        if free:
            item = "Бесплатное пользование услугами " + free[1]
        if item not in result:
            result.append(item)
    return result


def apply(g, lines):
    for obj, key in [(g, "perks"), (g, "highlight")] + [(r, "details") for r in g["positions"]]:
        if isinstance(obj, dict) and isinstance(obj.get(key), list):
            obj[key] = _polish(obj[key])
    if len(g["positions"]) != 1 or not isinstance(g["positions"][0], dict):
        return
    p = g["positions"][0]
    _choice(p, lines)
    g.pop("_tiers", None)
    g.pop("_training", None)
    rows = tiers(lines)
    amounts = {a for a,_,_ in rows}
    pay = str(p.get("pay") or "").strip()
    if (2 <= len(amounts) <= len(rows) <= 4 and len({u for _,u,_ in rows}) == 1
            and len({s for _,_,s in rows}) == len(rows)):
        unit = rows[0][1]
        suffix = {"час":r"час|ч", "смену":"смену", "мес":r"месяц|мес"}[unit]
        part = rf"\d[\d ]*\s*₽?\s*(?:(?:/|за |в )\s*(?:{suffix}))?"
        if not pay or (re.fullmatch(rf"{part}(?:\s*[-–—]\s*{part})?", pay, re.I)
                       and set(map(int,re.findall(r"\d+",pay.replace(" ","")))) <= amounts):
            p["pay"] = f"{min(amounts):,}–{max(amounts):,} ₽/{unit}".replace(",", " ")
        g["_tiers"] = [f"{a:,} ₽/{u}".replace(",", " ") + " — " + s for a,u,s in rows]
        originals = {s.casefold() for s in lines if tiers([s])}
        originals.update(s.casefold() for s in g["_tiers"])
        for obj,key in ((p,"details"), (g,"perks")):
            if isinstance(obj.get(key),list):
                obj[key] = [x for x in obj[key] if not isinstance(x,str) or
                            x.strip(" .").casefold() not in originals]

    medical = False
    for line in lines:
        if re.fullmatch(r"при отсутствии медицинской книжки компания компенсирует полную стоимость е[её] оформления, "
                        r"включая прохождение медицинского осмотра и получение необходимых прививок", line, re.I):
            g["_conditions"].append("✅ Если нет медкнижки, полностью компенсируют оформление, включая медосмотр и необходимые прививки.")
            medical = True
            break
    if medical or g.get("_tiers"):
        covered = set()
        if g.get("_tiers"):
            for amount, unit, label in rows:
                for part in ["", label] + label.split(", "):
                    qualifiers = _qualifiers(part)
                    covered.add((amount, unit, qualifiers))
                    # A general audience label is redundant when the visible
                    # tier already specifies its minimum experience.
                    if any(q.startswith("с опытом от ") for q in qualifiers):
                        covered.add((amount, unit, frozenset({"с опытом"})))
        for obj, key in ((p, "details"), (g, "perks"), (g, "highlight")):
            if isinstance(obj.get(key), list):
                obj[key] = [clean for item in obj[key] if isinstance(item, str)
                            if (clean := _without_echo(item, covered, medical))]
    perks = g.get("perks")
    if not isinstance(perks,list):
        return
    training = []
    retained = []
    rest = []
    for x in perks:
        if not isinstance(x,str):
            continue
        if (re.match(r"(?:полная |частичная )?компенсаци", x, re.I) and len(x)<=160
                and x.strip(" .").casefold() in {line.casefold() for line in lines}
                and not re.search(r"@|https?:|\d{7}",x)):
            note = "✅ " + x.strip(" .")
            if note not in g["_conditions"]:
                g["_conditions"].append(note)
            continue
        retained.append(x)
        m = re.fullmatch(r"обучение (.{1,120})",x.strip(" ."),re.I)
        if m and not re.search(r"\d|₽|…|\.\.\.|[;]",x):
            item = re.sub(r"по технологическим картам", "по ТТК", m[1], flags=re.I)
            item = re.sub(r"профессиональным кофейным оборудованием","кофейным оборудованием",item,flags=re.I)
            if item.casefold() not in {s.casefold() for s in training}:
                training.append(item)
        else:
            rest.append(x)
    if len(training)<2:
        g["perks"] = retained
    else:
        g["perks"] = rest
        g["_training"] = "Обучение " + ", ".join(training)
