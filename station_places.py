"""Local station geography snapshot, December 2026.

Sources:
- Moscow transport official MCD overview: https://t.mos.ru/mcd/about
- Current metro station list: https://ru.wikipedia.org/wiki/Список_станций_Московского_метрополитена
- MCD D1–D4 names: https://nowmoscow.ru/ru/transport/mcd
- MCC station list: https://nowmoscow.ru/ru/transport/mcc
- Moscow metro boundary update: https://transport.mos.ru/mostrans/all_news/131519
- MO stations/territories: https://mosoblpravo.ru/postanovlenie/2022/12/20/n-1408-47/
The station's locality is not an exact address. Cross-boundary stations are
deliberately unresolved because a job near either exit may be in either region.
"""
import re

MOSCOW = "Москва"

# Names, not route order. Include older names used in job posts.
METRO_MOSCOW = """
Бульвар Рокоссовского|Черкизовская|Преображенская площадь|Сокольники|Красносельская|Комсомольская|Красные Ворота|Чистые пруды|Лубянка|Охотный Ряд|Библиотека имени Ленина|Кропоткинская|Парк культуры|Фрунзенская|Спортивная|Воробьёвы горы|Университет|Проспект Вернадского|Юго-Западная|Тропарёво|Румянцево|Саларьево|Филатов Луг|Прокшино|Ольховая|Коммунарка|Потапово
Ховрино|Беломорская|Речной вокзал|Водный стадион|Войковская|Сокол|Аэропорт|Динамо|Белорусская|Маяковская|Тверская|Театральная|Новокузнецкая|Павелецкая|Автозаводская|Технопарк|Коломенская|Каширская|Кантемировская|Царицыно|Орехово|Домодедовская|Красногвардейская|Алма-Атинская
Пятницкое шоссе|Митино|Волоколамская|Строгино|Крылатское|Молодёжная|Кунцевская|Славянский бульвар|Парк Победы|Киевская|Смоленская|Арбатская|Площадь Революции|Курская|Бауманская|Электрозаводская|Семёновская|Партизанская|Измайловская|Первомайская|Щёлковская
Пионерская|Филёвский парк|Багратионовская|Фили|Кутузовская|Студенческая|Деловой центр|Москва-Сити|Александровский сад|Выставочная|Международная
Добрынинская|Павелецкая|Таганская|Курская|Комсомольская|Проспект Мира|Новослободская|Белорусская|Краснопресненская|Киевская|Парк культуры|Октябрьская
Медведково|Бабушкинская|Свиблово|Ботанический сад|ВДНХ|Алексеевская|Рижская|Проспект Мира|Сухаревская|Тургеневская|Китай-город|Третьяковская|Октябрьская|Шаболовская|Ленинский проспект|Академическая|Профсоюзная|Новые Черёмушки|Калужская|Беляево|Коньково|Тёплый Стан|Ясенево|Новоясеневская
Планерная|Сходненская|Тушинская|Спартак|Щукинская|Октябрьское поле|Полежаевская|Беговая|Улица 1905 года|Баррикадная|Пушкинская|Кузнецкий Мост|Китай-город|Таганская|Пролетарская|Волгоградский проспект|Текстильщики|Кузьминки|Рязанский проспект|Выхино|Лермонтовский проспект|Жулебино
Марксистская|Площадь Ильича|Авиамоторная|Шоссе Энтузиастов|Перово|Новогиреево|Минская|Ломоносовский проспект|Раменки|Мичуринский проспект|Озёрная|Говорово|Солнцево|Боровское шоссе|Новопеределкино|Рассказовка|Пыхтино|Аэропорт Внуково
Алтуфьево|Бибирево|Отрадное|Владыкино|Петровско-Разумовская|Тимирязевская|Дмитровская|Савёловская|Менделеевская|Цветной бульвар|Чеховская|Боровицкая|Полянка|Серпуховская|Тульская|Нагатинская|Нагорная|Нахимовский проспект|Севастопольская|Чертановская|Южная|Пражская|Улица Академика Янгеля|Аннино|Бульвар Дмитрия Донского
Физтех|Лианозово|Яхромская|Селигерская|Верхние Лихоборы|Окружная|Петровско-Разумовская|Фонвизинская|Бутырская|Марьина Роща|Достоевская|Трубная|Сретенский бульвар|Чкаловская|Римская|Крестьянская застава|Дубровка|Кожуховская|Печатники|Волжская|Люблино|Братиславская|Марьино|Борисово|Шипиловская|Зябликово
Савёловская|Петровский парк|ЦСКА|Хорошёвская|Народное Ополчение|Мнёвники|Терехово|Кунцевская|Давыдково|Аминьевская|Мичуринский проспект|Проспект Вернадского|Новаторская|Воронцовская|Зюзино|Каховская|Варшавская|Каширская|Кленовый бульвар|Нагатинский Затон|Печатники|Текстильщики|Нижегородская|Авиамоторная|Лефортово|Электрозаводская|Сокольники|Рижская|Марьина Роща
Улица Старокачаловская|Улица Скобелевская|Бульвар Адмирала Ушакова|Улица Горчакова|Бунинская аллея|Лесопарковая|Битцевский парк
Нижегородская|Стахановская|Окская|Юго-Восточная|Косино|Улица Дмитриевского|Лухмановская|Некрасовка
ЗИЛ|Крымская|Академическая|Вавиловская|Новаторская|Университет Дружбы Народов|Генерала Тюленева|Тютчевская|Корниловская|Коммунарка|Новомосковская
Шелепиха|Звенигородская|Народное Ополчение|Бульвар Генерала Карбышева|Деловой центр
"""

