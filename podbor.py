# Подборка вакансий под соискателя (тестовый режим — только для ADMIN_IDS).
#
# 1) Каждый новый пост канала разбираем: профессия, город/метро, ставка, график, опыт.
#    Сначала YandexGPT (если в окружении есть YANDEX_API_KEY и YANDEX_FOLDER_ID),
#    что не нашлось — правилами. Контакты в YandexGPT не отправляем.
# 2) Результат пишем в таблицу vac. Если не нашли город или ставку — спрашиваем админа.
# 3) /podbor: опрос → вакансии за 7 дней, подходящие по профессии, месту, ставке и графику.
import hashlib
import datetime
from functools import lru_cache
import http.client
import json
import logging
import os
import re
import time

import reposts as RP
import station_places as SP
import vacancy_geo as GEO

log = logging.getLogger("ddbot.podbor")

YC_KEY = os.environ.get("YANDEX_API_KEY", "").strip()
YC_FOLDER = os.environ.get("YANDEX_FOLDER_ID", "").strip()
YC_MODEL = os.environ.get("YANDEX_MODEL", "yandexgpt-lite/latest")

MOSCOW = "Москва"

# Города МО — те же, что на сайте (/rabota/...).
CITIES = [
    "Апрелевка", "Балашиха", "Бронницы", "Верея", "Видное", "Волоколамск", "Воскресенск",
    "Высоковск", "Голицыно", "Дедовск", "Дзержинский", "Дмитров", "Долгопрудный", "Домодедово",
    "Дрезна", "Дубна", "Егорьевск", "Жуковский", "Зарайск", "Звенигород",
    "Ивантеевка", "Истра", "Кашира", "Клин", "Коломна", "Королёв", "Котельники", "Красноармейск",
    "Красногорск", "Краснозаводск", "Краснознаменск", "Кубинка", "Куровское", "Ликино-Дулёво",
    "Лобня", "Лосино-Петровский", "Луховицы", "Лыткарино", "Люберцы", "Можайск", "Мытищи",
    "Наро-Фоминск", "Ногинск", "Одинцово", "Озёры", "Орехово-Зуево", "Павловский Посад",
    "Пересвет", "Подольск", "Протвино", "Пушкино", "Пущино", "Раменское", "Реутов", "Рошаль",
    "Руза", "Сергиев Посад", "Серпухов", "Солнечногорск", "Старая Купавна", "Ступино", "Фрязино",
    "Химки", "Хотьково", "Чехов", "Черноголовка", "Шатура", "Щёлково", "Электрогорск",
    "Электросталь", "Электроугли", "Яхрома",
]

# Особые формы, где «корень + окончание» даёт ложные совпадения (Клин → клиника).
_SPECIAL = {
    "Дмитров": r"\bдмитров(?:е|у|а|ом)?\b",
    "Клин": r"\bклин(?:е|у|а|ом)?\b",
    "Руза": r"\bруз(?:а|е|у|ы|ой)\b",
    "Озёры": r"\bозер(?:ы|ах|ам)\b",
    "Чехов": r"\bчехов(?:е|а|у|ом)?\b",
    "Королёв": r"\bкорол[её]в(?:е|а|у|ом)?\b",
    "Истра": r"\bистр(?:а|е|у|ы|ой)\b",
    "Дубна": r"\bдубн(?:а|е|у|ы|ой)\b",
    "Видное": r"\bвидн(?:ое|ом|ого|ому)\b",
}


def _norm(s):
    return (s or "").lower().replace("ё", "е")


def _city_re(name):
    if name in _SPECIAL:
        return re.compile(_SPECIAL[name], re.I)
    words = []
    for w in re.split(r"([ -])", _norm(name)):
        if w in (" ", "-"):
            words.append(r"[\s-]")
            continue
        stem = re.sub(r"(ий|ый|ое|ая|ск|ки|цы|ны|ва|на|ка|ло|во|но|ки|ы|и|а|о|е|й)$", "", w)
        if len(stem) < 4:
            stem = w[:-1] if len(w) > 4 else w
        words.append(re.escape(stem) + r"[а-я]{0,4}")
    return re.compile(r"\b" + "".join(words) + r"\b", re.I)


CITY_RES = [(c, _city_re(c)) for c in CITIES]
CITY_BY_NORM = {_norm(c): c for c in CITIES}
CITY_BY_NORM.update({_norm(c):c for c in SP.SUBURBAN_LOCALITIES})


# районы и бывшие города, которые входят в другие
ALIASES = [(re.compile(r"\bжелезнодорожн", re.I), "Балашиха"),
           (re.compile(r"\bсколков|\bновая москва|\bкоммунарк|\bзеленоград", re.I), MOSCOW)]


# «Химкинский бульвар», «ул. Подольских курсантов» — это улицы, а не города
STREET_BEFORE = re.compile(r"(?:ул\.?|улиц\w*|бульвар\w*|б-р|проспект\w*|пр-т|пр\.|шоссе|переул\w*|пер\.|"
                           r"площад\w*|пл\.|проезд\w*|набережн\w*|наб\.|тупик\w*)\s*$", re.I)
STREET_AFTER = re.compile(r"^\s*(?:улиц\w*|ул\.|бульвар\w*|шоссе|проспект\w*|переул\w*|проезд\w*|курсант\w*|"
                          r"набережн\w*|площад\w*|тупик\w*)", re.I)
# «м. Каширская», «метро Подольская» — это станция метро, а не город Кашира или Подольск
METRO_BEFORE = re.compile(r"(?:\bм\.?|\bметро|\bмцк|\bмцд|\bст\.|\bстанци\w*)\s*[«\"]?\s*$", re.I)


def find_cities(text):
    """Все города МО из текста, по порядку; названия улиц пропускаем."""
    t = _norm(text)
    found = []
    for rx, name in ALIASES:
        if rx.search(t) and name not in found:
            found.append(name)
    hits = []
    for name, rx in CITY_RES:
        for m in rx.finditer(t):
            before = t[max(0, m.start() - 15):m.start()]
            if STREET_BEFORE.search(before) or METRO_BEFORE.search(before) or \
                    STREET_AFTER.match(t[m.end():m.end() + 15]):
                continue
            hits.append((m.start(), name))
            break
    # A district is a search fallback, never override a named settlement.
    if not hits and not found and re.search(
            r"\bклинск(?:ий|ом|ого|ому|им)\s+(?:район(?:е|а|у|ом)?|р-?н(?:е|а)?|городск(?:ой|ом|ого) округ(?:е|а)?)\b", t):
        return ["Клин"]
    for _, name in sorted(hits):
        if name not in found:
            found.append(name)
    return found


def find_city(text):
    c = find_cities(text)
    return c[0] if c else None


def canon_city(name):
    """Имя города от пользователя или YandexGPT → наше написание (или None)."""
    n = _norm(name).strip(" .,")
    if not n:
        return None
    if n in ("москва", "мск", "moscow") or n.startswith("москва"):
        return MOSCOW
    if n in CITY_BY_NORM:
        return CITY_BY_NORM[n]
    return find_city(n)


METRO_RE = re.compile(r"(?:(?i:\bм\.|\bметро|\bмцк|\bмцд|\bст\.\s*м\.))\s*[«\"]?([А-Яа-яЁё][А-Яа-яЁё\-]+"
                      r"(?: (?:[А-ЯЁ][а-яё\-]+|пруды|бульвар|проспект|парк|поле|ворота|площадь|шоссе|"
                      r"переулок|улица|сокол|горы|холмы|мост|вал|стадион|бульвар|набережная|пруд|роща|сад))?)")
MOSCOW_RE = re.compile(r"\bмоскв|\bмск\b|\b(?:цао|сао|свао|вао|ювао|юао|юзао|зао|сзао|зелао|нао|тао)\b", re.I)

# ---------- профессия ----------

# Match the job itself before venue words ("уборщица кухни", "мойщик кальянов").
STAFF_ROLE = (r"посуд[оа]мо\w*|уборщ\w*|хозперсонал|мойщ\w*|клинер\w*|техничк\w*|"
              r"горничн\w*|хозяюшк\w*|(?:сотрудни[кц]\w*|работни[кц]\w*|специалист\w*)\s+клининг\w*")
STAFF_HEAD = re.compile(r"^[^\w#]*(?:" + STAFF_ROLE + r")\b", re.I)

PROF_WORDS = [
    ("kalyan", r"кальян|#км\b"),
    ("barista", r"бариста|кофейн"),
    ("bar", r"бармен"),
    ("waiter", r"официант|раннер"),
    ("cook", r"повар|кухн|шеф|пицца[йи]ол|сушист"),
    ("hostess", r"хостес|администратор|\bадмин"),
    ("staff", r"посудомо|уборщ|клининг|хозперсонал|мойщ"),
]


EXTRA_TAGS = {"#горничная": "staff", "#уборщица": "staff", "#клининг": "staff",
              "#мойщица": "staff", "#посудомойщица": "staff", "#хозяюшка": "staff",
              "#км": "kalyan", "#пкм": "kalyan", "#кальянный": "kalyan", "#админ": "hostess",
              "#администратор": "hostess", "#хостесс": "hostess"}


def find_profs(text, tags, prof_tags, use_words=True):
    """Все профессии поста: по хэштегам; если хэштегов нет — по словам в тексте."""
    tag_map = {v: k for k, v in prof_tags.items()}
    tag_map.update({k: v for k, v in EXTRA_TAGS.items() if v in prof_tags})
    out = []
    for t in tags:
        k = tag_map.get(t)
        if k and k not in out:
            out.append(k)
    if out or not use_words:
        return out
    p = find_prof(text, [], prof_tags)
    return [p] if p else []


