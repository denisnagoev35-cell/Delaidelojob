"""Preserve explicit source conditions and flag omissions in private previews."""
import re
import html


_AMOUNT = r"(?:\d{1,3}(?:[ .,\u00a0]\d{3})+|\d{2,6})"
_CURRENCY = r"(?:₽|руб(?:лей|ля)?\.?|р\.?)"
_PERIOD = r"(?:за |в |/\s*)(?:смен[ау]|час|ч|месяц|мес)"
_SUM = rf"{_AMOUNT}\s*{_CURRENCY}(?:\s*{_PERIOD})?"
_MIN = rf"(?:гарантированный минимум|минимальная гарантия|гарантия|гарант)\s*[:–—-]?\s*({_SUM})"
_TOTAL = re.compile(rf"((?:средний |общий |примерный )?(?:доход|заработок|зарплата|заработная плата)"
                    rf"\s*[:–—-]?\s*(?:от |до |около |более |в среднем )?{_SUM}"
                    rf"(?: на руки| до вычета налогов| (?:без уч[её]та|с уч[её]том) чаевых)?)"
                    r"(?:\. Ставка .*)?", re.I)


def _sections(roles, lines):
    """Only use ordered, unambiguous role headings. Never inherit a shared preamble."""
    if len(roles) == 1:
        if sum(bool(re.match(r"вакансия:", line, re.I)) for line in lines) > 1:
            return
        yield roles[0], lines
        return
    headings = []
    for role in roles:
        title = re.escape(role["title"].strip())
        pattern = rf"(?:{title}:|вакансия:\s*{title}(?:\s+.*)?)"
        found = [i for i,line in enumerate(lines) if re.fullmatch(pattern, line, re.I)]
        if len(found) != 1:
            return
        headings.append(found[0])
    if len(set(headings)) != len(roles):
        return
    for start, role in sorted(zip(headings, roles)):
        end = min((n for n in headings if n > start), default=len(lines))
        section = []
        for line in lines[start+1:end]:
            if re.match(r"общие условия|для всех|вакансия:|контакты|отклик", line, re.I):
                break
            section.append(line)
        yield role, section


def _extra_terms(role, section, single, benefits):
    pay = str(role.get("pay") or "")
    current = " ".join(str(role.get(key) or "") for key in ("pay","details","requirements")).lower()
    current += " " + str(benefits).lower()
    extra = []
    for line in section:
        if len(line)>180 or re.search(r"@|https?:|\d{7}",line,re.I):
            continue
        total = _TOTAL.fullmatch(line)
        if total and numbers(total[1]) - numbers(current):
            extra.append("💰 " + _format_money(total[1]))
        if re.fullmatch(r"(?:бесплатное обучение, )?(?:оплачиваемая )?стажировка\b.{0,100}",line,re.I):
            if (re.search(r"оплачиваемая|\d\s*(?:₽|руб|р/)",line,re.I)
                    and ("стажиров" not in current or numbers(line)-numbers(current))
                    and not re.search(r"после стажировки|не оплачивается после",line,re.I)):
                extra.append("💰 " + (_format_money(line).replace("₽/смена","₽/смену") if "/смена" in line else line))
        if line.casefold() in ("минимальная стажировка","возможность пройти стажировку") and "стажиров" not in current:
            extra.append("📌 " + line)
        if single and re.match(r"после стажировки:\s*ставка", line, re.I):
            rate = re.search(_SUM,line,re.I)
            if rate and pay and numbers(rate[0]) == numbers(pay.split("+")[0]) and "стажиров" not in current:
                extra.append("📌 Указанная ставка действует после стажировки")
    role["_verified"] = list(dict.fromkeys(extra))