MCC_MOSCOW = """
Окружная|Владыкино|Ботанический сад|Ростокино|Белокаменная|Бульвар Рокоссовского|Локомотив|Измайлово|Соколиная Гора|Шоссе Энтузиастов|Андроновка|Нижегородская|Новохохловская|Угрешская|Дубровка|Автозаводская|ЗИЛ|Верхние Котлы|Крымская|Площадь Гагарина|Лужники|Кутузовская|Москва-Сити|Шелепиха|Хорошёво|Зорге|Панфиловская|Стрешнево|Балтийская|Коптево|Лихоборы
"""

MCD_MOSCOW = """
Марк|Лианозово|Бескудниково|Дегунино|Окружная|Петровско-Разумовская|Тимирязевская|Савёловская|Белорусская|Беговая|Москва-Сити|Фили|Славянский бульвар|Кунцевская|Рабочий Посёлок|Сетунь
Волоколамская|Трикотажная|Тушинская|Щукинская|Стрешнево|Красный Балтиец|Гражданская|Дмитровская|Марьина Роща|Рижская|Площадь Трёх Вокзалов|Курская|Москва-Товарная|Калитники|Новохохловская|Текстильщики|Печатники|Люблино|Депо|Перерва|Курьяново|Москворечье|Царицыно|Покровское|Красный Строитель|Бутово|Щербинка|Остафьево
Зеленоград-Крюково|Малино|Молжаниново|Ховрино|Грачёвская|Моссельмаш|Лихоборы|Петровско-Разумовская|Останкино|Митьково|Электрозаводская|Сортировочная|Авиамоторная|Андроновка|Перово|Плющево|Вешняки|Выхино|Косино
Крёкшино|Санино|Кокошкино|Толстопальцево|Внуково|Мичуринец|Переделкино|Солнечная|Мещёрская|Очаково|Аминьевская|Матвеевская|Минская|Поклонная|Кутузовская|Москва-Сити|Белорусская|Савёловская|Марьина Роща|Рижская|Площадь Трёх Вокзалов|Курская|Серп и Молот|Нижегородская|Чухлинка|Кусково|Новогиреево|Новопеределкино
"""

