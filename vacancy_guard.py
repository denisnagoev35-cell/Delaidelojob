"""Conservative, source-backed checks for the vacancy editor."""
import datetime as dt
import re


def work_period(src):
    """Only explicit temporary work with a start and an end, not a list of dates."""
    if not re.search(r"(?i)\bподработк", src) or re.search(r"(?i)\bподмен|#ищу_подмену", src):
        return ""
    dates = re.findall(r"(?i)\b(с|по|до)\s+(\d{1,2}\.\d{2}\.20\d{2})(?!\d)", src)
    if len(dates) != 2 or dates[0][0].lower() != "с" or dates[1][0].lower() == "с":
        return ""
    try:
        start, end = [dt.datetime.strptime(d, "%d.%m.%Y") for _, d in dates]
    except ValueError:
        return ""
    if start < end and start.month == end.month and start.year == end.year:
        return f"{start:%d}–{end:%d.%m.%Y}"
    if 0 < (end-start).days <= 90:
        return f"{start:%d.%m.%Y}–{end:%d.%m.%Y}"
    return ""


def prepare(g, src):
    # Read numbered brands before the general hashtag cleaner strips #1.
    name = str(g.get("venue") or "").strip(" «»\"")
    if name.casefold() == "каток" and "«каток»" not in src.casefold():
        g["venue"] = "Каток"
    numbered = re.fullmatch(r"(.{2,40})\s*#\s*(\d{1,3})", name)
    if numbered and name in src:
        g["venue"] = numbered[1].strip() + " №" + numbered[2]
    if name and re.search(r"[а-яёa-z]", name, re.I):
        suffix = re.findall(r'(?i)[«"]'+re.escape(name)+r'\s*#\s*(\d{1,3})[»"]', src)
        if len(set(suffix)) == 1:
            g["venue"] = name + " №" + suffix[0]
    for role in g.get("positions") or []:
        if not isinstance(role, dict):
            continue
        schedule = role.get("schedule")
        if isinstance(schedule, str) and re.search(r"(?i)\b(?:null|none)\b", schedule):
            role["schedule"] = re.sub(r"(?i)\b(?:null|none)\b", "", schedule).strip(" ;,·/—-")
        for field in ("details", "requirements"):
            if isinstance(role.get(field), list):
                role[field] = [s for s in role[field] if not (
                    re.fullmatch(r"(?i)(нет требований|требований нет)[.!]?", str(s).strip())
                    and not re.search(r"(?i)нет требований|требований нет", src))]


def _pay_section(role, section):
    pay = role.get("pay")
    if not isinstance(pay, str):
        return
    # Never guess which register a percentage refers to.
    for rate in set(re.findall(r"(?<![\d.,])\d+(?:[.,]\d+)?%", pay)):
        token = r"(?<![\d.,])" + re.escape(rate)
        found = re.findall(token + r" ((?:от|с) (?:продаж )?(?:определ[её]нных позиций )?"
                           r"(?:кальянной кассы|барной кассы|бара и кухни|кухни|бара|кальянов|выручки))"
                           r"(?=\s*(?:[+;,]|\n|$))", "\n".join(section), re.I)
        if len(set(found)) == 1 and len(re.findall(token, pay)) == 1:
            pay = re.sub(token + r"(?= *\+|$)", lambda m: m[0]+" "+found[0], pay)
    role["pay"] = pay
    monthly = [s for s in section if re.fullmatch(
        r"(?i)доход:\s*\d[\d ]*\s*[–—-]\s*\d[\d ]*\s*₽ в месяц", s)]
    if len(monthly) == 1 and "в месяц" not in pay.lower():
        details = role.get("details") or []
        if not isinstance(details, list):
            return
        # Only an explicit, role-specific range. Keep any other monthly conditions.
        digits = re.sub(r"\D", "", monthly[0])
        if not any("в месяц" in str(v).lower() and re.sub(r"\D", "", str(v)) != digits for v in details):
            role["details"] = [monthly[0]] + [v for v in details if not (
                re.match(r"(?i)^(?:средний )?доход", str(v)) and re.sub(r"\D", "", str(v)) == digits)]