def _restore_requirements(g, role, lines):
    req = list(role.get("requirements") or []) if isinstance(role.get("requirements"),list) else []
    visible = " ".join(str(x) for x in req + list(role.get("details") or [])).lower()
    note = str(g.get("contact_note") or "")
    for line in lines:
        if re.fullmatch(r"от вас фото в форме[,]? фио[,]? опыт[,]? возраст",line,re.I) and not re.search("фото|фио|возраст",note,re.I):
            note = (note + ", " if note else "") + "фото в форме, ФИО, опыт и возраст"
        if len(line)>110 or re.search(r"@|https?:|\d{6}",line):
            continue
        if re.fullmatch(r"(?:(?:обязателен|необходим|требуется) )?опыт(?: работы)? (?:от |не менее )?"
                        r"(?:\d{1,2}|одного|двух|тр[её]х|полутора) (?:лет|год[а]?|месяц\w*)(?: обязателен)?",line,re.I):
            if "опыт" not in visible and not re.search("без опыта|не обязателен", str(g.get("highlight")),re.I):
                req.insert(0,line)
        if re.fullmatch(r"(?:наличие |действующая |необходима )?(?:медицинская книжка|медицинской книжки|медкнижк[аи])(?: обязательна)?",line,re.I):
            if "книж" not in visible:
                req.insert(0,line)
        if re.fullmatch(r"(?:при отклике |в отклике |в сообщении )?(?:укажите |присылайте |пришлите |отправьте )?"
                        r"(?:фио|резюме|фото|возраст|имя)(?:(?:, | и |, а также )"
                        r"(?:фио|резюме|фото|возраст|имя|(?:информацию об )?опыт[е]?(?: работы)?)){1,5}",line,re.I):
            if not note:
                note = line
    role["requirements"] = req
    g["contact_note"] = note


_INCLUDED = r"(?:(?:зп|зарплата|доход|зарплаты|заработок|сумма) (?:складывается из|состоит из|включает в себя|включает)|в (?:сумму|доход) входят)"
_COMPONENTS = r"\d{1,2}(?:[.,]\d+)?\s*%(?: (?:от|с) [а-яёА-ЯЁ ]{1,48})?(?:\s*\+\s*(?:чай|чаевые|KPI|премия|бонусы))*"


def _shift_ranges(roles, lines):
    """Use a unique heading and exact amounts. Never infer inclusion from '+' alone."""
    titles = [str(r.get("title") or "").strip().casefold() for r in roles]
    for title, role in zip(titles, roles):
        if not title or titles.count(title) != 1:
            continue
        hits = [i for i, line in enumerate(lines) if line.rstrip(":").casefold() == title]
        if len(hits) == 1 and hits[0]+1 < len(lines):
            line = lines[hits[0]+1]
        elif not hits and len(roles) == 1 and sum(bool(re.match(r"смена \d", x, re.I)) for x in lines) == 1:
            line = next(x for x in lines if re.match(r"смена \d", x, re.I))
        else:
            continue
        rate = rf"({_AMOUNT})(?:\s*[-–—]\s*({_AMOUNT}))?"
        src = re.match(rf"смена\s+{rate}(?=\s|$|₽)", line, re.I)
        pay = str(role.get("pay") or "")
        dst = re.match(rf"{rate}\s*₽(?: за смену)?(?=\s*(?:$|\+|\())", pay)
        if not src or not dst or re.search(r"/смен|в месяц|/час|за час", pay, re.I):
            continue
        if any(re.sub(r"\D", "", src[j] or "") != re.sub(r"\D", "", dst[j] or "") for j in (1, 2)):
            continue
        head = dst[0] if "за смену" in dst[0].lower() else dst[0] + " за смену"
        tail = pay[dst.end():]
        rest = re.sub(r"^\s*(?:т\.р\.?|₽|руб\.?)?\s*", "", line[src.end():], flags=re.I)
        included = re.fullmatch(rf"\(?{_INCLUDED}\s*:?\s*({_COMPONENTS})\)?", rest, re.I)
        if included:
            parts = included[1].strip()
            norm = lambda x: re.sub(r"\s+", "", x.casefold().replace("чаевые", "чай"))
            if tail and norm(tail.strip(" +()")) != norm(parts):
                continue
            role["pay"] = head
            parts = re.sub(r"\bот ТО\b", "от оборота", parts)
            components = re.split(r"\s*\+\s*", parts)
            components = ["чаевые" if x.lower() == "чай" else x for x in components]
            role["_included_pay"] = (", ".join(components[:-1]) + " и " + components[-1]
                                     if len(components) > 1 else components[0])
        elif re.match(r"^(?:ставка\s*)?\(зависит от опыта\)(?:\s*\+|$)", rest, re.I):
            if "зависит от опыта" not in pay.lower() and (not tail or tail.lstrip().startswith("+")):
                tail = " (зависит от опыта)" + tail
            role["pay"] = head + tail
        elif len(roles) > 1 and src[2]:
            role["pay"] = head + tail