def find_prof(text, tags, prof_tags):
    """prof_tags: {"kalyan": "#кальянщик", ...}. Сначала хэштег, потом слова в тексте."""
    tag_map = {v: k for k, v in prof_tags.items()}
    for t in tags:
        if t in tag_map:
            return tag_map[t]
    if "#км" in tags or "#пкм" in tags:
        return "kalyan"
    if any(t in tags for t in ("#админ", "#администратор", "#хостесс")):
        return "hostess"
    low = _norm(text)
    if "staff" in prof_tags and STAFF_HEAD.match(low):
        return "staff"
    for key, rx in PROF_WORDS:
        if key in prof_tags and re.search(rx, low):
            return key
    return None


# ---------- ставка ----------

NUM = r"(\d[\d\s ]*(?:[.,]\d+)?)"
SAL_RE = re.compile(
    r"(?P<from>от\s*|до\s*)?" + NUM + r"\s*(?P<k1>тыс\.?|тысяч[аи]?|т\.?\s?р\.?|к\b|k\b)?"
    r"(?:\s*(?:[-–—]|до)\s*" + NUM + r"\s*(?P<k2>тыс\.?|тысяч[аи]?|т\.?\s?р\.?|к\b|k\b)?)?"
    r"\s*(?P<cur>₽|руб\.?|р\.?\b|рублей)?"
    r"(?P<tail>[^\n\d]{0,25})", re.I)
UPTO_RE = re.compile(r"до\s*" + NUM + r"\s*(тыс\.?|тысяч[аи]?|т\.?\s?р\.?|к\b)?", re.I)


def _num(s):
    s = re.sub(r"[\s ]", "", s or "")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        s = re.sub(r"[.,]", "", s)        # «7.000», «120,000» — точка/запятая как разделитель тысяч
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _unit_of(tail, value):
    t = _norm(tail)
    if re.search(r"час|/ч\b|в ч\b", t):
        return "hour"
    if re.search(r"смен|выход|день|/с\b", t):
        return "shift"
    if re.search(r"мес|оклад", t):
        return "month"
    # без единицы угадываем по размеру числа
    if value < 1000:
        return "hour"
    if value >= 30000:
        return "month"
    return "shift"


LIMITS = {"hour": (150, 3000), "shift": (1000, 40000), "month": (20000, 500000)}
SHIFT_HI_MAX = 12000   # смена дороже — значит, нейросеть склеила ставку с другой выплатой (см. gpt-разбор)


def parse_salary(text):
    best = None
    for m in SAL_RE.finditer(text):
        a, b = _num(m.group(2)), _num(m.group(4))
        if a is None:
            continue
        k1, k2, cur, tail = m.group("k1"), m.group("k2"), m.group("cur"), m.group("tail") or ""
        thousands = bool(k1 or k2)
        before = _norm(text[max(0, m.start() - 20):m.start()])
        if not (cur or thousands or re.search(r"смен|час|мес|выход|₽|руб", _norm(tail))
                or re.search(r"(?:оплат\w*|ставк\w*|выход|оклад|\bзп\b|зарплат\w*|фикс\w*)\s*[:\-–—=]?\s*$", before)
                and not re.match(r"\s*(?:г\.|год)", tail)):
            continue  # просто число (дата, адрес, возраст); «Оплата: 2000 + 10%» — ставка
        lo, hi = a, b
        upto = (m.group("from") or "").lower().startswith("до") and b is None
        if thousands:
            if lo < 1000:
                lo *= 1000
            if hi is not None and hi < 1000:
                hi *= 1000
        if hi is not None and hi < lo:
            hi = None
        unit = _unit_of(tail, lo)
        mn, mx = LIMITS[unit]
        if not (mn <= lo <= mx):
            continue
        if upto:
            cand = {"sal_min": None, "sal_max": int(lo), "unit": unit}
        else:
            cand = {"sal_min": int(lo), "sal_max": int(hi) if hi else None, "unit": unit}
        if best is None:
            best = cand
    if best is None:
        m = UPTO_RE.search(text)
        if m:
            v = _num(m.group(1))
            if v and m.group(2) and v < 1000:
                v *= 1000
            if v:
                unit = _unit_of(text[m.end():m.end() + 25], v)
                mn, mx = LIMITS[unit]
                if mn <= v <= mx:
                    best = {"sal_min": None, "sal_max": int(v), "unit": unit}
    return best


def shift_equiv(sal_min, sal_max, unit):
    """Ставка в пересчёте на смену — чтобы сравнивать с желаемой (≈11 ч, ≈15 смен в месяц)."""
    v = sal_max or sal_min
    if not v:
        return None
    return int({"hour": v * 11, "shift": v, "month": v / 15}.get(unit, v))


# ---------- график и опыт ----------

SCHEDULES = {"2/2":"2/2","3/3":"3/3","4/4":"4/4","3/2":"3/2","3/1":"3/1","4/3":"4/3",
             "1/2":"1/2","1/3":"1/3","5/2":"5/2","6/1":"6/1",
             "shifts":"сменный","flexible":"гибкий график","parttime":"подработка"}
WANT_SCHEDULE = {
    "shift": {"2/2","3/3","4/4","3/2","3/1","4/3","1/2","1/3","shifts","flexible"},
    "52": {"5/2"}, "part": {"parttime","flexible"},
}


def parse_schedule_options(text):
    t = _norm(text)
    options = []
    for m in re.finditer(r"(?<![\d/])([1-6])\s*(?:/|через)\s*([1-6])(?![\d/])", t):
        code = f"{m.group(1)}/{m.group(2)}"
        if code in SCHEDULES and code not in options:
            # Avoid treating an address such as 37/6 or date as a schedule.
            line = t[t.rfind("\n",0,m.start())+1:t.find("\n",m.end()) if "\n" in t[m.end():] else len(t)]
            if re.search(r"📍|(?:ул\.|пр-т|дом|корпус)\s*|(?:^|\s)д\.\s*\d",line):
                continue
            options.append(code)
    if re.search(r"сутки через двое", t) and "1/2" not in options:
        options.append("1/2")
    if re.search(r"сутки через трое", t) and "1/3" not in options:
        options.append("1/3")
    if re.search(r"подработк|\bразов(?:ая|ые|ую|ой)\s+(?:работ|смен|выход|подработ)|\bподмен[ауы]\b|частичн\w*\s+занят", t):
        options.append("parttime")
    if re.search(r"гибкий|свободный график|выбираешь смены|сам выбираешь", t):
        options.append("flexible")
    if not options and re.search(r"сменный|сменного|посменн|сменами", t):
        options.append("shifts")
    return list(dict.fromkeys(options))


def parse_schedule(text):
    options = parse_schedule_options(text)
    return options[0] if options else None


def parse_experience(text):
    """Only explicit acceptance/requirement; don't confuse routine training with no experience."""
    t = _norm(text)
    t = re.sub(r"\b(опыт(?: работы)?)\s*[:—–-]\s*", r"\1 ", t)
    # Check explicit exclusions before the positive substring "без опыта".
    denial = r"не\s*(?:берем|рассматриваем|принимаем|подходят|рассматриваются|принимаются)"
    if re.search(rf"(?:{denial}\s+(?:(?:кандидатов|людей|соискателей)\s+)?без опыта\b|"
                 rf"без опыта(?: работы)?[\s—–-]+{denial}\b)", t):
        return 0, None
    if re.search(r"без опыта|#безопыта|научим\s+с нуля|с нуля|опыт(?: работы)?\s+(?:любой|не обязател\w*|не требу\w*|не важен)|опыт не важен", t):
        return 1, 0
    # "опыт приветствуется/будет преимуществом" is not a mandatory requirement.
    required = re.sub(r"опыт(?: работы)?[^\n.;]{0,80}(?:приветствуется|желател\w*|будет (?:плюсом|преимуществом)|будет вашим преимуществом)", "", t)
    required = re.sub(r"\bопыт(?: работы)? от (?:года|полугода|\d+ (?:лет|год\w*|месяц\w*)) не обязател\w*", "", required)
    months = None
    m = re.search(r"опыт[^\n.;]{0,65}?(?:от|не менее|минимум)\s*(\d+(?:[.,]\d+)?)\s*(месяц\w*|мес\b|год\w*|лет|г\b)", required)
    if m:
        val = float(m.group(1).replace(",","."))
        months = max(1,int(val * (12 if m.group(2) in ("лет","г") or m.group(2).startswith("год") else 1)))
    elif re.search(r"опыт[^\n.;]{0,50}?от\s+(?:полугода|полу года)", required):
        months = 6
    elif re.search(r"опыт[^\n.;]{0,40}?от\s+года", required):
        months = 12
    if months is not None:
        return 0, months
    if re.search(r"опыт(?: работы)?[^\n.;]{0,65}?(?:обязател\w*|требуется)|только с опытом|требуется опыт|нужен опыт|👤[^\n]*\bопыт\s+работы\b", required):
        return 0, None
    return None, None


def parse_noexp(text):
    return parse_experience(text)[0]


BONUS_RE = re.compile(r"%|процент|чаев|\bчай\b|\bчай\s*\d|бонус|премии|премия", re.I)
PCT_RE = re.compile(r"%|процент", re.I)
NOT_PAY_RE = re.compile(r"скидк|налог|ндфл|предоплат|аванс|кешб|кэшб|оформлен|официальн|белая", re.I)
TIPS_RE = re.compile(r"чаев|\bчай\b|\bчаи\b", re.I)
PREM_RE = re.compile(r"бонус|\bпреми(?:и|я|ю|ей|ями?)\b", re.I)