# Group by actual locality, not municipality/nearest city. Settlements are
# valid explicit Podmoskovye choices and are not silently mapped to the district city.
MCD_SUBURBS = {
    "Лобня": "Лобня",
    "Долгопрудный": "Шереметьевская|Хлебниково|Водники|Долгопрудная",
    "Немчиновка": "Немчиновка",
    "Одинцово": "Баковка|Одинцово",
    "Нахабино": "Нахабино",
    "Аникеевка": "Аникеевка",
    "Красногорск": "Опалиха|Красногорская|Павшино",
    "Битца": "Битца",
    "Подольск": "Силикатная|Подольск",
    "Химки": "Фирсановская|Сходня|Подрезково|Химки|Левобережная",
    "Люберцы": "Люберцы|Панки",
    "Томилино": "Томилино",
    "Красково": "Красково",
    "Малаховка": "Малаховка",
    "Удельная": "Удельная",
    "Быково": "Быково",
    "Ильинский": "Ильинская",
    "Жуковский": "Отдых",
    "Кратово": "Кратово|Есенинская",
    "Раменское": "Фабричная|Раменское|Ипподром|Есенинская",
    "Апрелевка": "Апрелевка|Победа",
    "Лесной Городок": "Лесной Городок",
    "Реутов": "Реутов",
    "Балашиха": "Никольское|Салтыковская|Кучино|Ольгино|Железнодорожная",
}
METRO_SUBURBS = {"Красногорск": "Мякинино"}
# Cross-boundary or locality ambiguous enough that the nearest station alone is not sufficient.
BORDER_METRO = "Котельники|Новокосино"
BORDER_MCD = "Новодачная|Сколково|Пенягино|Новоподрезково|Ухтомская"

def normalize(text):
    return re.sub(r"\s+"," ",re.sub(r"[-‐‑–—]"," ",(text or "").lower().replace("ё","е"))).strip()

def _names(s):
    return [x.strip() for x in re.split(r"[|\n]",s) if x.strip()]

# name -> (canonical spelling, set of possible city values); None is unresolved.
DIRECTORY = {}
def _add(names, city):
    for name in _names(names):
        key=normalize(name)
        if key not in DIRECTORY:
            DIRECTORY[key]=[name,set()]
        DIRECTORY[key][1].add(city)

for group in (METRO_MOSCOW,MCC_MOSCOW,MCD_MOSCOW):
    _add(group,MOSCOW)
for city,names in MCD_SUBURBS.items():
    _add(names,city)
for city,names in METRO_SUBURBS.items():
    _add(names,city)
for group in (BORDER_METRO,BORDER_MCD):
    _add(group,None)

ALIASES={
    "Народного Ополчения":"Народное Ополчение", "Трёх вокзалов":"Площадь Трёх Вокзалов",
    "Каланчёвская":"Площадь Трёх Вокзалов", "Тестовская":"Москва-Сити",
    "Кунцево":"Кунцевская", "Савёловский вокзал":"Савёловская", "Белорусский вокзал":"Белорусская",
    "Курский вокзал":"Курская", "Крюково":"Зеленоград-Крюково", "Люберцы-1":"Люберцы",
    "Фирсановка":"Фирсановская", "Железнодорожный":"Железнодорожная",
    "1905 года":"Улица 1905 года", "Ул. 1905 года":"Улица 1905 года",
    "Аэропорт":"Аэропорт", "Рязановская":"Остафьево", "Можайская":"Кунцевская",
}
for alias,canonical in ALIASES.items():
    if normalize(canonical) in DIRECTORY:
        DIRECTORY[normalize(alias)]=DIRECTORY[normalize(canonical)]

SUBURBAN_LOCALITIES = set(MCD_SUBURBS)|set(METRO_SUBURBS)
LOCALITIES_BY_NORM = {normalize(x):x for x in SUBURBAN_LOCALITIES}

# Exact longest catalog name; do not use approximate/fuzzy matching.
NAME_RE = re.compile(r"(?:"+"|".join(re.escape(x) for x in sorted(DIRECTORY,key=len,reverse=True))+r")(?![\w])")
PREFIX = re.compile(
    r"(?<![\w/])(?:(?:мцд(?:\s*[-–—]?\s*(?:[dд]\s*[-–—]?\s*)?[1-4])?|мцк|метро|станция|платформа|[dд]\s*[-–—]?\s*[1-4])(?=\s|[«\":]|$)|ст\.\s*м\.|м\.|ст\.)\s*:?\s*[«\"]?", re.I)