def _clean_details(role, src, g):
    pay = str(role.get("pay") or "")
    schedule = str(role.get("schedule") or "")
    if not isinstance(role.get("details"), list):
        return
    keep = []
    for item in role["details"]:
        if not isinstance(item, str):
            continue
        x = item.strip(" .")
        x = re.sub(r"(?i)^обязанности и условия этой должности: работа в дружном коллективе,\s*", "", x)
        if x == "возможность карьерного роста" and x in (g.get("perks") or []):
            continue
        if re.fullmatch(r"обязанности и условия этой должности: работа в (?:ресторане|дружном коллективе|графике [\d/, ]+)|обязанности официанта|ставка за смену", x, re.I):
            continue
        if x.lower() == "работа по сменам" and schedule:
            continue
        if x.lower() in ("работа с кассой", "работа с кальянной кассой") and not re.search(r"касс", src, re.I):
            continue
        if x.lower() == "обслуживание клиентов" and work_period(src) and not re.search(r"обслужив", src, re.I):
            continue
        if re.fullmatch(r"выплаты (?:по итогам|по результатам|после) смены", x, re.I) and not re.search(
                r"(?i)(?:по итогам|по результатам|после|в конце) (?:каждой )?смены|ежедневн", src):
            continue
        if re.match(r"(?i)^(?:личные чаевые|\d+(?:[.,]\d+)?% от )", x) and x.casefold() in pay.casefold():
            continue
        if x.lower() == "личное то после аттестации" and "после аттестации" in pay.lower():
            continue
        if re.match(r"(?i)средний доход около", x) and "~" in src:
            keep.append(re.sub("(?i)^средний доход", "Доход", x))
            continue
        if re.match(r"средний доход\b", x, re.I) and not re.search(r"средн|в среднем", src, re.I) and re.search(r"\d", x):
            value = re.sub(r"(?i)^средний доход[: ]+", "", x)
            digits = re.sub(r"\D", "", value)
            if digits and "совокупный доход" in pay.lower() and value.casefold() in pay.casefold():
                continue
            basic_pay = re.sub(r"\(?\d{1,2}(?:-часовую смену| часов)\)?", "", pay)
            if digits and (digits == re.sub(r"\D", "", basic_pay) or
                           digits == re.sub(r"\D", "", str(g.get("_usual") or ""))):
                continue
            x = "Доход " + value
        if "выручка" in x.lower() and re.sub(r"\D", "", x) == re.sub(r"\D", "", pay) and "выручка" in pay.lower():
            continue
        x = re.sub(r"(?i)^стажировка (\d)(\d{3})(?: ₽)?$", r"Стажировка — \1 \2 ₽", x)
        keep.append(x)
    role["details"] = keep


def _locations(g, src):
    place = g.get("place")
    if not isinstance(place, str):
        return
    parts = place.split(";")
    for brand, street in re.findall(r'(?im)адрес:\s*((?:фудхолл|гастромаркет) [^,\n]{2,45}),\s*([^,\n]{5,60}),', src):
        hits = [i for i, part in enumerate(parts) if street.casefold() in part.casefold()]
        if len(hits) == 1 and brand.casefold() not in place.casefold() and re.fullmatch(r'[а-яёА-ЯЁ «»"-]+', brand):
            i = hits[0]
            parts[i] = re.sub(re.escape(street), lambda m: brand + ", " + m[0], parts[i], flags=re.I)
    g["place"] = ";".join(parts)