def parse_bonus_kind(text):
    """Какие доплаты прямо названы в тексте: pct (% с кассы/бара), tips (чаевые), prem (бонусы, премии).
    «Скидка 20% на меню», «100% официальное оформление» — не доплата."""
    t = text or ""
    kinds = []
    for m in PCT_RE.finditer(t):
        # Exclude only this benefit, never a neighbouring sales percentage.
        if re.match(r"(?i)\s*(?:(?:оплат\w*|компенсаци\w*|стоимости|за|от|на)\s+){0,3}(?:патент|такси|проезд|питани|медкнижк)", t[m.end():]):
            continue
        if re.search(r"(?i)\b(?:патент\w*|такси|проезд\w*|медкнижк\w*)[ \t]*[:—–-]?[ \t]*\d+(?:[.,]\d+)?[ \t]*$", t[:m.start()]):
            continue
        win = t[max(t.rfind("\n", 0, m.start())+1, m.start()-35, 0):m.end()+25].split("\n", 1)[0]
        if NOT_PAY_RE.search(win) or re.search(r"\b100\s*%", t[max(0, m.start() - 5):m.end()]):
            continue
        kinds.append("pct")
        break
    if TIPS_RE.search(t):
        kinds.append("tips")
    if PREM_RE.search(t):
        kinds.append("prem")
    return ",".join(kinds) or None


BONUS_WORDS = {"pct": "%", "tips": "чаевые", "prem": "бонусы"}


def bonus_str(r):
    """« + % и чаевые» — только то, что есть в тексте вакансии."""
    keys = r.keys()
    kind = r["bonus_kind"] if "bonus_kind" in keys else None
    if not kind:
        return ""
    words = [BONUS_WORDS[k] for k in kind.split(",") if k in BONUS_WORDS]
    if not words:
        return ""
    return " + " + (words[0] if len(words) == 1 else ", ".join(words[:-1]) + " и " + words[-1])


def parse_kind(text, tags, prof_keys):
    """vacancy | digest (подборка нескольких вакансий) | other (промо, анонс)."""
    t = _norm(text)
    if re.search(r"ваканси[йия] недели|топ[- ]?\d+ ваканс|подборк\w* ваканс|дайджест|индекс\w* зарплат", t):
        return "digest"
    if len(find_profs("", tags, prof_keys, use_words=False)) >= 4:
        return "digest"
    return "vacancy"


# Formatted channel posts can contain separate profession/pay/location headings.
# A role header is recognized only at the beginning of a line, not from a venue name
# or a hashtag. A dash immediately before a pay number is the explicit pay delimiter.
ROLE_HEAD = (
    ("hostess", r"хостес\w*|администратор\w*|админ\b"),
    ("waiter", r"официант\w*|раннер\w*"),
    ("barista", r"бариста"),
    ("bar", r"бармен\w*"),
    ("kalyan", r"кальянщик\w*|кальянн\w*\s+мастер\w*"),
    ("cook", r"повар\w*|шеф-повар\w*|пицца[йи]ол\w*|сушист\w*"),
    ("staff", STAFF_ROLE),
)
ROLE_HEAD_RE = [(p, re.compile(r"^[^\w#]*(?:" + pattern + r")\b", re.I)) for p,pattern in ROLE_HEAD]
PAY_DELIM = re.compile(r"\s+[—–-]\s*(?=(?:от\s+|до\s+)?\d)", re.I)


def heading_roles(line):
    roles, rest = [], line
    while True:
        match = next(((p,rx.match(rest)) for p,rx in ROLE_HEAD_RE if rx.match(rest)), None)
        if not match:
            break
        p,m = match
        roles.append(p)
        sep = re.match(r"\s*(?:[-/, +]|и\b)\s*", rest[m.end():], re.I)
        if not sep or not sep.group().strip():
            break
        rest = rest[m.end()+sep.end():]
    return list(dict.fromkeys(roles))


def heading_role(line):
    roles = heading_roles(line)
    return roles[0] if roles else None


def explicit_offer_pay(pay):
    # The title delimiter makes a bare number such as "4 500 +%" a salary.
    if not re.match(r"^\s*(?:от\s+|до\s+)?\d", pay, re.I):
        return None
    if re.match(r"^\s*(?:от\s+|до\s+)?\d[\d .,!]*%", pay, re.I):
        return None
    if re.match(r"^\s*\d{1,2}[:/]\d", pay):
        return None
    parsed = parse_salary("ставка: " + pay)
    if parsed and parsed["sal_min"] and parsed["sal_max"] is None and not re.match(r"^\s*от\b", pay, re.I):
        parsed["sal_max"] = parsed["sal_min"]
    return parsed


def _head_key(title):
    return re.sub(r"[^а-яa-z0-9]+"," ",_norm(title)).strip()


def _location(lines):
    # Resolve distinct branches separately so an explicit city at one branch
    # never masks a station-only address at another.
    branches=[]
    for line in lines:
        for chunk in re.split(r"(?=📍)",line):
            # A semicolon may also separate station names under one metro prefix.
            parts=[part.strip() for part in chunk.split(";") if part.strip()]
            if len(parts)>1 and any(SP.normalize(part) in SP.DIRECTORY for part in parts[1:]):
                branches.append(chunk.strip())
            else:
                branches.extend(parts)
    if len(branches)>1:
        locations=[_location([part]) for part in branches]
        cities=list(dict.fromkeys(c for cc,_,_ in locations for c in cc))
        names=list(dict.fromkeys(n for _,m,_ in locations if m for n in m.split(", ")))
        labels=list(dict.fromkeys(label for _,_,label in locations if label))
        return cities, ", ".join(names[:8]) or None, " · ".join(labels) or None
    address = "\n".join(re.sub(r"«[^»]*»", "", line.split("·",1)[1] if "·" in line and "«" in line.split("·",1)[0] else line) for line in lines)
    # «Депо» next to Белорусская is a venue, not a second station.
    address = re.sub(r"(\bБелорусская)\s*,\s*Депо(?=\s*$)", r"\1", address, flags=re.I)
    names, inferred, explicit, station_found = SP.scan(address, multiple=True)
    # Explicit city/address wins over a nearby station; station names cannot
    # themselves be mistaken for city mentions by the old loose city matcher.
    cities = find_cities(explicit)
    if MOSCOW_RE.search(explicit) and not re.search(r"москва\s+и\s+(?:мо|московская область)",explicit,re.I):
        if MOSCOW not in cities: cities.insert(0,MOSCOW)
    # Exact settlement names are also accepted, not just the large-city list.
    for locality in SP.SUBURBAN_LOCALITIES:
        if locality in cities: continue
        if re.search(r"(?:^|[📍,;·]\s*|\b(?:г\.|пос\.|село|деревня|пгт)\s*)"+re.escape(locality)+r"(?=\W|$)",explicit,re.I|re.M):
            cities.append(locality)
    landmark = GEO.landmark(lines[0]) if not cities and len(lines)==1 else None
    if landmark:
        cities = [landmark]
    used_station=not cities and bool(inferred)
    if used_station:
        cities=inferred
    label = " · ".join(re.sub(r"^\s*📍\s*","",line).strip() for line in lines if line.strip())
    if not cities and not names and not re.search(r"\b(?:ул\.|улиц\w*|пр-т|проспект|шоссе|дом|д\.)\s",address,re.I):
        label=None
    if label and landmark:
        label += " · " + cities[0]
    if label and used_station:
        if len(cities)>1:
            label+=" · "+", ".join(cities)
        elif cities[0]==MOSCOW:
            label+=" · Москва"
        elif cities[0]==SP.SUBURB_UNKNOWN:
            label+=" · Московская область"
        elif SP.normalize(cities[0]) in SP.normalize(label):
            label+=" · МО"
        else:
            label+=f" · {cities[0]}, МО"
    return cities, ", ".join(names[:8]) or None, label


def location_lines(text):
    """Use explicit location fields first; legacy posts may only have a station reference."""
    lines=[x for x in (text or "").splitlines() if not x.lstrip().startswith(("📩","📝","💼","#"))]
    area=[x for x in lines if x.lstrip().startswith("📍")]
    if area:
        return area
    addresses = [x for x in lines if re.match(r"^\s*(?:адрес(?: работы)?|место работы)\s*[:—-]", x, re.I)]
    return addresses or [x for x in lines if SP.scan(x)[3]]


def restore_city(place, original):
    """Keep the original city only when the same unique address lost its prefix."""
    if not place or not original or ";" in place or len(location_lines(original))>1:
        return place
    if _location([place])[0]:
        return place
    target = GEO.clean(place)
    if not re.search(r"\d", target) or not re.search(r"[а-я]{3}", target):
        return place
    matches = set()
    for line in original.splitlines():
        raw = GEO.clean(line)
        if not raw.endswith(target):
            continue
        prefix = re.sub(r"^(?:г\.?|город)\s+", "",raw[:-len(target)].strip(" ,·"))
        city = MOSCOW if prefix in ("москва","мск") else CITY_BY_NORM.get(prefix)
        if city:
            matches.add(city)
    return next(iter(matches))+", "+place if len(matches)==1 else place