def _menu_duties(roles, lines):
    """Recover only explicit tasks under a unique heading; do not share across roles."""
    titles = [str(r.get("title") or "").strip().casefold() for r in roles]
    if not titles or not all(titles) or len(set(titles)) != len(titles):
        return
    headings = [line.rstrip(":").casefold() for line in lines]
    if any(headings.count(title) != 1 for title in titles):
        return
    for role, title in zip(roles, titles):
        start = headings.index(title) + 1
        section = []
        for i in range(start, min(start + 14, len(lines))):
            if headings[i] in titles or lines[i].endswith(":") or re.match(r"для всех|общие условия|у нас", lines[i], re.I):
                break
            section.append(lines[i].lower())
        details = role.get("details") or []
        if not isinstance(details, list):
            continue
        visible = str(details).lower() + str(role.get("requirements")).lower()
        if any(re.fullmatch(r"создание сезонного меню,? и редактирование основного(?: меню)?(?: на предмет не ?актуальных позиций)?", x) for x in section):
            if "сезонн" not in visible and "основн" not in visible:
                details.append("создание сезонного меню и обновление основного")
        if "умение готовить настойки и кордиалы" in section and not re.search("настойк|кордиал", visible):
            details.append("умение готовить настойки и кордиалы")
        if details:
            role["details"] = details


def _shared_terms(g, lines):
    perks = g.get("perks")
    if not isinstance(perks, list):
        return
    src = "\n".join(lines)
    if "без задержек" not in str(perks).lower() and not re.search(
            r"(?:не гарантируем|не обещаем|не всегда|не будут|не платят|не выплачиваем).*без задержек", src, re.I):
        freq = r"(?:два|2) раза в месяц|кажды[ей] \d+ дней"
        for i, item in enumerate(perks):
            if not isinstance(item, str):
                continue
            m = re.fullmatch(rf"выплат[аы](?: зарплаты| заработной платы| зп)? ({freq})", item, re.I)
            if not m:
                continue
            period = re.escape(m[1]).replace("каждые", "кажды[ей]")
            if re.search(rf"\b(?:выплат[аы]|платят)(?: зарплат[уы]| заработной платы| зп)? {period},? (?:строго )?без задержек$", src, re.I|re.M):
                perks[i] = item + " без задержек"
    if re.search(r"^графики гибкие\s*[—–-]\s*подбер[её]м удобный вариант$", src, re.I|re.M):
        if not re.search(r"гибк|подбер[её]м удобный", str(perks), re.I):
            if len(perks) < 6:
                perks.append("гибкий график — подберём удобный вариант")