def refine(g, src, lines):
    roles = [p for p in g["positions"] if isinstance(p, dict)]
    if not roles:
        return
    _locations(g, src)
    if len(roles) > 1:
        headings = [str(r.get("title") or "").strip().casefold() for r in roles]
        clean = [s.rstrip(":").casefold() for s in lines]
        if len(set(headings)) == len(roles) and all(clean.count(h) == 1 for h in headings):
            for start, role in [(clean.index(h), r) for h, r in zip(headings, roles)]:
                end = next((i for i in range(start+1, len(lines)) if clean[i] in headings or
                            clean[i].startswith(("общие условия", "для всех", "контакт"))), len(lines))
                section = lines[start+1:end]
                _pay_section(role, section)
                if isinstance(role.get("details"), list):
                    details = []
                    for value in role["details"]:
                        if not isinstance(value, str):
                            continue
                        if re.fullmatch("работа с (?:кальянной )?кассой", value, re.I) and not re.search(
                                r"(?i)работ\w* с (?:кальянной )?кассой|кассов\w* (?:дисциплин|операци)", src):
                            continue
                        details.append(re.sub(r"(?i)^обязанности и условия этой должности:\s*", "", value))
                    role["details"] = details
        return
    role = roles[0]
    _clean_details(role, src, g)
    pay = str(role.get("pay") or "")
    if re.search(r"(?i)\d+\s*[-–]\s*\d+\s*[кk]\b", src):
        def thousands(m):
            if re.search(rf"(?i)\b{m[1]}\s*[-–]\s*{m[2]}\s*[кk]\b", src):
                return f"{m[1]} 000–{m[2]} 000 ₽"
            return m[0]
        pay = re.sub(r"\b(\d{1,2})[–-](\d{1,2}) 000 ₽", thousands, pay)
        role["pay"] = pay
    if re.search(r"(?i)чаевые от \d+\s*[-–]\s*\d+\s*тыс и выше", src):
        pay = re.sub(r"(?i)чаевые от (\d+ 000–\d+ 000 ₽)(?: и выше)?", r"чаевые \1 и выше", pay)
        role["pay"] = pay
    if re.search(r"(?i)\b\d{4}\s+выход\b", src):
        role["pay"] = re.sub(r"^(\d)(\d{3}) выход\b", r"\1 \2 ₽ за выход", pay)
    if re.search(r"(?i)выручка\s*\+\s*%", src):
        pay = re.sub(r"(?i)выручка\s*%", "выручка + %", pay)
        pay = re.sub(r"^(\d)(\d{3}) ₽", r"\1 \2 ₽", pay)
        if re.search(r"(?i)\bсмена\s*\d+ *\+ *выручка|выручка *\+ *% *смена\b", src):
            pay = re.sub(r"₽(?= \+ выручка)", "₽ за смену", pay)
        role["pay"] = pay
    if re.search(r"(?i)\+\s*чаевые\s+\d", src) and "чаевые" in pay.lower() and not re.search(r"(?i)включ|входят", src):
        for key in ("perks", "highlight"):
            if isinstance(g.get(key), list):
                g[key] = [v for v in g[key] if not re.fullmatch(r"чаевые включены", str(v), re.I)]
    schedule = str(role.get("schedule") or "")
    if (re.search(r"(?i)\bсмена\s+\d{1,2}[-–]\d{1,2}\s*час", src)
            and not re.search(r"\d{1,2}[:.]\d{2}|\bс +\d{1,2} +до +\d{1,2}", src, re.I)):
        role["schedule"] = re.sub(r";\s*\d{1,2}:\d\d\s*[-–]\s*\d{1,2}:\d\d$", "", schedule)
    if re.search(r"гибкий или постоянный", src, re.I) and "гибкий" not in schedule.lower():
        role["schedule"] = (schedule + " · гибкий или постоянный").strip(" ·")
    perks = g.get("perks")
    if not isinstance(perks, list):
        perks = []
    if re.search(r"(?i)возможно официальное трудоустройство", src):
        for items in (perks, g.get("highlight") or []):
            if isinstance(items, list):
                for i,v in enumerate(items):
                    if str(v).casefold() == "официальное трудоустройство":
                        items[i] = "Возможно официальное трудоустройство"
    given = str([role, perks, g.get("highlight")]).casefold()
    if re.search(r"(?i)(?:^|[,;])\s*отпускные\s*[,;.]", src) and "отпускные" not in given:
        perks.insert(0, "Отпускные")
    if re.search(r"(?im)^\W*без каблука\b", src) and "каблук" not in given:
        perks.insert(0, "Без каблука")
    if re.search(r"(?im)^\W*оплата после смены\b", src) and "после смены" not in given:
        perks.insert(0, "Оплата после смены")
    perks = [re.sub(r"(?i)^(оплачиваемая стажировка) (\d)(\d{3}) ₽$", r"\1 \2 \3 ₽", v)
             if isinstance(v, str) else v for v in perks]
    if re.search(r"(?i)(?:выплаты|зарплата) 2 раза в месяц", src) and not re.search(
            r"(?i)(?:выплат|зарплат).{0,20}2 раза в месяц", str([role, perks, g.get("highlight")])):
        perks.insert(0, "Выплаты 2 раза в месяц")
    if "2 раза в месяц без задержек на карту" in src.lower():
        perks = ["Выплаты 2 раза в месяц без задержек на карту" if str(v).lower() in
                 ("выплаты 2 раза в месяц", "зарплата 2 раза в месяц без задержек")
                 else v for v in perks]
    if perks:
        g["perks"] = perks
    note = str(g.get("contact_note") or "")
    if re.search(r"(?i)звонить писать по тел", note) and re.search(r"(?i)звонить в рабочее время", src):
        name = re.search(r"(?i:по тел\.?)[, ]+([А-ЯЁ][а-яё]+)\b", note)
        g["contact_note"] = "звонить в рабочее время или писать" + (", " + name[1] if name else "")
    if re.search(r"(?i)в личные сообщения.*\(фото/возраст/опыт\)", src) and not note.strip():
        g["contact_note"] = "в личные сообщения — фото, возраст и опыт"


def warnings(src, rendered):
    issues = []
    rates = re.findall(r"(?i)ставка за смену\s*(\d{3,5})\s*(?:руб\w*|₽)\s*\((\d{2,4})\s*(?:в час|₽/ч)", src)
    hours = re.findall(r"(?i)по (\d{1,2}) часов\b", src)
    if len(rates) == len(hours) == 1:
        shift, hourly = map(int, rates[0])
        if hourly * int(hours[0]) != shift:
            issues.append(f"ставки не сходятся ({hourly} ₽ × {hours[0]} ч ≠ {shift} ₽)")
    if re.search(r"(?i)выручка\s*\+\s*%", src):
        issues.append("уточни формулу «выручка + %»")
    if re.search(r"(?i)среднее\s+\d\+", src):
        issues.append("уточни единицы среднего дохода")
    if re.search(r"(?i)\b(?:выплаты|зарплата) 2 раза в месяц", src) and "2 раза в месяц" not in rendered:
        issues.append("частота выплат")
    return issues