def shift_hours(text):
    """Only explicit duration or working-time interval; never an address/date."""
    hours=[]
    for line in text.splitlines():
        if not ("⏰" in line or re.search(r"продолжительност|по\s+\d+\s*час|смен[аы]\s+по",line,re.I)):
            continue
        for m in re.finditer(r"(?:по|продолжительность(?: работы)?\s*[—–:-]?)\s*(\d{1,2})\s*час",line,re.I):
            if 1<=int(m.group(1))<=24: hours.append(int(m.group(1)))
        for m in re.finditer(r"(?<!\d)(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})(?!\d)",line):
            a,b,c,d=map(int,m.groups())
            if a<24 and c<=24 and b<60 and d<60:
                duration=((c*60+d)-(a*60+b))%1440
                if duration: hours.append(duration/60)
    return min(hours) if hours else None


def detailed_pay(head, text):
    """An explicit lower fixed-rate clause takes precedence over a headline estimate."""
    amount=dict(head)
    conflict=False
    for line in text.splitlines():
        if not re.search(r"\b(?:ставк\w*|фикс\w*|оклад)\s[:(]*\s*(?:от\s+)?\d",line,re.I):
            continue
        p=parse_salary(line)
        if not p or not p["sal_min"]:
            continue
        if p["unit"]!=amount["unit"]:
            conflict=True
        elif amount["sal_min"] and p["sal_min"]<amount["sal_min"]:
            # Don't represent the headline as guaranteed income when the body states a lower fix.
            amount.update(sal_min=p["sal_min"],sal_max=p["sal_max"] or p["sal_min"])
    return amount,conflict


def salary_heading_roles(line):
    """Recognize seniority prefixes only for the experience calculator."""
    label = re.sub(r"^[^\w#]*(?:помощник|стаж[её]р|ученик|старший|старшая|младший|младшая|хелпер)[ -]+", "", line, flags=re.I)
    if re.match(r"^[^\w#]*(?:(?:пкм|км)\b|хелпер\s*\(помощник км\))", label, re.I):
        return ["kalyan"]
    if re.match(r"^[^\w#]*барб[эе]к\b", label, re.I):
        return ["bar"]
    if re.match(r"^[^\w#]*су[ -]шеф\b", label, re.I):
        return ["cook"]
    return heading_roles(label)


@lru_cache(maxsize=512)
def structured_offers(text, *, salary_groups=False):
    """Recognize contiguous role headers, shared addresses and explicitly labeled role details."""
    lines = (text or "").splitlines()
    heads = []
    for i,line in enumerate(lines):
        sep = PAY_DELIM.search(line)
        if not sep:
            continue
        roles = salary_heading_roles(line) if salary_groups else heading_roles(line)
        # An unsupported job heading can delimit a shared group, but must never
        # create a vacancy in an unrelated supported profession.
        if not roles and not re.match(r"^[^\w#]*[А-ЯЁ][а-яё\w -]{2,45}\s+[—–-]",line):
            continue
        pay = line[sep.end():]
        amount = explicit_offer_pay(pay)
        if amount:
            heads.append({"i":i,"roles":roles,"title":line[:sep.start()].strip(),"pay":pay,"amount":amount})
    if not heads or not any(h["roles"] for h in heads):
        return []
    # A block of adjacent headings shares the one address immediately below it.
    # A heading followed by its own address ends that block.
    groups=[]
    for h in heads:
        if groups and not any(line.strip() for line in lines[groups[-1][-1]["i"]+1:h["i"]]):
            groups[-1].append(h)
        else:
            groups.append([h])
    detail_by_title, active = {}, None
    known_titles = {_head_key(h["title"]) for h in heads}
    header_indices = {h["i"] for h in heads}
    first_detail = len(lines)
    for i,line in enumerate(lines):
        if i in header_indices:
            active = None
            continue
        m = re.match(r"^\s*(.{2,70}?)\s*[·:]\s*(.+)",line,re.I)
        # Telegram strips bold formatting. Plain standalone headings still delimit roles.
        if (len(heads) > 1 and i > heads[-1]["i"] and line.strip()
                and line.strip()[0].isalpha() and _head_key(line) in known_titles):
            active = _head_key(line)
            detail_by_title.setdefault(active, [])
            first_detail = min(first_detail, i)
        elif m and (_head_key(m.group(1)) in known_titles or heading_roles(m.group(1))):
            active = _head_key(m.group(1))
            detail_by_title.setdefault(active,[]).append(line)
            first_detail=min(first_detail,i)
        elif active:
            if line.lstrip().startswith(("📩","📝","💼","#","✅")) or re.match(r"^[^\w]*(?:контакт|отклик|писать|звонить)",line,re.I):
                active=None
            elif re.match(r"^\s*[^·]{2,70}\s+·\s*⏰",line):
                # Unknown separate role details end the previous role block.
                active=None
            else:
                detail_by_title[active].append(line)
    shared_tips = len(heads)>1 and any(
        line.startswith("✅") and re.search(r"(?:^✅\s*|;\s*)чаевые(?:;|$)", line, re.I)
        for line in lines[first_detail:])
    out=[]
    for group_i,group in enumerate(groups):
        start=group[-1]["i"]+1
        stop=groups[group_i+1][0]["i"] if group_i+1<len(groups) else len(lines)
        # The first location marker after the headings belongs to this group.
        area=[]
        for line in lines[start:stop]:
            if not line.strip():
                if area: break
                continue
            if line.lstrip().startswith("📍") or re.match(r"^\s*(?:адрес(?: работы)?|место работы)\s*[:—-]",line,re.I) or (not area and (SP.PREFIX.match(line.strip()) or METRO_RE.match(line.strip()) or MOSCOW_RE.match(line.strip()) or find_cities(line.strip()) and re.match(r"^(?:г\.\s*)?[А-ЯЁ]",line.strip()))):
                area.append(line)
                continue
            if area: break
            # Don't scan arbitrary description/contacts for plausible city names.
            break
        cities,metro,label=_location(area)
        common=[]
        if group_i==len(groups)-1:
            for line in lines[start:min(stop,first_detail)]:
                if line.lstrip().startswith(("📩","📝","💼","#")): break
                if line not in area and (line.lstrip().startswith(("⏰","👤","⭐")) or re.match(r"^\s*(?:график|опыт|требования|без опыта)",line,re.I)):
                    common.append(line)
        for h in group:
            own_cities,own_metro,own_label=cities,metro,label
            own_location=bool(area)
            if not area and SP.scan(h["title"])[3]:
                own_cities,own_metro,own_label=_location([h["title"]])
                own_location=True
            key=_head_key(h["title"])
            detail=detail_by_title.get(key, [])
            if not detail and len(h["roles"])==1:
                prof=h["roles"][0]
                # A generic role label is safe only for one heading of that profession.
                if sum(prof in x["roles"] for x in heads)==1:
                    detail=next((v for k,v in detail_by_title.items() if heading_role(k)==prof),[])
            if len(heads)==1:
                # Single-role post: read body excluding address and contact/footer.
                detail=[]
                for line in lines[start:stop]:
                    if line.lstrip().startswith(("📩","📝","💼","#")): break
                    if line not in area: detail.append(line)
            terms="\n".join([*common,*detail])
            own_terms="\n".join(detail)
            sch=parse_schedule_options(own_terms) or parse_schedule_options(terms)
            noexp,months=parse_experience(own_terms)
            if noexp is None:
                noexp,months=parse_experience(terms)
            # The editor puts shared benefits after the final role. Count tips for
            # all roles only when the footer explicitly lists them as a shared perk.
            if shared_tips:
                terms += "\nЧаевые"
            # A breakdown of a quoted total must never become a bonus on top.
            bonus_lines = [line for line in terms.splitlines() if not re.match(
                r"(?i)^\s*(?:💰|•)?\s*(?:в сумму входят|в доход включены|в ставку входят|включая)\b", line)]
            if len(heads)>1 and not re.search(r"%|ча(?:й|евые)", h["pay"], re.I):
                bonus_lines = [line for line in bonus_lines if not re.match(
                    r"(?i)^\s*💰\s*\d+(?:[.,]\d+)?%\s+от\s+(?:то|оборота)\b.*\+.*KPI", line)]
            bonus=parse_bonus_kind("\n".join([h["pay"], *bonus_lines]))
            amount,conflict=detailed_pay(h["amount"],terms)
            for prof in h["roles"]:
                out.append({"prof":prof,"title":clean_title(h["title"]),**amount,
                            "heading_pay":h["pay"],"pay_heads":len(heads),
                            "cities":own_cities,"metro":own_metro,"location_label":own_label,"location_explicit":own_location,
                            "schedule":sch[0] if sch else None,"schedule_options":sch,
                            "noexp":noexp,"min_exp_months":months,"bonus_kind":bonus,"bonus":int(bool(bonus)),
                            "offer_text":terms,"shift_hours":shift_hours(terms),"salary_conflict":conflict})
    return out


def parse_rules(text, tags, prof_keys):
    profs = find_profs(text, tags, prof_keys)
    out = {"profs": profs, "prof": profs[0] if profs else None}
    area = location_lines(text)
    if area:
        cities, metro_name, _ = _location(area)
    else:
        cities = find_cities(text)
        if MOSCOW_RE.search(text) and MOSCOW not in cities:
            cities.append(MOSCOW)
        metro_name=None
    out["cities"] = cities
    out["city"] = cities[0] if cities else None
    out["location_checked"] = bool(area)
    out["bonus_kind"] = parse_bonus_kind(text)
    out["bonus"] = 1 if out["bonus_kind"] else 0
    out["kind"] = parse_kind(text, tags, prof_keys)
    out["metro"] = metro_name
    out.update(parse_salary(text) or {"sal_min": None, "sal_max": None, "unit": None})
    out["schedule"] = parse_schedule(text)
    out["noexp"] = parse_noexp(text)
    offers = structured_offers(text)
    if len(offers) == 1 and profs == [offers[0]["prof"]]:
        o = offers[0]
        out.update({k:o[k] for k in ("sal_min","sal_max","unit")})
    return out