def _offer_sections(g, role, lines):
    """Recover explicit perks from one role. Keep training duties in their own section."""
    offers=[]
    inside=False
    for line in lines:
        if line.endswith(":"):
            inside=bool(re.fullmatch(r"условия(?: работы)?|мы предлагаем|что предлагаем|у нас",line[:-1].strip(),re.I))
        elif inside:
            offers.append(line)

    def replace(pattern, value):
        # A model may have combined several benefits in one string.
        for obj,key in ((g,"perks"),(g,"highlight"),(role,"details"),(role,"requirements")):
            if not isinstance(obj.get(key),list):
                continue
            kept=[]
            for item in obj[key]:
                if not isinstance(item,str):
                    continue
                pieces=re.split(r";\s*",item)
                parts=[x for x in pieces if not re.fullmatch(pattern,x.strip(" ."),re.I)]
                if parts:
                    kept.append("; ".join(parts) if len(parts)!=len(pieces) else item)
            obj[key]=kept
        if value:
            g.setdefault("_conditions",[]).append("✅ "+value)

    for line in dict.fromkeys(offers):
        if re.fullmatch(r"обучение (?:новичков|новых сотрудников)",line,re.I) and lines.count(line)==1:
            if not re.search(r"обучение (?:новичков|новых сотрудников)",str(g.get("_training","")),re.I):
                replace(r"обучение(?: новичков| новых сотрудников)?",line)
        elif re.fullmatch(r"атмосфера [а-яё-]{3,30}",line,re.I):
            replace(re.escape(line),line)
        elif re.fullmatch(r"ежедневн(?:ая выплата|ые выплаты)(?: зарплаты)?",line,re.I):
            replace(r"ежедневн(?:ая выплата|ые выплаты)(?: зп| зарплаты)?|выплаты каждый день","Ежедневные выплаты")
        else:
            cost=r"по (?:себесу|себестоимости)"
            free=r"бесплатн(?:ый|ые|ая|ое) (?:кальян|чай|кофе|питание|напитки)(?:\s*/\s*(?:чай|кофе|кальян))?"
            m=re.fullmatch(rf"(?:({free}) и )?((?:позиции|блюда|напитки|еда)(?: из меню)?) {cost}",line,re.I)
            if m:
                if m[1]:
                    replace(re.escape(m[1])+rf"(?: и (?:{re.escape(m[2])}|выплаты) {cost})?",m[1])
                replace(rf"(?:выплат[аы]|оплата|{re.escape(m[2])}) {cost}",m[2]+" по себестоимости")

    # A slash-separated pair represents two stations at the same address.
    station=r"[А-ЯЁ][а-яё-]{2,30}(?: [А-ЯЁ][а-яё-]{2,20})?"
    pairs=[m.groups() for x in lines if (m:=re.fullmatch(rf"(?:м\.|метро)\s*({station})\s*/\s*(?:м\.\s*)?({station})",x))]
    place=g.get("place")
    if len(pairs)!=1 or not isinstance(place,str) or ";" in place:
        return
    names=pairs[0]
    alt="|".join(map(re.escape,names))
    pattern=rf"(?<!\w)(?:м\.|метро)\s*(?:{alt})(?:\s*/\s*(?:м\.\s*)?(?:{alt}))?(?=,|$)"
    if len(re.findall(pattern,place,re.I))!=1 or len(re.findall(r"\b(?:м\.|метро)\s*",place,re.I))!=1:
        return
    labels=[]
    for name in names:
        distance=next((x for x in offers if re.fullmatch(rf"\d{{1,2}} мин(?:ут[аы]?)?\.? от м\.\s*{re.escape(name)}",x,re.I)),None)
        if distance:
            replace(re.escape(distance),None)
        labels.append(distance or "м. "+name)
    g["place"]=re.sub(pattern,", ".join(labels),place,count=1,flags=re.I)


_SHIFT = (r"(\d{1,2})\s*/\s*(\d{1,2})(?:\s*[,·]\s*|\s+)"
          r"(?:по\s+)?(\d{1,2})\s*(?:час(?:а|ов)?|ч\.?)")


def _same_shift(source, schedule):
    # Compare both rotation and hours. Extra conditions must not be discarded.
    original = re.fullmatch(_SHIFT, source, re.I)
    rendered = re.fullmatch(_SHIFT, str(schedule or "").strip(), re.I)
    return bool(original and rendered and original.groups() == rendered.groups())


