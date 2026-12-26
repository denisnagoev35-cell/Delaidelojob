"""Local vacancy address hints and optional exact house verification."""
import http.client
import json
import os
import re

TOKEN = os.getenv("VACANCY_DADATA_TOKEN", "").strip()
# Only distinctive names. A common street, unnamed mall or suburb is not a city.
LANDMARKS = {
    "Москва": (
        r"очаковское (?:шоссе|ш\.?)",
        r"патриаршие пруды|москва[ -]сити|ходынский бульвар|новый арбат|кузнецкий мост",
        r"(?:тц|трц|трк) (?:авиапарк|метрополис|европейский|афимолл сити|цветной)",
        r"(?:район|р-н) (?:хамовники|замоскворечье|пресненский|басманный|марьино|митино)",
        r"хамовники|замоскворечье|пресненская набережная|ленинградский проспект",
        r"жк (?:зиларт|символ лефортово|сердце столицы)",
    ),
    "Красногорск": (r"павшинская пойма|красногорский бульвар|крокус сити молл|жк арт павшино",),
    "Нахабино": (r"жк красногорский",),
    "Химки": (r"новые химки|старые химки|мега химки",),
    "Одинцово": (r"одинцовский парк|жк одинбург",),
    "Балашиха": (r"мкр янтарный балашиха|жк измайловский лес",),
}
STREET = re.compile(r"(?:ул(?:ица)?\.?\s+)?([а-я][а-я -]{1,55}?)"
                    r"(?:\s+ул(?:ица)?\.?)?[, ]+\s*(?:д(?:ом)?\.?\s*)?(\d{1,4}[а-я]?(?:/\d+)?)", re.I)


def clean(line):
    s = re.sub(r"^\s*📍?\s*(?:(?:адрес(?: работы)?|место работы)\s*[:—-]\s*)?", "", line, flags=re.I)
    return re.sub(r"\s+", " ", s.lower().replace("ё","е")).strip(" .")


def address(line):
    s = clean(line)
    return s.split("·",1)[1].strip() if s.startswith("«") and "·" in s else s


def landmark(line):
    s = address(line)
    if s.startswith("«"):  # A venue name on its own is not an address.
        return None
    s = re.sub('[«»"]', '', s)
    s = re.sub(r",?\s+д(?:ом)?\.?\s*(?=\d)", " ", s)
    hits = {city for city, patterns in LANDMARKS.items() for pattern in patterns
            if re.search(r"(?:^|[,;] *)" + "(?:" + pattern + r")(?=$|[,; ]\s*\d|[,;])", s)}
    return next(iter(hits)) if len(hits)==1 else None


COMMON = {"ленина","центральная","советская","мира","молодежная","тверская","школьная","лесная","садовая","новая"}


def memory_key(lines):
    if len(lines)!=1:
        return None
    s = clean(lines[0])
    street = STREET.fullmatch(address(s))
    if street and street[1] in COMMON and "·" not in s:
        return None
    if not street and not re.search(r"\b(?:ул(?:ица)?|проспект|бульвар|шоссе|пр-т|пер(?:еулок)?|набережная|наб|проезд)\b",s):
        return None
    if not re.search(r"\d", s) or not re.search(r"[а-я]{3}", s) or ";" in s or "@" in s:
        return None
    return re.sub(r"\s*,\s*", " ", s)


def suggestions(query):
    conn = http.client.HTTPSConnection("suggestions.dadata.ru", timeout=2)
    try:
        body = json.dumps({"query":query, "count":20, "locations":[{"kladr_id":"77"},{"kladr_id":"50"}]})
        conn.request("POST", "/suggestions/api/4_1/rs/suggest/address", body,
                     {"Authorization":"Token "+TOKEN,"Content-Type":"application/json","Accept":"application/json"})
        response = conn.getresponse()
        return json.loads(response.read(256000))["suggestions"] if response.status==200 else []
    finally:
        conn.close()


TYPES = {"ул": "ул", "улица": "ул", "ш": "ш", "шоссе": "ш",
         "проспект": "пр-кт", "пр-т": "пр-кт", "пр-кт": "пр-кт",
         "бульвар": "б-р", "б-р": "б-р", "набережная": "наб", "наб": "наб",
         "проезд": "проезд", "переулок": "пер", "пер": "пер"}
KIND = "(?:" + "|".join(TYPES) + r")\.?"
HOUSE = re.compile(r"[, ]+\s*(?:д(?:ом)?\.?\s*)?(\d{1,4}[а-я]?(?:/\d+)?)"
                   r"(?:[ ,]*(?:корпус|корп|к)\.?\s*(\d+[а-я]?))?$")


def house_parts(s):
    house = HOUSE.search(s)
    if not house:
        return
    road = s[:house.start()].strip()
    match = re.fullmatch(r"("+KIND+r")\s+([а-я][а-я -]{1,55})", road)
    if match:
        kind, name = match.groups()
    else:
        match = re.fullmatch(r"([а-я][а-я -]{1,55}?)\s+("+KIND+r")", road)
        if not match:
            return
        name, kind = match.groups()
    if name not in COMMON:
        return name, TYPES[kind.rstrip(".")], house[1], house[2]


def lookup(line, cities):
    if not TOKEN:
        return None
    s = address(line)
    parts = house_parts(s)
    if not parts:
        return None
    try:
        results = suggestions(s)
        if not results or len(results)>=20:
            return None
        name, kind, house, block = parts
        exact = False
        found = set()
        for result in results:
            d = result["data"]
            if clean(d.get("street") or "") != name or d.get("street_type") != kind:
                continue
            region = d.get("region_iso_code")
            if region=="RU-MOW":
                city = "Москва"
            elif region=="RU-MOS":
                city = cities.get(clean(d.get("settlement") or d.get("city") or ""))
            else:
                return None
            if not city:
                return None
            found.add(city)
            same_block = (not d.get("block") if not block else
                          d.get("block") == block and d.get("block_type") in ("к", "корп", "корпус"))
            if (clean(d.get("house") or "") == house and same_block
                    and d.get("fias_level") == "8" and d.get("fias_actuality_state") == "0"):
                exact = True
        if exact and len(found) == 1:
            return found.pop()
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return None