# ---------- YandexGPT ----------

CONTACT_RE = re.compile(
    r"(?:\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}"   # телефоны
    r"|@[A-Za-z0-9_]{4,}"                                              # @ники
    r"|https?://\S+|t\.me/\S+|wa\.me/\S+"                              # ссылки
    r"|[\w.\-]+@[\w\-]+\.[\w.]+")                                      # почта


def strip_contacts(text):
    return CONTACT_RE.sub("[контакт]", text)


GPT_SYSTEM = (
    "Ты разбираешь вакансии из HoReCa (Москва и Московская область). Ответь ТОЛЬКО JSON без пояснений:\n"
    '{"kind": "vacancy" (одна вакансия, даже на несколько должностей) | "digest" (подборка разных вакансий) '
    '| "other" (реклама, анонс, не вакансия),\n'
    ' "professions": список из [%s] — все должности, которые ищут в этом посте,\n'
    ' "cities": список: "Москва" и/или города Московской области в именительном падеже — все места работы,\n'
    ' "metro": станция метро/МЦК/МЦД или null,\n'
    ' "salary_min": число в рублях или null, "salary_max": число в рублях или null,\n'
    ' "salary_unit": "shift" (за смену/выход) | "hour" | "month" | null,\n'
    ' "bonus": true если кроме ставки есть процент, чаевые или бонусы, иначе false,\n'
    ' "schedule": "2/2" | "3/3" | "5/2" | "shifts" (другой сменный) | "flexible" (гибкий, смены выбираешь сам) '
    '| "parttime" (подработка, разовые смены) | null,\n'
    ' "no_experience": true если берут без опыта / обучают, false если опыт строго обязателен, '
    'иначе null («опыт приветствуется» — null),\n'
    ' "title": название заведения или сети как в тексте (без «требуется», «ищем», приветствий, эмодзи, '
    'обычными буквами, не капсом), до 40 символов; если названия нет — null}\n'
    "Правила: «6-8 тыс.» = 6000 и 8000; «4500 т.р» = 4500; «7.000 рублей» = 7000 (точка — разделитель тысяч); ставка на испытательном сроке — не основная, бери основную; «от 130 тысяч в месяц» = salary_min 130000, month. "
    "hostess — это и хостес, и администратор зала/заведения. "
    "Ставка — фиксированная часть, чаевые и проценты к ней не прибавляй (для них поле bonus). "
    "salary_min и salary_max — вилка ОДНОЙ и той же выплаты в одной единице; доплаты с другой единицей "
    "(«30 000 в месяц за шефские обязанности», «премия 10 000 в месяц») в вилку не включай. "
    "«частичная оплата такси», «трёхразовое питание», «договорной график» — не подработка. "
    "В полях кроме списков — ОДНО значение (если графиков несколько — первый). "
    "Город определяй по любым подсказкам: адрес, улица, район, метро, МЦК, МЦД, торговый центр, известное место "
    "(улицы, районы и станции Москвы → «Москва»; Сколково, Новая Москва → «Москва»; Железнодорожный → «Балашиха»). "
    "Если в тексте только название заведения без адреса — cities пустой. Ничего не выдумывай: нет данных — null."
)


def gpt_parse(text, prof_keys):
    if not (YC_KEY and YC_FOLDER):
        return None
    body = {
        "modelUri": f"gpt://{YC_FOLDER}/{YC_MODEL}",
        "completionOptions": {"stream": False, "temperature": 0, "maxTokens": "400"},
        "messages": [
            {"role": "system", "text": GPT_SYSTEM % ", ".join(f'"{k}"' for k in prof_keys)},
            {"role": "user", "text": strip_contacts(text)[:3500]},
        ],
    }
    try:
        c = http.client.HTTPSConnection("llm.api.cloud.yandex.net", timeout=25)
        c.request("POST", "/foundationModels/v1/completion", body=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json", "Authorization": f"Api-Key {YC_KEY}",
                           "x-folder-id": YC_FOLDER})
        r = c.getresponse()
        raw = r.read().decode()
        c.close()
        if r.status != 200:
            log.warning("YandexGPT %s: %s", r.status, raw[:300])
            return None
        answer = json.loads(raw)["result"]["alternatives"][0]["message"]["text"]
        return extract_json(answer)
    except Exception as e:  # сеть, JSON — не роняем бота, работаем на правилах
        log.warning("YandexGPT failed: %s", e)
        return None


def extract_json(answer):
    """Первый JSON-объект из ответа: YandexGPT иногда добавляет ```, пояснения или второй объект."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", answer or ""):
        chunk = answer[m.start():]
        comma = lambda x: re.sub(r",\s*([}\]])", r"\1", x)                       # лишняя запятая
        quote = lambda x: re.sub(r"(?<=[{,])\s*([a-z_]+)\s*:", r'"\1":', x)    # ключ без кавычек
        # «"schedule": "2/2", "3/3", "5/2"» — несколько значений вместо одного: оставляем первое
        multi = lambda x: re.sub(r'(:\s*"[^"]*")(?:\s*,\s*"[^"]*")+(?=\s*(?:,\s*"?[a-z_]+"?\s*:|\}))', r"\1", x)
        for fix in (lambda x: x, comma, quote, multi, lambda x: comma(quote(multi(x)))):
            try:
                obj, _ = dec.raw_decode(fix(chunk))
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    log.warning("YandexGPT: не JSON: %r", (answer or "")[:200])
    return None


GREETING_RE = re.compile(r"^(?:всем\s+)?(?:привет\w*|здравствуй\w*|добр\w+\s+(?:день|утро|вечер)|хай|внимание|"
                         r"срочно|вакансия|ищем|требу\w+|друзья|коллеги)[!.,\s]*$", re.I)


def clean_title(t):
    t = re.sub(r"[^\w\s«»\"'&.,:+()\-–—/№]", "", str(t or "")).strip(" .,:;-–—")
    if not t or t.lower() in ("null", "none") or GREETING_RE.match(t) or len(t) < 2:
        return None
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7 and len(letters) > 4:
        t = t.capitalize()  # КАПС → обычный текст
    if len(t) > 45:
        t = t[:45].rsplit(" ", 1)[0].rstrip(" ,.;:—–-(") + "…"
    return t


def clean_metro(m):
    """«м. Академическая или м. Ленинский проспект» → «Академическая, Ленинский проспект»."""
    m = re.sub(r"[\[\]'\"]", "", m or "")  # нейросеть иногда отдаёт список: ['Трубная', 'Цветной бульвар']
    m = re.sub(r"(?i)\b(?:ст\.\s*)?(?:м\.|метро|мцк|мцд)\s*", "", m)
    parts = [x.strip(" .,;") for x in re.split(r"\s+или\s+|[,/;]", m) if x.strip(" .,;")]
    return ", ".join(parts[:8])[:180] or None


def _int(v):
    try:
        v = int(float(str(v).replace(" ", "").replace(",", ".")))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def from_gpt(g, prof_keys):
    """Ответ YandexGPT → наши поля; всё сомнительное отбрасываем."""
    if not isinstance(g, dict):
        return {}
    out = {}
    if g.get("kind") in ("vacancy", "digest", "other"):
        out["kind"] = g["kind"]
    profs = g.get("professions")
    if not isinstance(profs, list):
        profs = [g.get("profession")] if g.get("profession") else []
    profs = [p for p in dict.fromkeys(str(x) for x in profs) if p in prof_keys]
    if profs:
        out["profs"], out["prof"] = profs, profs[0]
    cities = g.get("cities")
    if not isinstance(cities, list):
        cities = [g.get("city")] if g.get("city") else []
    cities = [c for c in dict.fromkeys(canon_city(str(x)) for x in cities) if c]
    if g.get("metro"):
        m = g["metro"]
        out["metro"] = clean_metro(", ".join(map(str, m)) if isinstance(m, list) else str(m))
        if not cities:
            guesses=[SP.city_for_station(n.strip()) for n in (out["metro"] or "").split(",")]
            if guesses and guesses[0] and all(c==guesses[0] for c in guesses):
                cities.append(guesses[0])
    if cities:
        out["cities"], out["city"] = cities, cities[0]
    if isinstance(g.get("bonus"), bool):
        out["bonus"] = 1 if g["bonus"] else 0
    unit = g.get("salary_unit") if g.get("salary_unit") in LIMITS else None
    lo, hi = _int(g.get("salary_min")), _int(g.get("salary_max"))
    if unit and (lo or hi):
        mn, mx = LIMITS[unit]
        if unit == "shift" and lo and hi and hi > lo * 3 and hi > SHIFT_HI_MAX:
            hi = None   # «6 000 за смену» + «30 000 в месяц за шефские» — не вилка, а разные выплаты
        if all(v is None or mn <= v <= mx for v in (lo, hi)):
            out.update(sal_min=lo, sal_max=hi, unit=unit)
    if g.get("schedule") in SCHEDULES:
        out["schedule"] = g["schedule"]
    t = clean_title(g.get("title"))
    if t:
        out["title"] = t
    if isinstance(g.get("no_experience"), bool):
        out["noexp"] = 1 if g["no_experience"] else 0
    return out


# ---------- база ----------

FIELDS = ("prof", "profs", "city", "cities", "metro", "sal_min", "sal_max", "unit", "schedule", "noexp",
          "title", "bonus", "kind", "bonus_kind")
NEW_COLS = {"geo_source":"TEXT", "geo_key":"TEXT", "title": "TEXT", "profs": "TEXT", "cities": "TEXT", "bonus": "INTEGER", "kind": "TEXT", "manual": "TEXT",
            "bonus_kind": "TEXT"}


def db_init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS vac(
      message_id INTEGER PRIMARY KEY, date INTEGER, hash TEXT,
      prof TEXT, city TEXT, metro TEXT, sal_min INTEGER, sal_max INTEGER, unit TEXT,
      shift_eq INTEGER, schedule TEXT, noexp INTEGER, parsed_by TEXT, asked INTEGER DEFAULT 0);
    """)
    cols = {r[1] for r in con.execute("PRAGMA table_info(vac)")}
    for c, typ in NEW_COLS.items():
        if c not in cols:
            con.execute(f"ALTER TABLE vac ADD COLUMN {c} {typ}")
    con.execute("CREATE INDEX IF NOT EXISTS vac_geo_lookup ON vac(geo_key,geo_source)")
    con.commit()