def _protect_pay(g, roles, lines):
    # A shift breakdown belongs only to its own hiring section.
    headings = [(i, m[1].strip()) for i, line in enumerate(lines)
                if (m := re.match(r"(?:мы в поисках|ищем)\s+([а-яё /-]+)", line, re.I))]
    if len(headings) > len(roles):
        return
    breakdown = re.compile(
        rf"смена от ({_AMOUNT}\s*{_CURRENCY})\s*\(ставка ({_AMOUNT}\s*{_CURRENCY})"
        r" \+ (от \d+(?:[.,]\d+)?% от личных продаж)\)( \+ личные чаевые)?", re.I)
    matches = [(i, m) for i, line in enumerate(lines) if (m := breakdown.fullmatch(line))]
    if len(matches) == 1 and len(roles) == 1:
        role = roles[0]
        pay = str(role.get("pay") or "")
        amount = _format_money(matches[0][1][1])
        if _format_money(pay).startswith(amount + " (") and "ставка" in pay.lower():
            role["pay"] = "от " + pay
    if len(roles) > 1 and len(headings) == len(roles) and len(matches) == 1:
        i, m = matches[0]
        start, name = headings[-1]
        owners = [r for r in roles if name.lower() in
                  (r["title"].lower(), r["title"].lower() + "ов")]
        if (len(owners) == 1 and start < i <= start + 5
                and all(re.match(r"доход |график |смена с ", x, re.I) for x in lines[start+1:i])
                and len({str(r.get("pay") or "") for r in roles}) == len(roles)):
            total, base = map(_format_money, (m[1], m[2]))
            # Restore only fragments otherwise suppressed as ambiguous across jobs.
            shared = set.intersection(*[{_format_money(str(x)).lower() for x in r.get("details") or []}
                                        for r in roles])
            if (f"смена от {total}" in shared
                    and f"ставка {base} + {m[3][3:].lower()}" in shared):
                owners[0].setdefault("_verified", []).append(
                    f"💰 Смена от {total} (ставка {base} + {m[3].lower()}){m[4] or ''}")
    if len(roles) != 1:
        return
    role = roles[0]
    for line in lines:
        if not role.get("pay") and re.fullmatch(
                r"(?:заработная плата|зарплата|ставка) обсуждается индивидуально"
                r" и зависит от опыта(?:, графика и количества смен)?", line, re.I):
            role.setdefault("_verified", []).append("💰 " + line)
        m = re.search(r"(?:^|[.!?] )(?:уже )?с первого месяца (?:ты можешь|вы можете|можно) "
                      rf"зарабатывать (более {_AMOUNT}\s*{_CURRENCY}) при графике "
                      rf"({_SHIFT})$", line, re.I)
        if m and _same_shift(m[2], role.get("schedule")):
            income = _format_money(m[1])
            if income.split(" ", 1)[1] not in _format_money(str(role.get("pay") or "")):
                g.setdefault("_usual", f"С первого месяца можно зарабатывать {income} при графике {m[2]}")