SUBURB_UNKNOWN = "Московская область"

def _resolve(values):
    if not values or None in values:
        return None
    if len(values)==1:
        return next(iter(values))
    if MOSCOW not in values:
        return SUBURB_UNKNOWN
    return None

def city_for_station(name):
    entry=DIRECTORY.get(normalize(name))
    return _resolve(entry[1]) if entry else None

def scan(text, *, multiple=False):
    """Return catalog station names, inferred locality (only when unambiguous), and text with station references masked."""
    # Use a length-preserving normalization so removal positions still match original text.
    original=text or ""
    normalized=re.sub(r"[-‐‑–—]"," ",original.lower().replace("ё","е"))
    names=[]; cities=[]; spans=[]
    found=False
    ambiguous_locality=False
    for prefix in PREFIX.finditer(original):
        found=True
        if any(start<=prefix.start()<end for start,end in spans):
            continue
        pos=prefix.end()
        if PREFIX.match(original,pos):
            # "станция МЦД-1 ..." or "станция метро ..." is one reference,
            # not an unknown station followed by a second one.
            continue
        # Spaces within a catalog name can be ordinary, non-breaking or repeated.
        remainder=normalized[pos:]
        compact=re.sub(r"\s+"," ",remainder)
        m=NAME_RE.match(compact)
        if m:
            key=m.group()
            # Map compact match length to original span.
            pattern=re.compile(re.escape(key).replace(r"\ ",r"\s+"))
            actual=pattern.match(remainder)
            if actual:
                name,values=DIRECTORY[key]
                names.append(name)
                cities.append(_resolve(values))
                end=pos+actual.end()
                spans.append((prefix.start(),end))
                while True:
                    sep=re.match(r"\s*(?:[,;/]|\b(?:и|или)\b)\s*",original[end:],re.I)
                    if not sep: break
                    p2=end+sep.end()
                    if PREFIX.match(original,p2): break
                    rest=normalized[p2:]
                    c2=NAME_RE.match(re.sub(r"\s+"," ",rest))
                    if not c2: break
                    k2=c2.group()
                    a2=re.compile(re.escape(k2).replace(r"\ ",r"\s+")).match(rest)
                    if not a2: break
                    e2=p2+a2.end()
                    # A settlement followed by a street/address is an explicit city, not a second station.
                    if k2 in LOCALITIES_BY_NORM and re.match(r"\s*[,;]?\s*(?:ул\.|улиц\w*|пр-т|проспект|шоссе|д\.|дом)",original[e2:],re.I):
                        break
                    # Don't accept a name merely as the start of another phrase.
                    if not re.match(r"\s*(?:[,;/]|\b(?:и|или)\b|[»\"]?(?:$|\n))",original[e2:],re.I):
                        break
                    name2,values2=DIRECTORY[k2]
                    if k2 in LOCALITIES_BY_NORM:
                        ambiguous_locality=True
                    names.append(name2); cities.append(_resolve(values2))
                    spans.append((end,e2))
                    end=e2
                continue
        # Unknown station name: keep its visible name, but do not infer Moscow.
        tail=re.split(r"[,;\n·]",original[pos:],maxsplit=1)[0].strip("«»\" ")
        if tail:
            names.append(tail[:65])
        cities.append(None)
        end=pos+len(re.split(r"[,;\n·]",original[pos:],maxsplit=1)[0])
        spans.append((prefix.start(),end))
    masked=list(original)
    for start,end in spans:
        masked[start:end]=" "*(end-start)
    inferred=cities[0] if cities and cities[0] and all(c==cities[0] for c in cities) else None
    if multiple:
        # A bare settlement after a station may describe the address rather than
        # another branch. Keep the existing question in that ambiguous case.
        resolved=list(dict.fromkeys(cities)) if cities and all(cities) else []
        if len(resolved)>1 and (ambiguous_locality or SUBURB_UNKNOWN in resolved):
            resolved=[]
        return list(dict.fromkeys(names)), resolved, "".join(masked), found
    return list(dict.fromkeys(names)), inferred, "".join(masked), found