def resolve_address(con, text, fields, online=False):
    """Only reuse specific single-site addresses. Never merge offers from multiple sites."""
    lines = location_lines(text)
    if len(lines)!=1:
        return
    key = GEO.memory_key(lines)
    fields["geo_key"] = key
    if fields.get("city"):
        if fields["city"]==GEO.landmark(lines[0]):
            fields["geo_source"]="landmark"
        return
    if key:
        rows = con.execute("SELECT DISTINCT city FROM vac WHERE geo_key=? AND geo_source='manual' AND city IS NOT NULL", (key,)).fetchall()
        if len(rows)>1:
            return
        if rows:
            fields.update(city=rows[0][0], cities=[rows[0][0]], geo_source="memory")
            return
    if online:
        city = GEO.lookup(lines[0], CITY_BY_NORM)
        if city:
            fields.update(city=city, cities=[city], geo_source="geocoder")


def backfill_locations(con):
    """One local pass. No API calls, messages, salary or payment changes."""
    marker = "vac:geo:26:v1"
    if con.execute("SELECT 1 FROM state WHERE key=?", (marker,)).fetchone():
        return
    rows = con.execute("""SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id)
                          WHERE COALESCE(v.kind,'vacancy')='vacancy'""").fetchall()
    with con:
        for r in rows:
            try:
                manual = json.loads(r["manual"] or "{}")
            except ValueError:
                continue
            if isinstance(manual,dict) and manual.get("city"):
                key = GEO.memory_key(location_lines(r["text"]))
                con.execute("UPDATE vac SET geo_key=?,geo_source='manual' WHERE message_id=?", (key,r["message_id"]))
        for r in rows:
            if r["city"] or not r["text"] or r["asked"]==2:
                continue
            lines = location_lines(r["text"])
            if len(lines)!=1:
                continue
            cities, metro, _ = _location(lines)
            f = {"city":cities[0] if cities else None, "cities":cities}
            resolve_address(con,r["text"],f)
            if f["city"]:
                con.execute("""UPDATE vac SET city=?,cities=?,metro=COALESCE(metro,?),geo_source=?,geo_key=?
                               WHERE message_id=?""", (f["city"],_join(f["cities"],"|"),metro,
                               f.get("geo_source"),f.get("geo_key"),r["message_id"]))
        con.execute("INSERT INTO state(key,value) VALUES(?, '1')", (marker,))


def confirmed_location(row):
    return ("geo_source" in row.keys() and row["geo_source"] in ("geocoder","memory","manual","landmark")
            and row["city"] and "text" in row.keys() and len(location_lines(row["text"]))==1)


def apply_confirmed(row, view):
    shared_manual = ("geo_source" in row.keys() and row["geo_source"]=="manual"
                     and len(row_cities(row))>1 and len(row_profs(row))==1)
    if shared_manual or (confirmed_location(row) and (row["geo_source"]!="landmark" or not row_cities(view))):
        view.update(city=row["city"], cities=row["cities"], metro=row["metro"], location_label=None)
    return view


def parse_post(text, tags, prof_keys, use_gpt=True):
    """Разбор поста: YandexGPT + правила. Возвращает (поля, кто разобрал)."""
    rules = parse_rules(text, tags, prof_keys)
    raw = gpt_parse(text, prof_keys) if use_gpt else None
    g = from_gpt(raw, prof_keys)
    out = {}
    for f in FIELDS:
        out[f] = g.get(f) if g.get(f) not in (None, []) else rules.get(f)
    if rules.get("location_checked"):
        out.update(cities=rules["cities"], city=rules["city"], metro=rules["metro"])
    tag_profs = find_profs("", tags, prof_keys, use_words=False)
    if tag_profs:
        out["profs"] = tag_profs          # хэштеги надёжнее нейросети
    elif raw is not None and not g.get("profs"):
        out["profs"] = []                 # нет хэштега, нейросеть вакансии не видит
    if rules["kind"] == "digest" and out.get("kind") != "other":
        out["kind"] = "digest"
    if out.get("kind") == "other" and tag_profs and rules.get("sal_min") or \
            out.get("kind") == "other" and tag_profs and rules.get("sal_max"):
        out["kind"] = "vacancy"           # хэштег профессии + ставка в тексте — это вакансия, нейросеть ошиблась
    if out.get("kind") == "vacancy":
        explicit = [o["prof"] for o in structured_offers(text) if o["prof"] in prof_keys]
        out["profs"] = list(dict.fromkeys([*(out.get("profs") or []),*explicit]))
    if out.get("kind") in ("digest", "other"):
        out["profs"] = []                 # подборки и промо в поиск не берём
    out["prof"] = out["profs"][0] if out.get("profs") else None
    out["city"] = out["cities"][0] if out.get("cities") else None
    out["bonus_kind"] = rules["bonus_kind"]   # вид доплаты — только по тексту, нейросети не доверяем
    out["bonus"] = rules["bonus"]
    by = "gpt" if g else "rules"
    return out, by


def _join(v, sep):
    if isinstance(v, (list, tuple)):
        return sep + sep.join(v) + sep if v else None
    return v


def store(con, message_id, date, text, fields, by):
    old = get_vac(con, message_id)
    manual = json.loads(old["manual"]) if old and old["manual"] else {}
    f = dict(fields)
    if "city" in manual:
        f["geo_source"] = "manual"
        f["geo_key"] = old["geo_key"]
    elif old and old["geo_source"]=="geocoder" and old["hash"]==text_hash(text) and not f.get("city"):
        f.update(city=old["city"],cities=row_cities(old),geo_source="geocoder",geo_key=old["geo_key"])
    f.update(manual)  # ручные правки (/mesto, /stavka) переживают правку поста и /reparse
    if "city" in manual:
        f["cities"] = manual.get("cities") or [manual["city"]]
    eq = shift_equiv(f.get("sal_min"), f.get("sal_max"), f.get("unit"))
    vals = {
        "geo_key": f.get("geo_key"), "geo_source": f.get("geo_source"),
        "date": date, "hash": text_hash(text), "prof": (f.get("profs") or [None])[0] if f.get("profs") else f.get("prof"),
        "profs": _join(f.get("profs") or [], " "), "city": (f.get("cities") or [None])[0] if f.get("cities") else f.get("city"),
        "cities": _join(f.get("cities") or [], "|"), "metro": f.get("metro"), "sal_min": f.get("sal_min"),
        "sal_max": f.get("sal_max"), "unit": f.get("unit"), "shift_eq": eq, "schedule": f.get("schedule"),
        "noexp": f.get("noexp"), "parsed_by": "manual" if manual else by, "title": f.get("title"),
        "bonus": f.get("bonus"), "kind": f.get("kind"), "bonus_kind": f.get("bonus_kind"), "manual": json.dumps(manual, ensure_ascii=False) if manual else None,
    }
    cols = ", ".join(vals)
    con.execute(f"INSERT INTO vac(message_id, {cols}) VALUES(?{', ?' * len(vals)}) "
                f"ON CONFLICT(message_id) DO UPDATE SET " + ", ".join(f"{k}=excluded.{k}" for k in vals),
                (message_id, *vals.values()))
    con.commit()


def text_hash(text):
    return hashlib.sha1((text or "").encode()).hexdigest()[:16]


def needs_parse(con, message_id, text):
    r = con.execute("SELECT hash FROM vac WHERE message_id=?", (message_id,)).fetchone()
    return r is None or r["hash"] != text_hash(text)


def get_vac(con, message_id):
    return con.execute("SELECT * FROM vac WHERE message_id=?", (message_id,)).fetchone()


def restore_station_list(con, message_id):
    """Explicit admin request only. Never change pay, resend or drop an unresolved override."""
    row=con.execute("SELECT v.*, p.text FROM vac v JOIN posts p USING(message_id) WHERE message_id=?",
                    (message_id,)).fetchone()
    if not row:
        return False
    lines=location_lines(row["text"])
    cities,metro,_=_location(lines)
    if not cities or not metro or len(metro.split(", "))<2 or SP.SUBURB_UNKNOWN in cities:
        return False
    if len(lines)>1 and any(not _location([line])[0] for line in lines):
        return False
    manual=json.loads(row["manual"] or "{}")
    for field in ("city","cities","metro"):
        manual.pop(field,None)
    with con:
        con.execute("""UPDATE vac SET city=?,cities=?,metro=?,manual=?,parsed_by=?,geo_key=NULL,
                       geo_source=NULL WHERE message_id=?""",
                    (cities[0],_join(cities,"|"),metro,json.dumps(manual,ensure_ascii=False) if manual else None,
                     "manual" if manual else "rules",message_id))
    return True