def recover(g, lines):
    roles = g.get("positions", [])
    if any(re.fullmatch(r"От вас (?:небольшое )?резюме и готовность работать",x,re.I) for x in lines) and not g.get("contact_note"):
        g["contact_note"] = "пришлите резюме"
    for role in roles:
        role.pop("_verified", None)
        role.pop("_included_pay", None)
    _shared_terms(g, lines)
    _shift_ranges(roles, lines)
    _menu_duties(roles, lines)
    for role, section in _sections(roles, lines):
        _extra_terms(role, section, len(roles)==1, g.get("perks") if len(roles)==1 else [])
    if sum(bool(re.match(r"вакансия:", line, re.I)) for line in lines) <= 1:
        _protect_pay(g, roles, lines)
    if len(roles) != 1 or sum(bool(re.match(r"вакансия:", line, re.I)) for line in lines) > 1:
        return
    role = roles[0]
    _restore_requirements(g, role, lines)
    _offer_sections(g,role,lines)
    place = str(g.get("place") or "").strip()
    if place and ";" not in place:
        import podbor as pb
        cities = set()
        for line in lines:
            prefix, sep, rest = line.partition(",")
            if sep and rest.strip().casefold() == place.casefold():
                key = re.sub(r"^(?:г\.|город)\s*", "", prefix.lower()).strip().replace("ё","е")
                city = pb.CITY_BY_NORM.get(key) if key != "москва" else "Москва"
                if city:
                    cities.add(city)
        if len(cities)==1:
            g["place"] = cities.pop()+", "+place

    if g.get("_tiers") and isinstance(g.get("perks"), list):
        g["perks"] = [s for s in g["perks"] if not repeated_training_pay(s, g["_tiers"])]
    pay = str(role.get("pay") or "")
    if "на руки" not in str(role).lower():
        for line in lines:
            m = re.fullmatch(rf"(?:оплата смены:\s*)?((?:{_AMOUNT}\s*[-–—]\s*)?{_SUM})\s*[“«(]?на руки[”»)]?",line,re.I)
            if m and numbers(m[1]) == numbers(pay) and pay:
                g["_conditions"].append("💰 Сумма указана на руки")
                break
    guarantees = {m[1] for line in lines if (m := re.fullmatch(_MIN, line, re.I))}
    if len(guarantees)==1:
        amount = guarantees.pop()
        match = re.fullmatch(r"(.+?)\s*(?:\+|,|;)\s*" + _MIN, pay, re.I)
        if match and numbers(match[2]) == numbers(amount):
            role["pay"] = match[1].strip()
        if not re.search("гарант",str(role.get("pay") or ""),re.I) and not re.search("гарант",str(role.get("details")),re.I):
            g["_minimum"] = amount
    for line in lines:
        if re.fullmatch(r"компенсация (?:такси|проезда|питания|медкнижки)(?: (?:до )?" + _SUM +
                        r")?(?: обсуждается| после закрытия| при задержках| по договор[её]нности)?",line,re.I):
            if line.split()[1].lower() not in str([g.get(k) for k in ("perks","highlight","_conditions","positions")]).lower():
                g["_conditions"].append("✅ " + line)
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


def numbers(text):
    return set(re.findall(r"\d+", _money_text(text)))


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
    if re.search(_INCLUDED, source) and not re.search(_INCLUDED + r"|в сумму входят", out):
        issues.append("что входит в доход")
    if "зависит от опыта" in source and "зависит от опыта" not in out:
        issues.append("зависимость оплаты от опыта")
    for token, label in (("сезонного меню", "сезонное меню"), ("кордиалы", "кордиалы")):
        if token in source and token not in out and not (token == "сезонного меню" and "сезонного и обновление" in out):
            issues.append(label)
    return issues + _extra_checks(source, out)


def repeated_training_pay(item, rows):
    """Only suppress the novice rate when both audience and stage are supported."""
    m = re.fullmatch(r"после аттестации (?:оплата |ставка )?(\d+) ₽/час для (?:новичков|кандидатов без опыта)", item, re.I)
    return bool(m and any("без опыта" in s for s in rows) and any(
        s.startswith(m[1]+" ₽/час — после ") and "аттестации" in s for s in rows))

def _money_text(text):
    return re.sub(r"(?<=\d)[ .,\u00a0](?=\d{3}(?!\d))", "", text)


def _format_money(line):
    def fmt(match):
        return f"{int(_money_text(match[1])):,}".replace(",", " ") + " ₽"
    return re.sub(rf"({_AMOUNT})\s*{_CURRENCY}(?!\w)", fmt, line, flags=re.I)


def _rate_periods(text):
    result = {}
    pattern = rf"(?<![\d.,])(\d{{2,6}})\s*{_CURRENCY}\s*(?:за\s+|в\s+|/\s*)?(смен[ау]|час|ч|месяц|мес)\b"
    for amount, unit in re.findall(pattern, _money_text(text), re.I):
        result.setdefault(amount,set()).add(unit[0])
    return result


