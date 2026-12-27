"""Preserve explicit source conditions and flag omissions in private previews."""
import re
import html


def recover(g, lines):
    roles = g.get("positions", [])
    if len(roles) != 1:
        return
    role = roles[0]
    place = str(g.get("place") or "").strip()
    if place and not re.search(r"\bМосква\b", place, re.I) and ";" not in place:
        if any(line.casefold() == "москва, " + place.casefold() for line in lines):
            g["place"] = "Москва, " + place

    if g.get("_tiers") and isinstance(g.get("perks"), list):
        g["perks"] = [s for s in g["perks"] if not repeated_training_pay(s, g["_tiers"])]
    pay = str(role.get("pay") or "")
    minimum = r"гарантированный минимум\s*[-–—:]?\s*(\d[\d ]*?)\s*₽"
    match = re.fullmatch(r"(.+?)\s*(?:\+|,|;)\s*" + minimum, pay, re.I)
    if match and any(re.fullmatch(minimum, line, re.I) and
                     line.replace(" ", "").endswith(match[2].replace(" ", "")+"₽") for line in lines):
        role["pay"] = match[1].strip()
        g["_minimum"] = match[2] + " ₽"

    visible = str(role) + str(g.get("perks"))
    for line in lines:
        income = re.fullmatch(r"(\d+(?:[.,]\d+)?% от кассы)\s*[-–—,]\s*"
                              r"(?:в основном(?: всегда)?|обычно) (?:больше|более) "
                              r"(\d[\d ]* ₽ за смену без уч[её]та чаевых)"
                              r"(?:, но и работать надо соответствующе)?", line, re.I)
        if income and (role.get("pay") or "").casefold() == income[1].casefold() and income[2] not in visible:
            g["_usual"] = "Обычно более " + income[2]
        if re.fullmatch(r"Прибытие в офис(?: для выезда| на м\. [А-Яа-яёЁ -]+)? строго к \d\d?:\d\d",line,re.I):
            if line.split()[-1] not in visible:
                g["_conditions"].append("⏰ " + line)
        if re.fullmatch(r"Медкнижка или готовность е[её] оформить обязательна",line,re.I) and "книж" not in visible.lower():
            g["_conditions"].append("📌 " + line)
        if re.fullmatch(r"Стажировка \d+ недели, оплачиваемая\. Ставка \d+ рублей в час",line,re.I):
            if line.split()[-4] not in visible:
                g["_conditions"].append("💰 " + line)


def numbers(text):
    return set(re.findall(r"\d+", re.sub(r"(?<=\d)[ \u00a0.,](?=\d{3}\b)", "", text)))


def omissions(src, rendered):
    out = html.unescape(re.sub("<[^>]+>", "", rendered)).lower()
    source = src.lower()
    values = numbers(out)
    missing = []
    for amount in re.findall(r"(?<![\d.,])(\d{1,3}(?:[ \u00a0.,]\d{3})+|\d{3,6})\s*(?:₽|руб\w*\b|р\b)", source):
        n = re.sub(r"\D", "", amount)
        if n not in values and n not in missing:
            missing.append(n)
    issues = [f"{int(n):,} ₽".replace(",", " ") for n in missing[:6]]
    for pattern,label in [(r"\bопыт работы\b","опыт работы"), (r"мед\w*\.?\s*книж","медкнижка"),
                          (r"\bтакси\b","такси"), (r"гарантированн\w* минимум","гарантированный минимум"),
                          (r"\bстажировк","стажировка")]:
        if re.search(pattern, source) and not re.search(pattern, out):
            if label == "опыт работы" and re.search(r"опыт|с нуля",out):
                continue
            issues.append(label)
    for pattern in (r"\b\d{1,2}:\d{2}\b", r"\b\d{1,2}/\d{1,2}\b", r"\b\d+(?:[.,]\d+)?%"):
        issues.extend(sorted(set(re.findall(pattern,source))-set(re.findall(pattern,out)))[:5])
    return issues


def repeated_training_pay(item, rows):
    """Only suppress the novice rate when both audience and stage are supported."""
    m = re.fullmatch(r"после аттестации (?:оплата |ставка )?(\d+) ₽/час для (?:новичков|кандидатов без опыта)", item, re.I)
    return bool(m and any("без опыта" in s for s in rows) and any(
        s.startswith(m[1]+" ₽/час — после ") and "аттестации" in s for s in rows))