def set_field(con, message_id, manual=False, **kw):
    """Поправить поля вакансии. manual=True — запомнить как ручную правку (не затрётся при переразборе)."""
    selected = kw.get("cities")
    if "city" in kw:
        kw["cities"] = _join(selected or [kw["city"]], "|") if kw["city"] else None
    for k, v in kw.items():
        con.execute(f"UPDATE vac SET {k}=? WHERE message_id=?", (v, message_id))
    r = get_vac(con, message_id)
    if r:
        con.execute("UPDATE vac SET shift_eq=? WHERE message_id=?",
                    (shift_equiv(r["sal_min"], r["sal_max"], r["unit"]), message_id))
        if manual:
            if kw.get("city"):
                post = con.execute("SELECT text FROM posts WHERE message_id=?", (message_id,)).fetchone()
                key = GEO.memory_key(location_lines(post[0])) if post and not selected else None
                con.execute("UPDATE vac SET geo_source='manual',geo_key=? WHERE message_id=?", (key,message_id))
                if key:
                    known = con.execute("SELECT DISTINCT city FROM vac WHERE geo_source='manual' AND geo_key=?", (key,)).fetchall()
                    value = known[0][0] if len(known)==1 else None
                    con.execute("UPDATE vac SET city=?,cities=?,geo_source='memory' WHERE geo_key=? AND (geo_source='memory' OR (geo_source IS NULL AND city IS NULL AND asked!=2))", (value,_join([value],"|") if value else None,key))
            m = json.loads(r["manual"]) if r["manual"] else {}
            if "city" in kw:
                m.pop("cities",None)
                if selected:
                    m["cities"]=selected
            m.update({k: v for k, v in kw.items() if k in ("city", "sal_min", "sal_max", "unit", "metro")})
            con.execute("UPDATE vac SET manual=?, parsed_by='manual' WHERE message_id=?",
                        (json.dumps(m, ensure_ascii=False), message_id))
    con.commit()


def row_profs(r):
    p = (r["profs"] or "").split() if "profs" in r.keys() else []
    return p or ([r["prof"]] if r["prof"] else [])


def row_cities(r):
    c = [x for x in (r["cities"] or "").split("|") if x] if "cities" in r.keys() else []
    return c or ([r["city"]] if r["city"] else [])


# ---------- показ ----------

UNIT_TXT = {"shift": "₽/смена", "hour": "₽/час", "month": "₽/мес"}


def money(v):
    return f"{v:,}".replace(",", " ")


def salary_str(r):
    lo, hi, u = r["sal_min"], r["sal_max"], r["unit"]
    if not (lo or hi):
        return "ставка не указана"
    if lo and hi and lo != hi:
        s = f"{money(lo)}–{money(hi)}"
    elif lo or hi:
        s = money(lo or hi) if lo == hi else (f"от {money(lo)}" if lo else f"до {money(hi)}")
    s = f"{s} {UNIT_TXT.get(u, '₽')}"
    return s + bonus_str(r)


def place_str(r):
    if "location_label" in r.keys() and r["location_label"]:
        return r["location_label"] + (" · уточнить город" if not row_cities(r) else "")
    if len(row_cities(r))>1 and r["metro"]:
        return f"м. {r['metro']} · " + ", ".join(row_cities(r))
    parts = []
    for c in row_cities(r):
        if c == MOSCOW and r["metro"]:
            parts.append(f"м. {clean_metro(r['metro']) or r['metro']}")
        else:
            parts.append(c)
    return ", ".join(parts[:3]) or "место не указано"


def schedule_str(r):
    options = r["schedule_options"] if "schedule_options" in r.keys() else ([r["schedule"]] if r["schedule"] else [])
    return " / ".join(SCHEDULES.get(x,x) for x in options)


def describe(r, prof_names):
    profs = row_profs(r)
    kind = r["kind"] if "kind" in r.keys() else None
    if kind in ("digest", "other"):
        return {"digest": "подборка вакансий — в поиск не идёт", "other": "не вакансия — в поиск не идёт"}[kind]
    parts = [" + ".join(prof_names.get(p, p) for p in profs) or "профессия ?", place_str(r), salary_str(r)]
    if schedule_str(r):
        parts.append(schedule_str(r))
    if r["noexp"] == 1:
        parts.append("без опыта")
    elif r["noexp"] == 0:
        parts.append("нужен опыт")
    return " · ".join(parts)


# ---------- подбор ----------

EXPERIENCE_UNKNOWN = "требования к опыту нужно уточнить"


OTHER_MOSCOW = "Другой регион — Москва"
WRONG_AREA = {"не Москва", OTHER_MOSCOW, "другое место"}
LOCATION_DIFFS = WRONG_AREA | {"место не указано", "город нужно уточнить"}


def compare(r, q):
    """Чем вакансия r не совпадает с запросом q (пустой список — подходит точно)."""
    diffs = []
    if q.get("prof") not in row_profs(r):
        return ["другая профессия"]
    place = q.get("place", "any")
    cities = row_cities(r)
    if place != "any" and not cities:
        diffs.append("город нужно уточнить" if "location_label" in r.keys() and r["location_label"] else "место не указано")
    elif place == "msk" and MOSCOW not in cities:
        diffs.append("не Москва")
    elif place == "mo" and not any(c != MOSCOW for c in cities):
        diffs.append(OTHER_MOSCOW)
    elif place not in ("any", "msk", "mo") and place not in cities:
        diffs.append("город нужно уточнить" if SP.SUBURB_UNKNOWN in cities else "другое место")
    want = q.get("salary") or 0
    bonus = "bonus" in r.keys() and r["bonus"]
    if want:
        lo, hi, unit = r["sal_min"], r["sal_max"], r["unit"]
        hours = r["shift_hours"] if "shift_hours" in r.keys() else None
        opts = r["schedule_options"] if "schedule_options" in r.keys() else ([r["schedule"]] if r["schedule"] else [])
        wanted = WANT_SCHEDULE.get(q.get("schedule"), set())
        valid = [o for o in opts if not wanted or o in wanted] or opts
        days = [int(o.split("/")[0])*30/(sum(map(int,o.split("/")))) for o in valid if "/" in o]
        def equivalent(x):
            if not x: return None
            if unit=="hour" and hours: return int(x*hours)
            if unit=="month" and days: return int(x/max(days))
            return shift_equiv(x,None,unit)
        lower,upper = equivalent(lo),equivalent(hi or lo)
        if "salary_conflict" in r.keys() and r["salary_conflict"]:
            diffs.append("условия оплаты нужно уточнить")
        elif upper is None:
            diffs.append("ставка не указана")
        elif unit not in ("hour", "shift", "month"):
            diffs.append("период оплаты нужно уточнить")
        elif upper < want:
            diffs.append("ставка ниже, с доплатами может подойти" if bonus else "ставка ниже")
        elif lower is None:
            diffs.append("минимальная ставка не указана")
        elif lower < want:
            diffs.append("минимальная ставка ниже запроса, с доплатами может подойти" if bonus else
                         "минимальная ставка ниже запроса")
    exp = q.get("exp")
    if exp in ("none","lt1","1to3","gt3"):
        months = r["min_exp_months"] if "min_exp_months" in r.keys() else None
        lower = {"none":0,"lt1":1,"1to3":12,"gt3":37}[exp]
        if exp=="none" and r["noexp"]==0:
            diffs.append("нужен опыт")
        elif months is not None and months > lower:
            diffs.append(f"нужен опыт от {months} мес.")
        elif r["noexp"] is None:
            diffs.append(EXPERIENCE_UNKNOWN)
    sch = q.get("schedule","any")
    options = r["schedule_options"] if "schedule_options" in r.keys() else ([r["schedule"]] if r["schedule"] else [])
    if sch in WANT_SCHEDULE:
        if not options:
            diffs.append("график нужно уточнить")
        elif not set(options)&WANT_SCHEDULE[sch]:
            diffs.append("график " + " / ".join(SCHEDULES.get(o,o) for o in options))
    return diffs