def _extra_checks(source, out):
    issues = []
    actual = _rate_periods(out)
    for amount, periods in _rate_periods(source).items():
        if amount in actual and not periods.issubset(actual[amount]):
            issues.append("период ставки " + amount + " ₽")
    for pattern,label in (
        (r"\bбез уч[её]та чаевых\b|\bбез чаевых\b","доход без чаевых"),
        (r"\bна руки\b","сумма на руки"),
        (r"\bдо вычета налогов\b","сумма до вычета налогов"),
        (r"\bпосле стажировки\b","условия после стажировки"),
        (r"\bне звонить\b|\bне звоните\b|\bтолько сообщения\b","ограничение на звонки"),
        (r"\bбез опыта\b|опыт (?:работы )?не (?:требуется|обязателен|нужен)","приём без опыта"),
    ):
        if re.search(pattern, source) and not re.search(pattern, out):
            issues.append(label)
    for phrase in re.findall(r"(?m)^[^\w\n]*(?:в отклике|при отклике|в сообщении|пришлите|укажите|отправьте|от вас)\b[^\n]{0,150}",source):
        tail = out.partition("📩")[-1]
        for field in ("фото","резюме","фио","возраст","опыт"):
            if re.search(r"\b"+field,phrase) and field not in tail:
                issues.append("в отклике — "+field)
    for match in re.finditer(r"\bопыт(?: работы)? (?:от |не менее )(\d{1,2}) (лет|год\w*|месяц\w*)", source):
        unit = "месяц" if match[2].startswith("месяц") else "(?:год|лет)"
        if not re.search(rf"опыт[^\n]{{0,45}}\b{match[1]} {unit}", out):
            issues.append("стаж от "+match[1]+" "+match[2])
    if re.search(r"компенсаци\w* такси обсуждается",source) and "обсужда" not in out.partition("такси")[2][:35]:
        issues.append("такси по договорённости")
    for station in re.findall(r"\b(?:м\.|метро)[ \t]*([а-яё-]{4,})",source):
        if station not in out:
            issues.append("метро "+station.capitalize())
    for name,num in re.findall(r"\b(?:ул\.|улица)\s*([а-яё-]{4,}),?\s*(?:д\.\s*)?(\d+[а-я]?)\b",source):
        if not re.search(r"\b"+re.escape(name)+r"\b[^\n]{0,25}?\b"+num+r"\b",out):
            issues.append("улица и номер дома")
    return list(dict.fromkeys(issues))[:8]


def restore_places(g, src):
    """Use complete consecutive address lists, never addresses from separate ads."""
    place = g.get("place")
    if isinstance(place, str):
        place = re.sub(r"(?i)(?:м\.\s*)?\[null\]\s*,?\s*", "", place)
        g["place"] = place
    groups = []
    group = []
    rows = src.splitlines()
    for i, line in enumerate(rows+[""]):
        m = re.fullmatch(r"\s*(?:[•📍-]|\d+[.)])?\s*м\.\s*([А-ЯЁ][а-яёА-ЯЁ -]{1,34}?"
                         r"(?:\s+—\s+[А-ЯЁа-яё -]+, \d+[а-яА-Я]?(?:, стр\. \d+)?)?)\s*",line)
        if m:
            group.append("м. "+m[1].strip())
        else:
            if len(group)>1:
                groups.append((group, rows[:i-len(group)]))
            group = []
    if len(groups)!=1:
        return
    addresses, before = groups[0]
    parts = place.split(";") if isinstance(place, str) else place
    if isinstance(parts, list) and parts and place not in ("", "Москва"):
        def key(x):
            return re.sub(r"[^\w]", "", re.sub(r"^Москва,\s*", "", str(x).strip(), flags=re.I)).casefold()
        if not {key(x) for x in parts} <= {key(x) for x in addresses}:
            return
    if len("; ".join(addresses)) <= 300:
        heading = next((x.strip(" 📍:") for x in reversed(before) if x.strip()), "")
        choice = re.fullmatch(r"(?:(два|три|четыре|пять|\d+) )?(?:заведения|заведений|адреса|адресов|локации|локаций|точки|точек) на выбор", heading, re.I)
        if choice:
            count = (choice[1] or "").lower()
            if not count or {"два":"2","три":"3","четыре":"4","пять":"5"}.get(count, count) == str(len(addresses)):
                g["_place_choice"] = heading
        moscow = place == "Москва" or (isinstance(place, str) and place.startswith("Москва,"))
        if choice and re.search(r"\bв Москве\b", src, re.I):
            moscow = True
        g["_places"] = [("Москва, " if moscow else "") + x for x in addresses]
        g["place"] = g["_places"][0]

