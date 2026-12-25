"""Local vacancy address hints and optional exact house verification."""
import http.client
import json
import os
import re

TOKEN = os.getenv("VACANCY_DADATA_TOKEN", "").strip()
# Only distinctive names. A common street, unnamed mall or suburb is not a city.
LANDMARKS = {
    "Москва": (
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


def lookup(line, cities):
    if not TOKEN:
        return None
    s = address(line)
    match = STREET.fullmatch(s)
    if not match or match[1] in COMMON or not re.search(r"\bул(?:ица)?(?:\.|\s)",s):
        return None
    try:
        results = suggestions(s)
        if not results or len(results)>=20:
            return None
        found = set()
        for result in results:
            d = result["data"]
            if clean(d.get("street") or "") != match[1] or d.get("street_type")!="ул":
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
        if len(found)!=1:
            return None
        if any(clean(r["data"].get("street") or "")==match[1] and r["data"].get("street_type")=="ул"
               and clean(r["data"].get("house") or "")==match[2]
               and not r["data"].get("block") and r["data"].get("fias_level")=="8"
               and r["data"].get("fias_actuality_state")=="0" for r in results):
            return found.pop()
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return None