def for_query(r, q):
    """Project the stored post onto the requested role, including already stored posts.

    Distinct role headings must never borrow another role's rate or metro.
    Manual corrections on a single-role advertisement remain authoritative.
    """
    offers = structured_offers(r["text"] or "")
    if not offers:
        if q.get("prof") not in row_profs(r):
            return r
        v = dict(r)
        text = r["text"] or ""
        # A single explicit address can be shared by multiple roles, but never
        # borrow their salary/schedule/experience.
        area = location_lines(text)
        if len(row_profs(r)) != 1 and len(area)!=1:
            return r
        try:
            manual = json.loads(r["manual"] or "{}") if "manual" in r.keys() else {}
        except (ValueError, TypeError):
            manual = {}
        if area and not ({"city","metro"} & manual.keys()):
            cities, metro, label = _location(area)
            v.update(city=(cities or [None])[0], cities=_join(cities,"|"), metro=metro, location_label=label)
        if len(row_profs(r)) != 1:
            return v
        terms="\n".join(line for line in text.splitlines() if line not in area and not line.lstrip().startswith(("📩","📝","💼","#")))
        v["shift_hours"]=shift_hours(terms)
        opts=parse_schedule_options(terms)
        if opts:
            v.update(schedule=opts[0],schedule_options=opts)
        noexp,months=parse_experience(terms)
        if noexp is not None:
            v.update(noexp=noexp,min_exp_months=months)
        return apply_confirmed(r,v)
    roles = set(o["prof"] for o in offers)
    selected = [o for o in offers if o["prof"] == q.get("prof")]
    multi = len(roles) > 1 or len(offers) > 1 or len(row_profs(r)) > 1
    if not selected:
        if q.get("prof") not in row_profs(r):
            return r
        if any(q.get("prof") in heading_roles(line) for line in (r["text"] or "").splitlines()):
            # The role is explicitly mentioned but has no own pay heading.
            return dict(r, prof=q["prof"], profs=" " + q["prof"] + " ", title=None,
                        sal_min=None, sal_max=None, unit=None, shift_eq=None,
                        city=None, cities=None, metro=None, schedule=None, noexp=None,
                        bonus=0, bonus_kind=None)
        # A wrong tag alone must not turn a completely different role into a near match.
        return dict(r, prof=offers[0]["prof"], profs=_join(sorted(roles)," "))
    manual = {}
    if not multi and "manual" in r.keys() and r["manual"]:
        try:
            manual = json.loads(r["manual"])
        except (ValueError, TypeError):
            pass
    choices = []
    for o in selected:
        v = dict(r, prof=o["prof"], profs=" " + o["prof"] + " ")
        if multi:
            v.update(prof=o["prof"], profs=" " + o["prof"] + " ", title=o["title"],
                     city=(o["cities"] or [None])[0],
                     cities=_join(o["cities"],"|"), metro=o["metro"], schedule=o["schedule"],
                     noexp=o["noexp"], bonus=o["bonus"], bonus_kind=o["bonus_kind"],
                     location_label=o["location_label"], schedule_options=o["schedule_options"],
                     min_exp_months=o["min_exp_months"])
        else:
            if not ({"city","metro"} & manual.keys()):
                area=location_lines(r["text"])
                if o["location_explicit"] or o["cities"]:
                    v.update(city=(o["cities"] or [None])[0], cities=_join(o["cities"],"|"), metro=o["metro"],
                             location_label=o["location_label"])
                elif len(area)==1:
                    cc,mm,ll=_location(area)
                    v.update(city=(cc or [None])[0],cities=_join(cc,"|"),metro=mm,location_label=ll)
            if o["schedule_options"]:
                v.update(schedule=o["schedule"],schedule_options=o["schedule_options"])
            if o["noexp"] is not None:
                v.update(noexp=o["noexp"],min_exp_months=o["min_exp_months"])
            if o["bonus_kind"]:
                v["bonus"],v["bonus_kind"]=o["bonus"],o["bonus_kind"]
        v.update(offer_text=o["offer_text"],shift_hours=o["shift_hours"],
                 shift_context=r["text"] if len(offers)==1 else o["title"]+" "+o["heading_pay"])
        if not ({"sal_min","sal_max","unit"} & manual.keys()):
            v["salary_conflict"]=o["salary_conflict"]
            v.update({k:o[k] for k in ("sal_min","sal_max","unit")})
            v["shift_eq"] = shift_equiv(v["sal_min"],v["sal_max"],v["unit"])
        choices.append(apply_confirmed(r,v))
    def rank(v):
        d=compare(v,q)
        return (offer_expired(v),bool(d),any(x in LOCATION_DIFFS for x in d),
                len(d),-int(v.get("shift_eq") or 0))
    return min(choices,key=rank)


MONTHS = {"января":1,"февраля":2,"марта":3,"апреля":4,"мая":5,"июня":6,"июля":7,
          "августа":8,"сентября":9,"октября":10,"ноября":11,"декабря":12}
SHIFT_DATE = re.compile(r"(?<![\d:])(\d{1,2}(?:\s*(?:[,–-]|и|по)\s*\d{1,2})*)\s+("+"|".join(MONTHS)+r")(?:\s+(20\d{2}))?\b",re.I)


ONE_OFF = re.compile(r"\bподработка\s*·\s*\d{1,2}[.–]|\b(?:разов\w*|одноразов\w*)\s+(?:смен|выход|работ)|\bподмен[ауы]\b", re.I)
NUM_DATE = re.compile(r"(?<![\d.:])(\d{1,2}(?:\s*(?:[,–-]|и|по)\s*\d{1,2})*)\.(0?[1-9]|1[012])(?:\.(20\d\d|\d\d))?(?!\d)")
MSK = datetime.timezone(datetime.timedelta(hours=3))


_CLOCK = r"(?:[01]?\d|2[0-4])[.:][0-5]\d"
_CLOCK_RANGE = re.compile(rf"(?<![\d.:])({_CLOCK})\s*(?:[-–—]|до)\s*({_CLOCK})(?!\d|[.]\d)", re.I)


def without_hours(text):
    """Strip unambiguous clock pairs; keep possible dates like 01.01–02.01."""
    def clean(m):
        for value in m.groups():
            if ":" in value or not 1 <= int(value.split(".")[1]) <= 12 or int(value.split(".")[0]) == 0:
                return " "
        return m.group()
    return _CLOCK_RANGE.sub(clean, text)


def shift_dates(text, stamp):
    """Calendar dates for explicitly marked one-off work, relative to publication in Moscow."""
    if not ONE_OFF.search(text):
        return set()
    anchor = datetime.datetime.fromtimestamp(stamp, MSK).date()
    dates, schedule, ranges = set(), set(), []
    for line in text.splitlines():
        if not (ONE_OFF.search(line) or "⏰" in line or "⭐" in line or "📅" in line):
            continue
        line = re.sub(r"[—‑−]", "–", line)
        line = without_hours(line)
        period = re.search(r"Подработка · (\d\d\.\d\d\.20\d\d)–(\d\d\.\d\d\.20\d\d)", line)
        if period:
            try:
                a, b = (datetime.datetime.strptime(x, "%d.%m.%Y").date() for x in period.groups())
                if 0 < (b-a).days <= 90:
                    dates.update(a + datetime.timedelta(days=i) for i in range((b-a).days+1))
            except ValueError:
                pass
        for pattern in (SHIFT_DATE, NUM_DATE):
            for m in pattern.finditer(line):
                month = MONTHS[m[2].lower()] if pattern is SHIFT_DATE else int(m[2])
                years = [2000+int(m[3])%100] if m[3] else range(anchor.year-1,anchor.year+2)
                previous = None
                for token in re.finditer(r"\d+", m[1]):
                    d = token.group()
                    options = []
                    for y in years:
                        try:
                            options.append(datetime.date(y,month,int(d)))
                        except ValueError:
                            continue
                    if options:
                        day = min(options,key=lambda x:abs((x-anchor).days))
                        dates.add(day)
                        if "⏰" in line:
                            schedule.add(day)
                        if previous and re.fullmatch(r"\s*(?:[-–]|по)\s*", m[1][previous[0]:token.start()]):
                            ranges.append((previous[1], day, "⭐" in line))
                        previous = token.end(), day
                    else:
                        previous = None
    for start, end, headline in ranges:
        # A condensed headline may span non-consecutive dates listed in the schedule.
        if headline and start in schedule and end in schedule and "Подработка · " not in text:
            continue
        dates.update(start + datetime.timedelta(days=i) for i in range(1, (end-start).days))
    return dates


def offer_expired(r, now=None):
    text = (r["offer_text"] if "offer_text" in r.keys() else r["text"]) or ""
    if "shift_context" in r.keys():
        text = r["shift_context"] + "\n" + text
    if not ONE_OFF.search(text):
        return False
    dates = shift_dates(text, r["date"])
    today = datetime.datetime.fromtimestamp(time.time() if now is None else now, MSK).date()
    return bool(dates and max(dates) < today)


def matching_unique(rows, q):
    """Latest matching version of each actual posting; used by the mailing queue."""
    out, seen = [], set()
    for r in rows:
        if (r["kind"] or "vacancy") != "vacancy":
            continue
        key = RP.key(r)
        if key in seen:
            continue
        seen.add(key)
        r = for_query(r, q)
        if not offer_expired(r) and not compare(r, q):
            out.append(r)
    return out


def match(con, q, days=7):
    """q: prof, place ('msk' | 'any' | имя города), exp, salary (за смену или 0), schedule ('any' или код).
    Возвращает (точные, ближайшие с пометкой «чем отличается»)."""
    since = int(time.time()) - days * 86400
    rows = con.execute(
        "SELECT v.*, p.text FROM vac v JOIN posts p ON p.message_id=v.message_id "
        "WHERE p.closed=0 AND v.date>=? "
        "AND COALESCE(v.kind, 'vacancy')='vacancy' ORDER BY v.date DESC, v.message_id DESC",
        (since,)).fetchall()
    exact, near, seen = [], [], set()
    for r in rows:
        if q["prof"] not in row_profs(r) and not any(o["prof"]==q["prof"] for o in structured_offers(r["text"] or "")):
            continue
        key = RP.key(r)
        if key in seen:
            continue  # повтор той же вакансии — оставляем самый свежий пост
        seen.add(key)
        r = for_query(r, q)
        if offer_expired(r):
            continue
        diffs = compare(r, q)
        if "другая профессия" in diffs:
            continue
        (exact if not diffs else near).append((r, diffs))
    # новичкам первыми — те, где явно берут без опыта
    if q.get("exp") == "none":
        exact.sort(key=lambda x: 0 if x[0]["noexp"] == 1 else 1)
    # среди «близких» первыми — те, что в нужном месте
    near.sort(key=lambda x: (any(d in LOCATION_DIFFS for d in x[1]),
                             sum(d in WRONG_AREA or d in ("нужен опыт", "ставка ниже")
                                 or (d.startswith("график ") and "уточнить" not in d) for d in x[1]),
                             len(x[1])))
    return exact, near