def _employer(line, venue):
    """Only take a complete, attributed factual description, never hiring copy."""
    m = re.match(r"(?:[А-Яа-яЁё]+! )?(?:мы\s*[—–-]\s*)?([^,!.]{1,60}?)(?:\s+[—–-]\s+|,\s+)"
                 r"(?:(?:легендарная|активно развивающаяся) )?(сеть [^.!\n]+)", line, re.I)
    if not m:
        return ""
    name = m[1].strip(" «»\"").casefold()
    if name != "мы" and (not name or name != venue.strip(" «»\"").casefold()
                          and f"«{name}»" not in venue.casefold()):
        return ""
    desc = re.split(r", (?:сейчас )?мы (?:в поиске|ищем|приглашаем)\b", m[2], flags=re.I)[0]
    if not re.fullmatch(r"сеть (?:из \d{1,4} )?(?:современных |московских )?"
                        r"(?:кофеен|лаунж-баров|баров|ресторанов|кафе|пекарен)"
                        r"(?: с [а-яё ,–-]+| [а-яё-]+ кухни|, представленная в [а-яё]+ странах)?",
                        desc, re.I) or len(desc) > 140:
        return ""
    if re.search(r"\b(?:ищем|требуется|приглашаем|вакансии|отклик|резюме|пишите)\b", desc, re.I):
        return ""
    desc = re.sub(r"\bс собственным\b", "со своим", desc, flags=re.I)
    return desc[0].upper() + desc[1:]


def _selection(line):
    if re.search(r"(?:^|, )договоримся о собеседовании и стажировочной смене$", line, re.I):
        return "Собеседование и стажировочная смена"
    m = re.fullmatch(r"первый этап отбора\s*[—–-]\s*(онлайн[- ]демонстрация должности|"
                     r"онлайн[- ]собеседование|видеособеседование|собеседование)"
                     r"(?:\. (.+))?", line, re.I)
    if not m:
        return ""
    result = "Первый этап отбора — " + m[1]
    if not m[2]:
        return result
    # Keep the employer's actual instructions and time limits together.
    if (len(m[2]) <= 200 and re.fullmatch(r"[а-яёa-z0-9 ,–—-]+", m[2], re.I)
            and not re.search(r"\d{4}|(?:\d[ -]*){7}|телефон|пишите по", m[2], re.I)):
        return result + ". " + m[2] + "."
    return ""


def context(lines, venue, rendered):
    """Avoid adding a second description or repeating application instructions."""
    visible = html.unescape(re.sub(r"<[^>]*>", "", rendered)).casefold()
    descriptions = {x for line in lines if (x := _employer(line, venue))}
    steps = {x for line in lines if (x := _selection(line))}
    about = descriptions.pop() if len(descriptions) == 1 else ""
    stage = steps.pop() if len(steps) == 1 else ""
    if about.casefold() in visible or (about and re.search(r"\bсеть (?:из )?\d+\b", visible)):
        about = ""
    if re.search(r"этап отбора|стажировочн\w* смен|видеовизитк|онлайн[- ](?:собеседование|демонстрация)", visible):
        stage = ""
    return about, stage
