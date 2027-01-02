"""Посты через бота: исходный текст с кнопкой или вакансия в формате канала.
Бот показывает превью перед публикацией.

- Текст переписывает YandexGPT (ключи те же, что у подборки). Контакты в нейросеть не уходят:
  бот вынимает их сам и добавляет в конце строкой «📩 Отклик: …».
- Без ключа YandexGPT — текст остаётся как есть, но без чужих хэштегов, ссылок на каналы и подписей.
- Фото из исходного поста по умолчанию НЕ берём (кнопка «🖼 С фото» включает).
- Режим POST_MODE в /etc/ddbot.env: on (по умолчанию) / off.
"""
import html
import http.client
import json
import logging
import os
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit

import invite as IV
import vacancy_guard
import podbor as PB
import texts as T

log = logging.getLogger("ddbot")
B = None   # модуль bot, задаётся в init()

MODE = os.environ.get("POST_MODE", "on").strip().lower()
MODEL = os.environ.get("YANDEX_POST_MODEL", "").strip() or PB.YC_MODEL
FOOTER = ("📝 Ищешь работу? Оставь анкету: t.me/delaijobchat\n"
          "💼 Разместить вакансию: t.me/delaidelojob?direct")
VACANCY_LABELS = "📝 Оставить анкету\n💼 Разместить вакансию"
TEXT_MAX, CAPTION_MAX = 4096, 1024
MIN_LEN = 60     # короче — это не вакансия, а обычное сообщение боту


def init(bot):
    global B
    B = bot


def enabled():
    return MODE != "off"


# ---------- черновик ----------

def _get(con, uid):
    r = con.execute("SELECT value FROM state WHERE key=?", (f"post:{uid}",)).fetchone()
    try:
        return json.loads(r["value"]) if r else {}
    except ValueError:
        return {}


def _set(con, uid, d):
    if d:
        if d.get("wait") not in ("edit", "details"):
            d.pop("detail_edit", None)
        con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (f"post:{uid}", json.dumps(d, ensure_ascii=False)))
    else:
        con.execute("DELETE FROM state WHERE key=?", (f"post:{uid}",))
    con.commit()


def waiting_edit(con, uid):
    return _get(con, uid).get("wait") == "edit"


# ---------- разбор исходника ----------

TG_LINK_RE = re.compile(r"(?:https?://)?t\.me/(\+?[A-Za-z0-9_]+)", re.I)
NICK_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9_]{4,32})")
# мобильные (9xx, можно без +7/8) и городские с +7/8 (495, 499, 498…)
PHONE_RE = re.compile(r"(?<!\d)(?:(?:\+\s?7|8)[\s\-(]*\(?\d{3}\)?|\(?9\d{2}\)?)[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
TG_SERVICE = {"joinchat", "addlist", "addstickers", "addemoji", "share", "proxy", "socks", "iv", "boost", "c", "s"}
MAIL_RE = re.compile(r"[\w.\-]+@[\w\-]+\.[A-Za-z.]{2,}")
WA_RE = re.compile(r"(?:https?://)?wa\.me/\+?\d+", re.I)
# строки-«подвалы» чужих каналов
PROMO_LINE_RE = re.compile(r"подпис|наш канал|ещё вакансии|еще вакансии|больше вакансий|разместить ваканс|"
                           r"реклам|предложк|по вопросам размещ|чат соискател|оставь анкету|оставить анкету",
                           re.I)


def source_of(msg):
    """Откуда переслано: (username канала/чата в нижнем регистре или '', название)."""
    o = msg.get("forward_origin") or {}
    chat = o.get("chat") or o.get("sender_chat") or msg.get("forward_from_chat") or {}
    return (chat.get("username") or "").lower(), chat.get("title") or o.get("sender_user_name") or ""


def contacts(text, skip=()):
    """Телефоны, почта, WhatsApp и @ники/ссылки на людей. Ник канала-источника и наш — пропускаем."""
    skip = {s.lower() for s in skip if s}
    out, bots = [], []

    def key(x):
        d = re.sub(r"\D", "", x)
        return d[-10:] if len(d) >= 10 and not x.startswith("@") else x.lower()

    def add(x):
        if x and key(x) not in {key(o) for o in out}:   # «8-977-…» и «+7 (977) …» — один номер
            out.append(x)

    for m in PHONE_RE.finditer(text):
        ph = re.sub(r"^\+\s+7", "+7", re.sub(r"\s+", " ", m.group(0)).strip())
        add("+7 " + ph if re.match(r"\(?9", ph) else ph)       # «925 722 0406» без кода — кликабельно с +7
    for m in WA_RE.finditer(text):
        add(m.group(0))
    for m in MAIL_RE.finditer(text):
        add(m.group(0))
    for m in list(NICK_RE.finditer(text)) + list(TG_LINK_RE.finditer(text)):
        nick = m.group(1)
        if nick.startswith("+") or nick.lower() in skip or nick.lower() in TG_SERVICE or len(nick) < 4 \
                or re.match(r"/\d", text[m.end():m.end() + 2]):
            continue   # инвайт-ссылки, источник, служебные t.me/joinchat, t.me/c/…, ссылки на посты
        if nick.lower().endswith("bot"):
            bots.append("@" + nick)   # бот-отклик — только если других контактов нет
            continue
        add("@" + nick)
    if not out:
        for b in bots:
            add(b)
    return out


def norm_text(t):
    """Лишние надстрочные знаки («барной̆», «й» из «и» + U+0306) ломают слова — нейросеть их режет. Склеиваем
    в обычные буквы (NFC), оставшиеся одиночные знаки убираем."""
    import unicodedata
    t = unicodedata.normalize("NFC", t or "")
    return re.sub(r"[\u0300-\u036f]", "", t)


def clean(text, skip=()):
    """Убираем чужие хэштеги, ссылки на каналы и строки-подвалы. Контакты оставляем — их вынет contacts()."""
    text = norm_text(text)
    skip = {s.lower() for s in skip if s}
    lines = []
    for line in text.splitlines():
        low = line.lower()
        if PROMO_LINE_RE.search(line) or any(s and s in low for s in skip):
            continue
        line = B.HASHTAG_RE.sub("", line)
        line = TG_LINK_RE.sub(lambda m: "" if m.group(1).startswith("+") or m.group(1).lower() in skip
                              else m.group(0), line)
        lines.append(line.rstrip())
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


# Дополнительные хэштеги канала по должностям (после хэштега профессии)
EXTRA_TAGS = [
    (r"помо[щш]ни\w*\s+(?:кал[ьл]ян\w*|км\b)|#пкм\b|\bпкм\b|\bб[эе]к\b(?![\s-]*(?:офис|бар|энд|end))", "#пкм"),   # «бэк» — помощник кальянщика
    (r"универсал", "#универсал"),
    (r"менеджер(?!у|ом|а\b)|управляющ", "#менеджер"),
]


# должность → профессии (все, что есть в названии: «Бармен-бариста» → бармен и бариста)
TITLE_WORDS = [
    ("kalyan", r"кал[ьл]янщ|кал[ьл]ян+\w*\s+мастер|\bп?км\b|\bб[эе]к\b(?![\s-]*(?:офис|бар|энд|end))"),   # не «кальянной» — это место, не должность
    ("bar", r"бармен|бартендер|миксолог"),
    ("barista", r"бариста"),
    ("waiter", r"официант|раннер"),
    ("cook", r"повар|шеф|сушист|пицц|кондитер|пекар|заготовщ|кухн|кухон|гриль|шаурм"),
    ("hostess", r"хост[еэ]с|администратор|\bадмин"),
    ("staff", r"посудомо|уборщ|клинер|клининг|мойщ|техничк|хозперсонал"),
]


def title_tags(titles):
    """Хэштеги по названиям должностей от нейросети; порядок — как в названиях."""
    found = []
    for t in (titles or "").lower().splitlines():
        if re.search(r"менеджер|управляющ", t):
            continue   # «Управляющий кальянной» — только #менеджер
        if PB.STAFF_HEAD.match(t) and PB.heading_roles(t) == ["staff"] and not re.search(r"\b(?:повар|шеф|бариста|официант|бармен)\w*", t):
            if "staff" not in found:
                found.append("staff")
            continue
        hits = sorted((m.start(), k) for k, rx in TITLE_WORDS for m in [re.search(rx, t)] if m)
        for _, k in hits:
            if k not in found:
                found.append(k)
    return hashtags(titles or "", [B.PROF_TAGS[k] for k in found if k in B.PROF_TAGS], words=False)


def hashtags(text, tags=(), words=True):
    """Наши хэштеги: профессии (по хэштегам исходника и словам) + #км, #пкм, #универсал по должностям."""
    profs = PB.find_profs(text, list(tags), B.PROF_TAGS, use_words=words) or []
    out = [B.PROF_TAGS[p] for p in profs if p in B.PROF_TAGS]
    # #км — кальянный мастер (не помощник): убираем «помощник кальянного мастера» и ищем мастера/кальянщика
    rest = re.sub(r"(?:помо[щш]ни\w*|\bб[эе]к\b(?![\s-]*(?:офис|бар|энд|end)))\s+(?:кал[ьл]ян\w*(?:\s+мастер\w*)?|км\b)", " ", text or "", flags=re.I)
    if "#км" not in out and re.search(r"кал[ьл]ян\w*\s+мастер|кальянщик|(?<!\w)#?км\b", rest, re.I):
        out.append("#км")
    for rx, tag in EXTRA_TAGS:
        if tag not in out and re.search(rx, text or "", re.I):
            out.append(tag)
    # администратор: #администратор вместо #хостес (подборка понимает оба), если хостес не упомянута отдельно
    if "#хостес" in out and re.search(r"администратор|\bадмин\b", text or "", re.I) \
            and not re.search(r"хост[еэ]с", text or "", re.I):
        out[out.index("#хостес")] = "#администратор"
    # раннер — #раннер вместо #официант, если официант отдельно не упомянут
    if "#официант" in out and re.search(r"раннер", text or "", re.I) and not re.search(r"официант", text or "", re.I):
        out[out.index("#официант")] = "#раннер"
    # #кальянщик в канале не ставим: кальянные вакансии — #км / #пкм (подборка понимает их как кальянщика)
    if "#кальянщик" in out:
        out.remove("#кальянщик")
        if "#км" not in out and "#пкм" not in out:
            out.insert(0, "#км")
    return out


# ---------- переписывание ----------

GPT_SYSTEM = (
    "Ты редактор Telegram-канала вакансий HoReCa (Москва и МО). Разбери вакансию и перескажи СВОИМИ словами, "
    "коротко. Факты не меняй и не выдумывай, ничего не теряй из важного: ставка, проценты, чаевые, такси, "
    "средний доход, график и часы, когда выплаты, требования, обязанности, условия, скидки, обучение.\n"
    "Для женщины пиши «посудомойщица», не «посудомойка». Сохраняй строгость требований, все адреса и станции целиком. "
    "В списке мессенджеров Макс — MAX, не имя. Не склоняй название приложения. "
    "В pay укажи ставку и гарантированный минимум, не складывай их. В details отдельно сохрани "
    "ожидаемый доход с оговорками, оплату стажировки, премии и включены ли чаевые. Привязывай суммы к должности. "
    "Сохрани точные даты без заполнения промежутков, время сбора до смены, опыт и условия оформления медкнижки. "
    "Сохраняй частоту выплат, число приёмов пищи и отрицания. Не добавляй обязанностей от себя. "
    "Обучение новичков из раздела условий перенеси в perks, из обязанностей — в details. "
    "«По себесу» означает «по себестоимости». Сохрани, что именно так предлагают, отдельно от выплат и бесплатных позиций. "
    "Если указаны две станции через дробь, сохрани обе и привяжи время в пути к указанной станции. "
    "Ответь ТОЛЬКО JSON:\n"
    '{"venue": название заведения как в тексте или null,\n'
    ' "place": "город, м. Станция, улица, дом" — только указанные части адреса, или null,\n'
    ' "positions": [ — каждая должность ОТДЕЛЬНЫМ объектом, даже если их в посте несколько\n'
    '   {"title": "Кальянный мастер" — должность с большой буквы, без «требуется»,\n'
    '    "pay": "2 000 ₽ за смену + 10% + чай" — коротко, только деньги, или null,\n'
    '    "schedule": "2/2, 3/3 · 13:00–02:00, пт–сб до 04:00"; подмена / разовая смена — ДАТА первой: «1 декабря · 12:00–00:00»; или null,\n'
    '    "details": ["обязанности и условия этой должности: до 6 пунктов, каждый — одна конкретная мысль до 70 '
    'знаков; каждую ставку с условием по опыту, обучению или аттестации укажи отдельно и точно; средний доход — только если в тексте есть цифра; без ярлыков и общих фраз; график НЕ повторяй"],\n'
    '    "requirements": ["ВСЕ требования к кандидату из текста, коротко: «18+», «опыт от года», '
    '«пунктуальность» — до 6 штук, до 40 знаков каждое; если прямо сказано, что опыт НЕ нужен или учат с нуля — ПЕРВЫМ пунктом '
    '«опыт не обязателен» / «научим с нуля»"]}],\n'
    ' "perks": ["до 4 общих плюсов, сначала компенсации с ограничениями, обучение объедини в один короткий пункт без повторов. Только из текста: такси, выплаты раз в 2 недели, скидки, обучение '
    '— до 60 знаков"],\n'
    ' "highlight": ["1–2 самых цепляющих для соискателя плюса из текста, до 30 знаков каждый: «такси после '
    'закрытия», «рост до кальянного мастера», «бесплатное питание», «научим с нуля», «еженедельные выплаты», «оформление '
    'по ТК». Про опыт — только «научим с нуля» или «можно без опыта» и только если так в тексте. '
    'Сохраняй лимиты и условия. Для нескольких должностей только общие плюсы, остальные в details своей должности. НЕ ставка и НЕ график. Ничего особенного нет — пустой список []"],\n'
    ' "contact_note": "как откликаться БЕЗ номеров и ников: что прислать (о себе, опыт, фото), мессенджер, имя, '
    'пометка — если в тексте это есть" или null}\n'
    "Никогда не пиши «не указано», «нет данных» и т. п. — чего нет в тексте, того просто нет. "

    "Не добавляй типовые обязанности, график, сроки выплат или средний доход от себя. "
    "Не пиши «нет требований», если их не перечислили. Не повторяй график и оплату в обязанностях. "
    "У каждого процента сохраняй базу начисления и ограничения конкретной должности. "
    "Не путай оплату за смену с выплатой после смены, доплату с уже включённой суммой. "
    "Сохраняй номер в названии заведения, названия площадок, даты начала и конца подработки. "
    "Метро, до которого есть развоз, не добавляй в адрес работы. "
    "Требования к полу, внешности, национальности и гражданству не пиши вообще. "
    "Пиши числа с пробелом в тысячах (2 000), «₽» вместо «рублей». Без эмодзи, без markdown, без контактов, "
    "ссылок, хэштегов и названий других каналов."
)

PROF_EMOJI = {"kalyan": "💨", "bar": "🍸", "barista": "☕", "waiter": "🍽", "cook": "👨‍🍳", "hostess": "🛎",
              "staff": "🧹"}


class RewriteError(Exception):
    """Без текста вакансии или служебных данных в сообщении."""


def _gpt(messages, max_tokens="1200", temperature=0.3):
    if not (PB.YC_KEY and PB.YC_FOLDER):
        raise RewriteError("Не настроен доступ к YandexGPT")
    body = {"modelUri": f"gpt://{PB.YC_FOLDER}/{MODEL}",
            "completionOptions": {"stream": False, "temperature": temperature, "maxTokens": max_tokens},
            "messages": messages}
    c = None
    try:
        c = http.client.HTTPSConnection("llm.api.cloud.yandex.net", timeout=40)
        c.request("POST", "/foundationModels/v1/completion", body=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json", "Authorization": f"Api-Key {PB.YC_KEY}",
                           "x-folder-id": PB.YC_FOLDER})
        r = c.getresponse()
        raw = r.read().decode()
        if r.status != 200:
            reason = {401: "Ошибка авторизации", 403: "Нет доступа", 429: "Лимит запросов"}.get(r.status, "Ошибка запроса")
            raise RewriteError(f"{reason} YandexGPT (HTTP {r.status})")
        alt = json.loads(raw)["result"]["alternatives"][0]
        if "FILTER" in str(alt.get("status", "")):
            raise RewriteError("YandexGPT отклонил запрос")
        return alt["message"]["text"]
    except RewriteError:
        raise
    except TimeoutError as exc:
        raise RewriteError("Истекло время ожидания YandexGPT") from exc
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise RewriteError("Не удалось разобрать ответ YandexGPT") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise RewriteError("Ошибка связи с YandexGPT") from exc
    finally:
        if c is not None:
            c.close()


def gpt_rewrite(text):
    """Вакансия → поля или RewriteError."""
    out = _gpt([{"role": "system", "text": GPT_SYSTEM},
                {"role": "user", "text": PHONE_RE.sub("[контакт]", PB.strip_contacts(text))[:3500]}])
    if not isinstance(out, str) or not out.strip():
        raise RewriteError("Пустой ответ YandexGPT")
    if re.match(r"(?i)^\s*(?:извините[,! ]+)?я не могу (?:обсуждать|ответить|помочь)", out):
        raise RewriteError("YandexGPT отказался переписывать вакансию")
    g = PB.extract_json(out)
    if not isinstance(g, dict):
        raise RewriteError("YandexGPT вернул текст вместо данных вакансии")
    if not isinstance(g.get("positions"), list) or not g["positions"] or not all(
            isinstance(item, dict) and _s(item.get("title")) for item in g["positions"]):
        raise RewriteError("YandexGPT не указал должности")
    return g


def _s(v, limit=120):
    """Строка из поля нейросети: без контактов, хэштегов, markdown; пустое — ''."""
    if not isinstance(v, str):
        return ""
    v = PHONE_RE.sub("", PB.CONTACT_RE.sub("", v)).replace("[контакт]", "")
    v = B.HASHTAG_RE.sub("", re.sub(r"\*\*|__|`", "", v))
    v = re.sub(r"\s+", " ", v).strip(" .;,—-")
    return v[:limit].rstrip() if v.lower() not in ("null", "none", "нет") else ""


TITLE_PAY_RE = re.compile(r"\s+[-–—]\s+(?=(?:зп|з/п|зарплат|оплат|доход|ставк)\w*)", re.I)
EMPTY_RE = re.compile(r"не\s+(?:указан|уточн|сказан|оговор)|нет\s+данных|неизвестн", re.I)


def _words(x):
    return {w for w in re.findall(r"[а-яёa-z0-9]{3,}", (x or "").lower())}


def _dup(a, b):
    """Пункт почти повторяет другой (график и «График плавающий…»)."""
    # Shared words alone cannot establish equivalence for material terms.
    if re.fullmatch(r"опыт работы", a, re.I) and re.fullmatch(r"опыт работы обязателен", b, re.I):
        return True
    if re.search(r"₽|%|опыт|такси|книжк|стажиров|компенсац|гарант|обязател|только|если |после |\bруб|\d+:\d+|\d+\.\d+", a, re.I):
        def terms(value):
            return re.sub(r"\s+", " ", value.casefold().strip(" •.,;"))
        return terms(a) == terms(b)
    if re.findall(r"\d+", a) and re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return False
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6


def _times(x):
    return set(re.findall(r"\d{1,2}:\d{2}", x or ""))


def _age(x):
    m = re.search(r"(\d{2})\s*\+|от\s*(\d{2})\s*лет", x or "", re.I)
    return (m.group(1) or m.group(2)) if m else None


GENDER_RE = re.compile(r"девуш|\bпарн(?:я|ей|и|ем)?\b|мужчин|женщин|\bмуж(?:ск|\.)|\bжен(?:ск|\.)", re.I)


FEM_RE = re.compile(r"девуш|женщин|\bжен(?:ск|\.)", re.I)
MAS_RE = re.compile(r"\bпарн(?:я|ей|и|ем)?\b|мужчин|\bмуж(?:ск|\.)", re.I)


def gender_only(x):
    """Пункт про один пол («ищем девушку», «только парни»); оба пола («коллектив девушек и парней») — не требование."""
    return isinstance(x, str) and bool(FEM_RE.search(x)) != bool(MAS_RE.search(x))


def drop_gender(g):
    """Требования к полу в вакансии указывать нельзя (закон о занятости) — убираем такие пункты. → что убрали."""
    cut = []
    for p in [g] + [x for x in (g.get("positions") or []) if isinstance(x, dict)]:
        for k in ("details", "requirements", "perks", "highlight"):
            v = p.get(k)
            if isinstance(v, list):
                cut += [x for x in v if gender_only(x)]
                p[k] = [x for x in v if not gender_only(x)]
    return cut


CITIZEN_RE = re.compile(r"гражданств|\bграждан\w*|\bРФ\b|\bРБ\b|\bСНГ\b|кыргыз|киргиз|узбек|таджик|казах|"
                        r"армени|беларус|славян|национальн", re.I)


def _citizen(y):
    return CITIZEN_RE.search(re.sub(r"(?:\bпо\s+)?\bТК\s+РФ\b|трудов\w*\s+кодекс\w*(?:\s+РФ)?", "", y, flags=re.I))


def drop_citizen(g):
    """Требования к гражданству/национальности в объявлении не пишем (нейросети тоже запрещено, но она иногда
    пропускает): из пункта убираем только эту часть — «опыт от года, СТРОГО РФ / Кыргызстан» → «опыт от года»."""
    cut = []
    for p in [g] + [x for x in (g.get("positions") or []) if isinstance(x, dict)]:
        for k in ("details", "requirements", "perks", "highlight"):
            v = p.get(k)
            if not isinstance(v, list):
                continue
            out = []
            for x in v:
                if not isinstance(x, str) or not _citizen(x):
                    out.append(x)
                    continue
                keep = [y.strip() for y in re.split(r"[,;]", x) if y.strip() and not _citizen(y)]
                cut.append(x)
                if keep:
                    out.append(", ".join(keep))
            p[k] = out
    return cut


METRO_SRC_RE = re.compile(r"(?:\bм\.|\bметро)[ \t]*«?([А-ЯЁ][А-Яа-яЁё\-]*(?:[ \-][А-ЯЁ0-9][А-Яа-яЁё\-]*)?)")


def _clean_place(value):
    """Remove only standalone missing address components, keeping real names."""
    if not re.search(r"(?i)\b(?:null|none)\b", value):
        return value
    groups = []
    for group in value.split(";"):
        parts = [s.strip() for s in group.split(",") if s.strip()
                 and s.strip().lower() not in ("null", "none")]
        if parts:
            groups.append(", ".join(parts))
    return "; ".join(groups)


def _clean_location_lines(text):
    if not re.search(r"(?i)\b(?:null|none)\b", text):
        return text
    def clean(m):
        place = _clean_place(m[1])
        return "📍 " + place + m[2] if place else ""
    return re.sub(r"(?m)^📍[ \t]+([^\n]*\b(?:null|none)\b[^\n]*)(\n|$)", clean, text, flags=re.I)


def add_metro(g, src):
    """Нейросеть потеряла метро («м. ЗИЛ — 7 мин пешком») — берём станцию из исходника."""
    place = _clean_place(_s(g.get("place"), 400))
    if re.search(r"\bм\.|метро", place, re.I):
        return g
    # A line break may introduce a station, or the next unrelated heading.
    src = re.sub(r"(\bметро)[ \t]*\n[ \t]*(?=[А-ЯЁ][^\n]{0,40}🚇)", r"\1 ", src or "")
    src = re.sub(r"(\bметро)[ \t]*\n[ \t]*([А-ЯЁ][а-яё-]+)",
                 lambda m: m[1]+" "+m[2] if re.search(r"\b"+re.escape(m[2])+r"\b",place,re.I) else m[0],
                 src or "")
    # A drop-off point is not a workplace. Keep a station mentioned separately.
    m = next((m for m in METRO_SRC_RE.finditer(src)
              if not re.search(r"(?i)(?:развоз\w*|такси|трансфер\w*|довоз\w*)[^.;\n]{0,55}\b(?:до|от|к|на)\s*$",
                               src[max(0, m.start()-80):m.start()])), None)
    if m:
        st = m.group(1).strip(" -")
        suffix = re.match(r"[ \t]+(бульвар|ряд|площадь|проспект|улица|парк|шоссе)\b", src[m.end():], re.I)
        if suffix and " " not in st:
            st += " " + suffix[1].lower()
        if re.search(r"(?<!\w)" + re.escape(st) + r"(?!\w)", place, re.I):
            g["place"] = re.sub(r"(^|,\s*)" + re.escape(st) + r"(?=,|$)", lambda m: m[1] + "м. " + st,
                                place, count=1, flags=re.I)
            return g
        place = re.sub(r"^Москва,\s*", "", place)
        g["place"] = f"м. {st}" + (f", {place}" if place and place.lower() != "москва" else "")
    return g


VENUE_TYPES = {"кафе", "бар", "бистро", "ресторан", "ресторанчик", "кофейня", "кофейню", "лаунж", "лаунж-бар",
               "кальянная", "кальянную", "заведение", "столовая", "пекарня", "пиццерия", "паб", "гастробар", "клуб",
               "отель", "кулинария", "фудкорт", "суши-бар", "караоке", "стейк-хаус", "чайхана", "шашлычная"}


def generic_venue(v):
    """«небольшое бистро», «уютный ресторан» — описание, а не название: в 📍 не ставим."""
    w = re.sub(r"[«»\"'„“”]", "", v or "").split()
    if not w or any(x[:1].isupper() or re.match(r"[A-Za-z0-9]", x) for x in w):
        return False
    return any(x.lower().strip(".,") in VENUE_TYPES for x in w)


def _contact_purpose(note, src, conts):
    """Restore an explicit request for details only for the same single contact."""
    if len(conts or []) != 1 or "за подробностями" not in (src or "").casefold():
        return note
    matches = re.findall(
        r"^[^\w@]*(за подробностями ((?:на)?пиши(?:те)? ([А-ЯЁ][а-яё-]+)))"
        r"[ \t:—–-]+(@[a-z0-9_]+)[ \t.!]*$", src, re.I | re.M)
    if len(matches) != 1:
        return note
    phrase, instruction, name, handle = matches[0]
    if handle.casefold() != conts[0].casefold():
        return note
    if not note or note.casefold() in (name.casefold(), instruction.casefold()):
        return phrase
    if note.casefold().startswith(instruction.casefold() + ","):
        return "за подробностями " + note
    return note


def clean_note(n):
    """Хвост «как откликаться» после вырезанного номера/ника: «пиши: (Telegram). НЕ ЗВОНИТЬ!» → «пиши в Telegram,
    не звонить»; «напиши . В сообщении укажи…» → «в сообщении укажи…»."""
    if not n:
        return n
    n = re.sub(r"\[\s*(?:контакт|ник|телефон|номер)\w*\s*\]", "", n, flags=re.I)     # «Telegram [контакт]/[контакт]»
    n = re.sub(r"\s*/\s*(?=[(),.;:]|$)|(?<=[(:,])\s*/\s*", " ", n)                    # висячие «/» после вырезанных ников
    n = re.sub(r"\(\s*\)", "", n)
    n = re.sub(r"\(\s*(telegram|телеграм\w*|tg|тг|whatsapp|ватсап\w*|max|макс)\s*\)", r"в \1", n, flags=re.I)
    n = re.sub(r"\b((?:на)?пиш\w*)\s*[:]\s*(?=в\s)", r"\1 ", n, flags=re.I)
    n = re.sub(r"\b((?:на)?пи[шс]\w*)\s*:?\s+(?=(?:telegram|телеграм\w*|tg|тг|whatsapp|ватсап\w*)\b)", r"\1 в ", n, flags=re.I)
    n = re.sub(r"\(\s*\+\s*", "(", n)          # «(+ опыт…)» → «(опыт…)»
    n = re.sub(r"^\s*(?:telegram|телеграм\w*|tg|тг)\s*:\s*(?=\S)", "", n, flags=re.I)   # «Telegram: пишите…» — ник уже есть
    n = re.sub(r"(?i)(telegram|whatsapp)\s*:\s*телефон\s*:\s*", r"\1, ", n)
    n = re.sub(r"\s+([.,;:!?])", r"\1", n)
    n = re.sub(r"^((?:на)?пиш\w*|звони\w*)[.:!]+\s*(?=[А-ЯЁA-Z])", "", n, flags=re.I)   # висячее «напиши.»
    n = re.sub(r"\b(?:[А-ЯЁ]{2,}\s+)*[А-ЯЁ]{4,}(?:\s+[А-ЯЁ]{2,})*\b", lambda m: m.group().lower(), n)   # капслок
    n = re.sub(r"([.,;:])\s*[.,;:]+", r"\1", n)
    n = re.sub(r"\.\s+(?=[а-яё])", ", ", n)          # «… Telegram. не звонить» → «… Telegram, не звонить»
    return n.strip(" .,;:!")


NOTE_LABEL_RE = re.compile(r"^(?:для связи|связь|контакт\w*|(?:номер\s+)?телефон\w*|тел|телеграм\w*|telegram|tg|тг|"
                           r"whatsapp|ватсап\w*|вотсап\w*|max|макс|почта|e-?mail)\s*[:.]?$", re.I)


def _note_parts(n):
    """Части «что прислать»: по запятым и концам предложений вне скобок."""
    return _top_split(n, r"\s*[;,]\s*|\.\s+(?=[А-ЯЁA-Z])")


NOTE_WORDS = {"для", "связи", "связь", "контакт", "контакты", "контактов", "телефон", "телефону", "телефона", "тел",
              "номер", "телеграм", "телеграмм", "телеграму", "телеграмм", "telegram", "tg", "тг", "whatsapp", "ватсап",
              "вотсап", "max", "макс", "почта", "email", "e-mail", "и", "или", "по"}


def _label_only(x):
    """«Телеграм», «телефон — для связи», «Для связи: телефон, телеграм» — подписи без содержимого."""
    w = [y for y in re.split(r"[\s:—\-–/]+", x.lower().strip(" .:")) if y]
    return bool(w) and all(y in NOTE_WORDS for y in w)


def cut_note(n, limit=140):
    """Отклик: убираем подписи без содержимого («телефон:», «телеграм:» — номер и ник уже вынуты) и режем
    по целым пунктам, а не посреди слова («фотографии, теле)»)."""
    if not n:
        return n
    parts = [x for x in _note_parts(n) if x.strip() in ("MAX", "Макс") or ("MAX" in n and x.strip() in ("Telegram", "WhatsApp"))
             or (not NOTE_LABEL_RE.match(x.strip(" .:")) and not _label_only(x))]
    parts = [x if not k or x in ("Telegram", "WhatsApp") or re.match(r"[A-ZА-ЯЁ]{2}", x) or re.fullmatch(r"[А-ЯЁ][а-яё]+", x.strip()) else x[:1].lower() + x[1:]
             for k, x in enumerate(parts)]   # одно слово с заглавной — имя («Виолетта»), не трогаем
    out = ""
    for x in parts:
        nxt = (out + ", " + x) if out else x
        if len(nxt) > limit:
            break
        out = nxt
    if not out and parts:
        out = _cut(parts[0], limit)
    return out.strip(" .,;:")


def _cap(x):
    return x[:1].upper() + x[1:] if x else x


LABEL_RE = re.compile(r"^(?:(?:главн\w*|основн\w*)\s+)?(?:обязанност\w*|требовани\w*|что делать|кого ждём|кого ждем|условия|задачи|"
                      r"мы предлагаем|что даём|что даем|важно)\s*[:—-]\s*", re.I)


# общие фразы без фактов («доход зависит от количества смен»)
VAGUE_RE = re.compile(r"^доход\w*\s+(?:в месяц\s+)?зависит|^зарплата\s+зависит|^оплата\s+зависит", re.I)


def _cut(x, limit):
    """Обрезка по целому слову с «…»."""
    if len(x) <= limit:
        return x
    w = x[:limit].rsplit(" ", 1)[0].rstrip(" ,;—-").split()
    while len(w) > 1 and (w[-1].lower().strip(",;:(") in TAIL_WORDS or w[-1].count("(") > w[-1].count(")")):
        w.pop()              # без висячего «по…», «до…», «(обычно…»
    return " ".join(w).rstrip(" ,;—-") + "…"


def short_place(place, limit=70):
    """«Москва, Новомосковский административный округ, район Коммунарка, деревня Зимёнки, КП Антоновка,
    Садовая улица, 1, корп. 1» → «Москва, Коммунарка, КП Антоновка, Садовая ул., 1, корп. 1»."""
    if ";" in place or len(place) <= limit:
        return place
    parts = [x.strip() for x in place.split(",") if x.strip()]
    parts = [re.sub(r"^(?:район|деревня|посёлок|поселок|село|г\.|город)\s+", "", x, flags=re.I) for x in parts
             if not re.search(r"административн|\bокруг\b|поселени|\bобласть\b|\bр-н\b", x, re.I)]
    parts = [re.sub(r"\bулица\b", "ул.", x) for x in parts]
    parts = [re.sub(r"\s+район$", "", x) if len(x.split()) == 2 else x for x in parts]   # «Тверской район» → «Тверской»
    # что нельзя выкидывать: город (первый), улица и номер дома после неё, метро
    street = next((i for i, x in enumerate(parts) if i and STREET_RE.search(x)), None)
    keep = {0} | ({street} if street is not None else set()) | {i for i, x in enumerate(parts) if x.startswith("м. ")}
    if street is not None:
        keep |= {i for i in range(street + 1, min(street + 3, len(parts))) if HOUSE_RE.match(parts[i])}
    # сначала — «вход со двора», «2 этаж», «павильон 12», потом — середина (район, деревня, ТЦ)
    order = [i for i in reversed(range(len(parts))) if i not in keep and INSIDE_RE.search(parts[i])] + \
            [i for i in range(len(parts)) if i not in keep and not INSIDE_RE.search(parts[i])]
    drop = set()
    for i in order:
        if len(", ".join(x for j, x in enumerate(parts) if j not in drop)) <= limit:
            break
        drop.add(i)
    return ", ".join(x for j, x in enumerate(parts) if j not in drop)


STREET_RE = re.compile(r"\b(?:ул\.|улиц|шоссе|ш\.|проспект|пр-т|просп|проезд|пр-д|бульвар|б-р|переул|пер\.|набережн|наб\.|"
                       r"площад|пл\.|аллея|тупик|линия|мкад|км\b)", re.I)
HOUSE_RE = re.compile(r"^(?:д\.\s*|дом\s+|вл\.\s*|владение\s+|стр\.\s*|строение\s+|корп\.\s*|корпус\s+|к\.\s*)?\d", re.I)
INSIDE_RE = re.compile(r"\b(?:этаж|вход|подъезд|павильон|фуд-?корт|офис|помещение|секция|галерея|ориентир)", re.I)


SCH = "⏰"   # строка графика (раньше 🗓 — читался как дата); старые посты с 🗓 тоже понимаем

PAY_HEAD = 42   # ставка в заголовке — коротко; остальное уходит в подробности


TRIAL_RE = re.compile(r"стажир|стажёр|стажер|испытательн|обучени|до\s+(?:полной\s+)?сдачи|первы[ейх]\s+\d+\s+(?:смен|дн|недел)", re.I)
AFTER_RE = re.compile(r"^(?:а\s+)?(?:после|далее|потом|затем|дальше)\b[^:—\d]{0,40}?(?:[:—-]\s*|\s+(?=\d|от\b))(?:старт\w*\s*[:—-]?\s*)?",
                      re.I)


def _top_split(x, seps=r"\s*[;,]\s*|\s+/\s+|\s*\|\s*"):
    """Делим по разделителям вне скобок."""
    parts, last = [], 0
    for m in re.finditer(seps, x):
        if x[:m.start()].count("(") > x[:m.start()].count(")"):
            continue
        parts.append(x[last:m.start()].strip()); last = m.end()
    parts.append(x[last:].strip())
    return [y for y in parts if y]


def _is_trial(x):
    """Кусок про стажировку: «2 000 ₽ смена (стажировка) до сдачи меню», «стажировка 2 000 ₽»; но не
    «4 500 ₽ смена (после сдачи меню)» и не «после стажировки 4 500 ₽»."""
    y = re.sub(r"\((?:\s*(?:после|далее)[^()]*)\)", "", x, flags=re.I)
    return bool(TRIAL_RE.search(y)) and not AFTER_RE.match(y.strip()) and \
        not re.search(r"\bпосле\s+(?:сдачи|стажир|обучени|испытат)", y, re.I)


def trial_last(pay):
    """Ставка стажировки и основная ставка в одной строке, в любом порядке и через «,», «;», « / »:
    в заголовок основная, стажировка уходит в 💰 («стажировка до сдачи меню: 2 000 ₽ смена»). Иначе None."""
    parts = _top_split(pay)
    if len(parts) < 2:
        return None
    trial = [i for i, x in enumerate(parts) if _is_trial(x) and re.search(r"\d", x)]
    k = next((i for i, x in enumerate(parts) if i not in trial and re.search(r"\d", x)), None)
    if not trial or k is None:
        return None
    head = AFTER_RE.sub("", parts[k]).strip()
    head = re.sub(r"\s*\((?:после|далее)[^()]*\)", "", head, flags=re.I)          # «4 500 ₽ смена (после сдачи меню)»
    head = re.sub(r"\s+(?:после|далее|потом)(?:\s+(?:сдачи\s+меню|стажировки|обучения))?(?=$|\s*\+)", "", head, flags=re.I)
    head = re.sub(r"\s+", " ", head).strip(" ,")
    if not re.search(r"\d", head) or len(head) > PAY_HEAD + 8:
        return None
    rest = []
    for i, x in enumerate(parts):
        if i == k:
            continue
        m = re.match(r"^(.*?)\s*\((стажировк\w*|испытательн\w*(?:\s+срок\w*)?|обучение)\)\s*(.*)$", x, re.I)
        if m and re.search(r"\d", m.group(1)):   # «2 000 ₽ смена (стажировка) до сдачи меню» → «стажировка до сдачи меню: 2 000 ₽ смена»
            x = f"{m.group(2)}{(' ' + m.group(3)) if m.group(3) else ''}: {m.group(1)}"
        rest.append(x)
    return head, ", ".join(rest)


def split_pay(pay, extra=0):
    """«от 60 000 до 200 000 ₽ в месяц, 190 ₽/час до сдачи меню, …» →
    («60 000–200 000 ₽ в месяц», «190 ₽/час до сдачи меню, …»). Заголовок не режем на полуслове."""
    pay = re.sub(r"\bот\s+(\d[\d\s]*?\d)\s*(?:₽|руб\.?)?\s+до\s+(\d[\d\s]*\d)", r"\1–\2", pay, flags=re.I).strip()
    pay = re.sub(r"\s+плюс\s+", " + ", pay, flags=re.I)
    tr = trial_last(pay)
    if tr:
        return tr
    # Keep short additive pay formulas intact, including the basis of the percentage.
    if len(pay) <= 65 and re.fullmatch(
            r"\d[\d –—-]* ₽ за смену(?: \(зависит от опыта\))? \+ ча(?:й|евые) \+ KPI", pay, re.I):
        return pay, ""
    if len(pay) <= 75 and re.fullmatch(
            r"\d[\d ]* ₽ за (?:выход|смену) \+ \d+(?:[.,]\d+)?% (?:от|с) [а-яё ]+ \+ чаевые", pay, re.I):
        return pay, ""
    if len(pay) <= (PAY_HEAD + extra):
        return pay, ""
    # куски: по «,» «;» вне скобок, по « + » и по скобкам «(…)»
    parts, last, sep = [], 0, ""
    for m in re.finditer(r"\s*[;,]\s*|\s+(?=\+\s)|\s+(?=\()", pay):
        if m.start() and re.match(r"\d,\d", pay[m.start()-1:m.start()+2]):
            continue
        if pay[:m.start()].count("(") > pay[:m.start()].count(")"):
            continue                    # внутри скобок не делим: «(фикс + % от кальянов)» — одно целое
        parts.append((", " if sep.strip() else " ", pay[last:m.start()].strip()))
        sep, last = m.group(0), m.end()
    parts.append((", " if sep.strip() else " ", pay[last:].strip()))
    parts = [x for x in parts if x[1]]
    head, i = parts[0][1], 1
    while i < len(parts) and len(head) + len(parts[i][0]) + len(parts[i][1]) <= (PAY_HEAD + extra):
        head += parts[i][0] + parts[i][1]
        i += 1
    rest = "".join((sp if j else "") + t for j, (sp, t) in enumerate(parts[i:]))
    rest = re.sub(r"^\((.*)\)$", r"\1", rest).lstrip("+ ").strip()   # «(5 000–7 000 ₽ за смену)» → без скобок
    rest = re.sub(r"^\(([^()]*)\)(?=,|$)", r"\1", rest)                # «(фикс + %), чаевые» → «фикс + %, чаевые»
    if len(head) > (PAY_HEAD + extra) + 8:
        # без запятых: делим перед «в зависимости», «при», «если»…; не вышло — в подробности целиком, без потерь
        m = [x for x in re.finditer(r"\s+(?=(?:в зависимости|при|если|с учётом|с учетом|включая|после|по итогам)\b)",
                                    head, re.I) if 8 <= x.start() <= (PAY_HEAD + extra) + 8]
        if m:
            tail = head[m[-1].end():]
            return head[:m[-1].start()].rstrip(" ,"), tail + (", " + rest if rest else "")
        return _cut(head, (PAY_HEAD + extra) + 8), (head + (", " + rest if rest else ""))
    return head, rest


def _list(v, n, limit):
    """Пункты: без контактов и «не указано»; «обязанности: а, б, в» → отдельные пункты; с заглавной; по слову."""
    out = []
    for i in (v if isinstance(v, list) else []):
        if not isinstance(i, str):
            continue
        y = _s(re.sub(r"(?<![\w.])@\w+", "", i), 400)
        x = LABEL_RE.sub("", y)
        if not x or _call_only(x) or EMPTY_RE.search(x) or VAGUE_RE.search(x):
            continue
        parts = [x]
        if len(x) > limit or x != y:   # склеенный список или «обязанности: а, б» — режем по запятым (не в числах)
            parts = [p.strip() for p in re.split(r"[;,](?!\d)\s+", x) if p.strip()]
        out += [_cut(_cap(p), limit) for p in parts]
    return list(dict.fromkeys(out))[:n]


UNIT_RE = re.compile(r"смен|выход|\bчас(?:а|ов|ы)?\b|/\s*ч\b|\bмес(?:яц\w*|\.|\b)|в\s+день|за\s+день|/\s*день|недел|сутк|итого|в\s+среднем", re.I)
MONEY_HEAD_RE = re.compile(r"^((?:от\s+|до\s+)?\d[\d\s]*(?:\s*[–-]\s*\d[\d\s]*)?\s*₽)")


# Only attach a unit directly linked to the same amount in the source.
_PAY_PERIODS = {
    "за смену": r"смен[ау]|выход",
    "за час": r"час|ч",
    "в месяц": r"месяц|мес",
    "за день": r"день",
    "за сутки": r"сутки",
    "за неделю": r"недел[яю]",
}


def _source_period(amount, src):
    src = re.sub(r"(?<=\d)[ \u00a0\u202f]+(?=\d{3}\b)", "", src)
    nums = re.split(r"[–—-]", re.sub(r"\D+$", "", amount))
    numbers = [re.sub(r"\D", "", x) for x in nums]
    pattern = r"[ \t]*[–—-][ \t]*".join(numbers)
    money = rf"(?<![\d.,:/]){pattern}(?!\d)(?:[ \t]*(?:₽|руб(?:лей|ля)?\.?|р\.?))?"
    units = set()
    for unit, period in _PAY_PERIODS.items():
        end = rf"(?:{period})\b"
        after = rf"{money}[ \t]*(?:/|за\b|в\b)?[ \t]*{end}"
        before = rf"\b{end}[ \t]*(?:[:=–—-][ \t]*)?(?:от |до )?{money}(?![ \t]*[%:])"
        if re.search(after, src, re.I) or re.search(before, src, re.I):
            units.add(unit)
    return next(iter(units)) if len(units) == 1 else None


def pay_unit(pay, src):
    """«4500 ₽» → «4 500 ₽ за смену»: без единицы ставку читают по-разному. Единицу берём из исходника."""
    if not pay:
        return pay
    pay = re.sub(r"(?<![\d.,:/])(\d{1,3})(\d{3})(?!\d)", r"\1 \2", pay)   # 4500 → 4 500
    span = re.fullmatch(r"(\d[\d ]*?)\s*₽\s*[-–—]\s*(\d[\d ]*?)\s*₽", pay)
    if span:
        a, b = span.groups()
        unit = _source_period(a, src or "")
        if unit and unit == _source_period(b, src or ""):
            return f"{a}–{b} ₽ {unit}"
        return pay
    m = MONEY_HEAD_RE.match(pay)
    if not m or re.search(r"₽\s*(?:за )?\d+\s*ч\b", pay) or UNIT_RE.search(pay) or re.match(r"\s*(?:ставк|оклад|фикс|гарант|мин)", pay[m.end():], re.I):
        return pay      # «5 000 ₽ ставка + чай» — «за смену» посреди фразы не вставляем
    unit = _source_period(m.group(1), src or "")
    if not unit:
        return pay
    return m.group(1) + " " + unit + pay[m.end():]


KEY_REQ_RE = re.compile(r"мед\w*\.?\s*книж|медкниж|опыт|\d+\s*\+|возраст|от\s+\d+\s*лет|документ|патент|самозанят", re.I)
KEY_PERK_RE = re.compile(r"компенсац|\bТК\b|официальн|оформлен|трудоустр|питани|такси|выплат|форм[ауы]\b|обучени", re.I)


def _key_first(v, rx):
    """Важные пункты — вперёд (порядок внутри групп сохраняем), чтобы при обрезке списка они остались."""
    v = v if isinstance(v, list) else []
    return [x for x in v if isinstance(x, str) and rx.search(x)] + [x for x in v if not (isinstance(x, str) and rx.search(x))]


def _group_blocks(blocks):
    """Равные строки группируем только по точному набору должностей."""
    owners = {}
    labels = []
    for i, block in enumerate(blocks):
        label, _, schedule = block[0].partition("</b>")
        labels.append(label[3:])
        for line in [schedule.removeprefix(" · ")] + block[1:]:
            if not line:
                continue
            for item in (["👤 " + html.escape(x) for x in line[1:] if x] if isinstance(line, list) else [line]):
                owners.setdefault(item, set()).add(i)
    groups = {}
    for item, ids in owners.items():
        groups.setdefault(tuple(sorted(ids)), []).append(item)
    result = []
    for ids in sorted(groups, key=lambda ids: (-len(ids), ids)):
        title = "Для всех" if len(ids) == len(blocks) else " / ".join(labels[i] for i in ids)
        lines = groups[ids]
        if len(ids) == len(blocks) and len(lines) == 1 and lines[0].startswith(SCH):
            result.append(lines)
            continue
        req = [x[2:] for x in lines if x.startswith("👤 ")]
        parts = [x for x in lines if not x.startswith("👤 ")]
        if req:
            parts.append("👤 " + _cap(", ".join(req)))
        result.append([f"<b>{title}</b>"] + parts)
    return result


def _compact_body(body):
    """Shorten complete phrases only, after matching requirements against duties."""
    phrases = {
        "Умение работать в режиме живого зала": "Работа в живом зале",
        "Проведение инвентаризации": "Инвентаризация",
        "Создание сезонного меню": "Разработка сезонного меню",
        "Редактирование основного меню на предмет неактуальных позиций": "Обновление основного меню",
        "Умение готовить настойки и кордиалы": "Готовить настойки и кордиалы",
        "Знание физики и химии курения": "Физика и химия курения",
        "Умение работать в команде": "Командная работа",
        "Знание iiko и кассовой дисциплины": "iiko и кассовая дисциплина",
        "Владение iiko": "iiko",
        "Создание сезонного меню и обновление основного": "Разработка сезонного и обновление основного меню",
        "Знание кофе, чая, вин, крепкого алкоголя и коктейльной классики":
            "Кофе, чай, вина, крепкий алкоголь, классические коктейли",
    }
    def shorten(match):
        item = match[1]
        return "• " + phrases.get(item, item)
    body = re.sub(r"(?m)^• (.+)$", shorten, body)
    body = re.sub(r"([Гг]ибкий график) — подберём удобный вариант", r"\1", body)
    body = body.replace("выплаты два раза в месяц без задержек", "выплаты 2 раза в месяц без задержек")
    body = body.replace("(дневные / ночные)", "(день/ночь)")
    return body


_QUALIFICATION = re.compile(
    r"(?:(?:большой )?опыт|умение|(?:базовые )?знани[ея]|навыки?|владение|владеть|"
    r"пунктуальность|аккуратность|грамотная речь|грамотная русская речь|"
    r"опрятный внешний вид|желание работать|уверенно готовить)\b", re.I)


def _split_qualifications(details, requirements, source=""):
    # Prefer the requirement only when its full wording survived the display limits.
    def normalize(x):
        return re.sub(r"^работ(?:ать|а) за (.+ от \d+ (?:лет|год|года))$",
                      r"опыт работы за \1", x, flags=re.I)

    req = [normalize(x) for x in requirements]
    def skill_key(x):
        # Ignore only the introductory verb. Duration and scope must match.
        return re.sub(r"^иметь\s+(?=опыт\b)", "", normalize(x).casefold())

    skills = {skill_key(x) for x in req if _QUALIFICATION.match(skill_key(x))}
    # A model may leave skills only in details. Move them only when the
    # employer explicitly lists them as qualifications, with the same object.
    if len(req) < 6 and any(re.match(r"уверенно готовить |владеть ", x, re.I) for x in details):
        clauses = re.findall(r"(?:жд[её]м (?:тебя|вас), если |требования:\s*)"
                             r"([^.!?;\n]+)", source.casefold(), re.I)
        for x in details:
            key = x.casefold()
            if key in skills or len(req) >= 6 or len(key) > 70:
                continue
            m = re.fullmatch(r"(уверенно готовить|владеть) ([а-яёa-z-]+(?: [а-яёa-z-]+){0,3})", key)
            if not m:
                continue
            verb = r"уверенно готов(?:ишь|ите|ить)" if m[1] == "уверенно готовить" else r"владе(?:ешь|ете|ть)"
            pattern = rf"(?:^|,\s*| и )(?:ты |вы )?{verb} {re.escape(m[2])}(?=$|,| и )"
            if any(re.search(pattern, clause.strip()) for clause in clauses):
                req.append(key)
                skills.add(key)
    tasks = [x for x in details if skill_key(x) not in skills
             and x.casefold() != "заниматься любимым делом"]
    return tasks, req


def render(g, tags, conts, cut=0, expand=False, full_place=False):
    """Поля → пост в HTML. cut — сколько пунктов подробностей срезать с конца (чтобы влезть под обложку)."""
    e = html.escape
    pos = [p for p in g.get("positions", []) if isinstance(p, dict) and _s(p.get("title"))][:4]
    lines = [" ".join(tags), ""] if tags else []
    venue, place = _cut(_s(g.get("venue"), 400), 50), _clean_place(_s(g.get("place"), 400))
    for p in pos:
        title = _cut(_s(p.get("title"), 200), 60)
        prof = PB.find_prof(title, [], B.PROF_TAGS) or \
            next((k for k, rx in TITLE_WORDS if re.search(rx, title.lower())), None)   # «БЭК» → кальянщик
        emo = PROF_EMOJI.get(prof, "💼")
        pay = _s(p.get("pay"), 400)
        m = TITLE_PAY_RE.search(title)
        if m:                           # «Бариста - зп обсуждается индивидуально» → должность + оплата отдельно
            title, pay = title[:m.start()].strip(), pay or title[m.end():].strip()
        p0 = pay
        source = g.get("_src", "")
        if len(pos) > 1:
            source = "\n".join(line for line in source.splitlines()
                               if title.casefold() in line.casefold()
                               and not any(q is not p and _s(q.get("title")).casefold() in line.casefold() for q in pos))
        pay = pay_unit(pay, source)
        extra = len(pay) - len(p0)   # «за смену» не должна выталкивать «+ чаевые» из заголовка
        pay, p["_pay_rest"] = split_pay("" if EMPTY_RE.search(pay) else pay, extra)
        lines.append(f"<b>{emo} {e(title)}{' — ' + e(pay) if pay else ''}</b>")
    if g.get("_usual"):
        lines.append("💰 " + e(g["_usual"]))
    if g.get("_minimum"):
        lines.append("🛡 Гарантированный минимум — " + e(g["_minimum"]))
    venue = "" if generic_venue(venue) else venue
    venue = re.sub(r"[\'\"„“”]([^\'\"„“”]+)[\'\"„“”]", r"«\1»", venue)   # 'MASKOFF' → «MASKOFF»
    if venue and "«" not in venue:
        venue = f"«{venue}»"                                             # уже есть «…» внутри — не оборачиваем
    if venue and not venue.startswith("«"):
        venue = _cap(venue)
    marked = re.findall(r"(?m)^[ \t]*Ⓜ️?\s*([^,\n]+),", g.get("_src", ""))
    for station in marked:
        if re.search(r"^(?:г\.|Москва\b)|\bст\.?\s", station.strip(), re.I):
            continue
        place = re.sub(r"(^|;\s*)" + re.escape(station.strip()) + r"(?=,)",
                       lambda m: m[1] + "м. " + _cap(station.strip().lower()), place, flags=re.I)
    place = re.sub(r"(^|;\s*)(Москва|г\.\s*[А-ЯЁ][а-яё-]+)\s+ст\.?\s+м\.?\s+", r"\1\2, м. ", place, flags=re.I)
    place = re.sub(r"(^|;\s*)(г\.\s*[А-ЯЁ][а-яё-]+)\s+ст\.?\s+", r"\1\2, ст. ", place, flags=re.I)
    place = PB.restore_city(place, g.get("_src", ""))
    place = re.sub(r"\bметро\s+", "м. ", place, flags=re.I)
    addresses = [part.strip() for part in place.split(";") if part.strip()]
    addresses.extend(filter(None, map(_clean_place, g.get("_places", [])[1:])))
    if len(addresses) > 1:
        # Split before shortening. A shared limit used to cut off the last house number.
        city = ""
        if all(re.match(r"Москва,\s*", x, re.I) for x in addresses):
            city = "Москва"
            addresses = [re.sub(r"^Москва,\s*", "", x, flags=re.I) for x in addresses]
        where = " · ".join(filter(None, (venue, city)))
        if where:
            lines.append("📍 " + e(where))
        if g.get("_place_choice"):
            lines.append(e(g["_place_choice"]) + ":")
        lines.extend("📍 " + e(x) for x in addresses)
    else:
        if venue and "«" in venue:
            name = re.search("«[^»]+»", venue)
            if name:
                place = re.sub(r",\s*(?:ресторан|кафе|бар|кофейня)?\s*" + re.escape(name[0]) + r"$", "", place, flags=re.I)
        where = " · ".join(filter(None, (venue, place if full_place else short_place(place))))
        if where:
            lines.append("📍 " + e(where))
    hl = highlights(g, pos)
    sch1 = _cap(sch_tidy(_s(pos[0].get("schedule"), 400))) if len(pos) == 1 else ""
    if EMPTY_RE.search(sch1):
        sch1 = ""
    # Show complete short schedules once. Never mix the hours of different roles.
    above = bool(sch1 and len(sch1) <= 64)
    visible = sch1
    if above and hl and hl[0].startswith(("Подмена · ", "Разовая смена · ", "Подработка · ")):
        date = hl[0].split(" · ", 1)[1]
        span = re.fullmatch(r"(\d{1,2})–(\d{1,2}\.\d{2})", date)
        if span:
            visible = re.sub(rf"^{span[1]}\.{span[2][-2:]}\s*[-–]\s*{re.escape(span[2])}\s*·\s*", "", visible)
        visible = re.sub(rf"^{re.escape(date)}(?:\s*[·,:]\s*|$)", "", visible, flags=re.I)
    priority = hl and re.match(r"Подработка · |Подмена\b|Разовая смена\b|Можно без опыта\b|Научим с нуля\b", hl[0])
    moved = []
    if above and priority and len(hl) > 1 and not HAS_NOEXP_RE.search(hl[1]):
        moved = hl[1:]
        hl = hl[:1]
    if above and visible and not priority:
        lines.append(f"{SCH} {e(visible)}")
    if hl:
        lines.append(f"⭐ {e(' · '.join(hl))}")
    if above and visible and priority:
        lines.append(f"{SCH} {e(visible)}")
    if g.get("_tiers"):
        lines += ["", "💰 <b>Условия оплаты</b>"] + ["• " + e(x) for x in g["_tiers"]]
    # подробности — в свёрнутом блоке
    blocks = []
    schedules = {}
    for p in pos:
        sch = _cap(_cut(sch_tidy(_s(p.get("schedule"), 400)), 200))
        if EMPTY_RE.search(sch):
            sch = ""
        if re.fullmatch(r"\d/\d(?:,\s*\d/\d)+", sch):
            sch = schedules.setdefault(tuple(sorted(re.split(r",\s*", sch))), sch)
        det = [x for x in _list(p.get("details"), 10 if len(pos) == 1 or expand else 6, 90)
               if x.casefold() not in g.get("_ambiguous", ())
               and not _pay_echo(x, _s(p.get("pay"), 400))
               and not (sch and re.fullmatch(r"подбер[её]м график", x, re.I))
               and not (sch and x.casefold() in sch.casefold() and x.casefold() == "постоянная работа")
               and not ("ресторан" in venue.casefold() and x.casefold() == "работа в ресторане")
               and not re.fullmatch(r"условия не повторяем|требования ресторана", x, re.I)
               and not (x.lower().startswith("обязанности ") and
                        x[12:].lower() == re.sub(r"^повар\b", "повара", _s(p.get("title")).lower()))
               and not _dup(x, sch) and not _same(x, hl)                     # фишка уже над спойлером
               and not (_times(x) and _times(x) <= _times(sch))            # «Смена с 11:30 до 23:00» = график
               and not (sch and re.match(r"график\b", x, re.I))]            # «График договорной» — уже в строке графика
        if any(x.casefold().rstrip(".") == "подмена" for x in det):
            det = [x for x in det if x.casefold().rstrip(".") not in ("разовая смена", "разовый выход")]
        req_limit = 70
        if len(pos) == 1 and not cut and any(70 < len(x) <= 90 and _QUALIFICATION.match(x)
                                             for x in det):
            req_limit = 90
        req = [x if re.match(r"[A-ZА-ЯЁ]{2}", x) else x[:1].lower() + x[1:]
               for x in _list(_key_first(p.get("requirements"), KEY_REQ_RE), 6, req_limit)]
        if len(pos) == 1 and not cut:
            det, req = _split_qualifications(det, req, g.get("_src") or "")
        if above:
            sch = ""   # график уже стоит под адресом
        head = (f"<b>{e(_cut(_s(p.get('title'), 200), 60))}</b>" if len(pos) > 1 else "") + \
               (f"{' · ' if len(pos) > 1 else ''}{SCH} {e(sch)}" if sch else "")
        blocks.append([head] if head else [])
        if p.get("_pay_rest"):   # не влезло в заголовок — первой строкой подробностей
            blocks[-1].append(f"💰 {e(_cap(_cut(p['_pay_rest'], 250)))}")
        if p.get("_included_pay"):
            blocks[-1].append("💰 В сумму входят " + e(p["_included_pay"]))
        blocks[-1] += [e(x) for x in p.get("_verified", [])]
        blocks[-1] += [f"• {e(x)}" for x in det]
        req = [x for x in req if not any(_dup(x, y) for y in det) and not _same(x, hl)   # «работа с кальянами» и там и там
               and not (_age(x) and any(_age(x) == _age(y) for y in det))]           # «18+» и «строго от 18 лет»
        if req:   # требования одной строкой (при нехватке места пункты срезаются по одному с конца, 2 первых остаются)
            blocks[-1].append(["👤"] + req)
    shown = [b for blk in blocks for b in blk if isinstance(b, str)] + \
            [x for blk in blocks for b in blk if isinstance(b, list) for x in b[1:]]
    perks = [x for x in _list(g.get("perks"), 6, 120)
             if not _same(x, hl) and not any(_dup(x, html.unescape(re.sub(r"<[^>]+>", "", y))) for y in shown)]
    if pos and all(re.search(r"\+\s*чаевые$", _s(p.get("pay"), 400), re.I) for p in pos):
        perks = [x for x in perks if x.casefold() != "чаевые"]
    if g.get("_training"):
        perks.append(g["_training"])
    for item in moved:
        if not any(_same(item, [other]) for other in perks + shown):
            perks.append(item)
    if len(schedules) == 1 and all(re.fullmatch(r"\d/\d(?:,\s*\d/\d)+", _s(p.get("schedule"))) for p in pos):
        shared = next(iter(schedules.values()))
        perks = [x for x in perks if not re.fullmatch(r"подбер[её]м график", x, re.I)
                 and not (re.match(r"подбер[её]м график ", x, re.I)
                          and sorted(re.findall(r"\d/\d", x)) == sorted(re.findall(r"\d/\d", shared))
                          and re.fullmatch(r"подбер[её]м график [\d/, ]+", x, re.I))]
    if len(pos) == 1:
        perks = [x for x in perks if not _pay_echo(x, _s(pos[0].get("pay"), 400))
                 and not (x.casefold() == "постоянная работа" and x.casefold() in sch1.casefold())]
    # что срезать, если пост не влезает: сначала пункты без цифр (с конца), потом лишние требования и плюсы,
    # пункты с деньгами/цифрами — последними. Ставка, график, адрес, отклик не срезаются никогда.
    num = lambda t: bool(re.search(r"\d|₽", t))
    bul = [(bi, li) for bi, b in enumerate(blocks) for li in range(len(b)) if isinstance(b[li], str) and b[li].startswith("• ")]
    reqs = [(bi, li, k) for bi, b in enumerate(blocks) for li in range(len(b)) if isinstance(b[li], list)
            for k in range(len(b[li]) - 1, 2, -1)]
    order = [("b", x) for x in reversed(bul) if not num(blocks[x[0]][x[1]])] + [("r", x) for x in reqs] + \
            [("p", k) for k in sorted(reversed(range(len(perks))), key=lambda k: bool(KEY_PERK_RE.search(perks[k])))] + \
            [("b", x) for x in reversed(bul) if num(blocks[x[0]][x[1]])]
    if g.get("_tiers"):
        # Keep concrete duties ahead of secondary requirements in a tight caption.
        order = sorted(order, key=lambda x: x[0] != "r" or bool(KEY_REQ_RE.search(blocks[x[1][0]][x[1][1]][x[1][2]])))
    dropped_p = set()
    for kind, x in order[:cut]:
        if kind == "b":
            blocks[x[0]][x[1]] = None
        elif kind == "r":
            blocks[x[0]][x[1]][x[2]] = None
        else:
            dropped_p.add(x)
    perks = [x for k, x in enumerate(perks) if k not in dropped_p]
    if len(blocks) > 1:
        blocks = _group_blocks(blocks)
    for b in blocks:
        for li, x in enumerate(b):
            if isinstance(x, list):
                b[li] = "👤 " + e(_cap(", ".join(y for y in x[1:] if y)))
    body = "\n\n".join("\n".join(x for x in b if x) for b in blocks if any(b))
    body = re.sub(r"(?<![\w@/])(?:айко|iiko)(?![\w./])", "iiko", body, flags=re.I)
    for label, icon in (("Уборка и посуда вместе", "🧽"), ("Постоянная работа", "📌")):
        body = re.sub(r"(?m)^• " + label + "$", icon + " " + label, body)
    notes = g.get("_conditions") or []
    other = [e(x) for x in notes if not x.startswith("✅ ")]
    if other:
        body += ("\n\n" if body else "") + "\n".join(other)
    perks = [x[2:].strip() for x in notes if x.startswith("✅ ")] + perks
    perks = list(dict.fromkeys(_cap(x) for x in perks))
    if perks:
        pk = "; ".join(x if re.match(r"[A-ZА-ЯЁ]{2}", x) else x[:1].lower() + x[1:] for x in perks)
        pk = re.sub(r"\.; ", "; ", pk)
        body += ("\n\n" if body else "") + "✅ " + e(_cap(pk))
    if body:
        if expand:
            body = _compact_body(body)
        lines += ["", f"<blockquote expandable>{body}</blockquote>"]
    note = clean_note(_s(g.get("contact_note"), 400))
    note = cut_note(_contact_purpose(note, g.get("_src", ""), conts))
    if re.search(r"\bMAX\b", str(g.get("contact_note"))) and not re.search(r"\bMAX\b", note):
        note = ("Связь через MAX, " + note).rstrip(", ")
    note = "" if EMPTY_RE.search(note) else note
    if conts and note and not re.match(r"[A-ZА-ЯЁ]{2}|Макс\b|Telegram\b|WhatsApp\b", note):   # «В телеграм» → «в телеграм», «HR» не трогаем
        note = note[:1].lower() + note[1:]
    if conts or note:
        # свои скобки в отклике («фото (обязательно)») — через тире, без скобок в скобках
        tail = (f" — {e(note)}" if "(" in note else f" ({e(note)})") if conts and note else e(note)
        lines += ["", "📩 <b>Отклик:</b> " + e(", ".join(conts)) + tail]
    lines += ["", e(FOOTER)]
    return "\n".join(lines)


TAIL_WORDS = {"и", "а", "в", "во", "на", "с", "со", "к", "ко", "у", "о", "об", "от", "до", "по", "за", "из", "для",
              "при", "без", "под", "над", "через", "после", "или", "но", "же", "не", "а также", "также", "что",
              "как", "если", "чем", "до", "между", "около", "весь", "всю", "все", "каждую", "каждый"}


PREMIUM_RE = re.compile(r"^(?:премиальн\w*\s+част\w*|преми\w*|бонус\w*)\s+(?:(?:так\s*же|также|тоже)\s+)?"
                        r"(?:присутству\w*|есть|име\w*|предусмотрен\w*|выплачива\w*)\.?$", re.I)


def sch_tidy(x):
    """«Пн-Вс с 12:00–00:00» → «Пн–Вс 12:00–00:00» (а «с 12:00 до 00:00» не трогаем)."""
    x = re.sub(r"\bс\s+(\d{1,2}[:.]\d{2})\s*[–—-]\s*(\d{1,2}[:.]\d{2})", r"\1–\2", x)
    return re.sub(r"\b(Пн|Вт|Ср|Чт|Пт|Сб|Вс)\s*-\s*(Пн|Вт|Ср|Чт|Пт|Сб|Вс)\b", r"\1–\2", x, flags=re.I)


def highlights(g, pos):
    """До двух проверенных фраз целиком, дата разовой смены имеет приоритет."""
    pays = " ".join(_s(p.get("pay"), 400) + " " + _s(p.get("schedule"), 400) for p in pos)
    out = []
    for x in _list(g.get("highlight"), 8, 120):
        dated = x.startswith(("Подмена · ", "Разовая смена · ", "Подработка · ")) or x in ("Подмена", "Разовая смена")
        if not dated and (_dup(x, pays) or any(_dup(x, y) for y in out)):
            continue
        if len(" · ".join(out + [x])) > 50:
            continue
        out.append(x.rstrip("…") if not out or re.match(r"[A-ZА-ЯЁ]{2}", x) else x[:1].lower() + x[1:].rstrip("…"))
    return out[:2]


def _same(x, hl):
    """Пункт повторяет фишку: по словам или оба про «без опыта / научим»."""
    for y in hl:
        if (y.startswith(("Подмена · ", "Разовая смена · ")) or y in ("Подмена", "Разовая смена")) and re.fullmatch(
                r"подмена|разовая смена|разовый выход", x.strip().rstrip("."), re.I):
            return True
        if HAS_NOEXP_RE.search(x) and HAS_NOEXP_RE.search(y) and not re.search(r"\d|₽|%|при |если ", x, re.I):
            return True
        if _dup(x, y) and not (set(re.findall(r"\d+", x)) - set(re.findall(r"\d+", y))):
            if not (re.search(r"\b(?:при|если|только|после|кроме)\b", x, re.I) and x.lower() not in y.lower()):
                return True
    return False


def plain_len(h):
    """Длина так, как её считает Telegram (без тегов, в UTF-16: эмодзи — 2 и больше)."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", h or "")).encode("utf-16-le")) // 2


def _linked_footer(text):
    old = html.escape(FOOTER)
    return text[:-len(old)] + vacancy_footer() if text.endswith(old) else text


def _branch_locations(lines, positions):
    """Match both 'Бар … у метро … / должность' and 'должность в бар … / м. …'."""
    if len(positions) < 2:
        return []
    roles = {_s(p.get("title")).casefold() for p in positions}
    if len(roles) != len(positions):
        return []
    pairs = {}
    for first, second in zip(lines, lines[1:]):
        m = re.fullmatch(r"(бар|кафе|ресторан|кофейня) («[^»]{1,60}») у метро (.+?)\s*:?", first, re.I)
        if m:
            title = second.partition(":")[0].strip()
            venue, station = m[1] + " " + m[2], m[3]
        else:
            m = re.match(r"(.+? в (?:бар|кафе|ресторан|кофейню)) («[^»]{1,60}») [—–-] ", first, re.I)
            if not m or not second.startswith("м. "):
                continue
            title, venue, station = m[1], m[2], second[3:]
        entry = PB.SP.DIRECTORY.get(PB.SP.normalize(station))
        key = title.casefold()
        if not entry or key not in roles or key in pairs:
            return []
        pairs[key] = f"📍 {title} — {venue} · м. {entry[0]}"
    return list(pairs.values()) if pairs.keys() == roles else []


def _restore_routes(text, g, lines, limit):
    """Use only explicit directions and spare room. Do not mix branches."""
    locations = re.findall(r"(?m)^📍 .+$", text)
    if len(locations) != 1:
        return text
    old = locations[0]
    roles = g.get("positions") or []
    branches = _branch_locations(lines, roles)
    if len(roles) > 1 and not branches:
        for title, route in zip(lines, lines[1:]):
            role = re.fullmatch(r"(?:дополнительно )?требуется (.+)", title, re.I)
            station = re.fullmatch(r"Метро «([^»]+)»", route, re.I)
            if not role or not station or PB.SP.normalize(station[1]) not in PB.SP.DIRECTORY:
                continue
            names = [_s(p.get("title")) for p in roles if _s(p.get("title")).casefold() == role[1].casefold()]
            if len(names) != 1 or station[1].casefold() in text.casefold():
                continue
            header = "<b>" + html.escape(names[0]) + "</b>\n"
            if text.count(header) == 1:
                candidate = text.replace(header, header + "🚇 м. " + html.escape(station[1]) + "\n")
                if plain_len(_linked_footer(candidate)) <= limit:
                    text = candidate
        return text
    if branches:
        if re.search(r"\d", old):
            return text
        new = "\n".join(html.escape(x) for x in branches)
    else:
        if len(roles) != 1 or ";" in old or " на выбор" in old:
            return text
        new = old
        for line in lines:
            m = re.fullmatch(r"Метро «([^»]+)»", line, re.I)
            if m and m[1].casefold() not in new.casefold() and PB.SP.normalize(m[1]) in PB.SP.DIRECTORY:
                new += ", м. " + html.escape(m[1])
            m = re.search(r"районы Москвы \(\s*([^,]+),\s*([^,]+?)\s*,\s*так\s*же возможно распределение по другим точкам\s*\)", line, re.I)
            if m and new.endswith(" Москва") and all(PB.SP.normalize(x) in PB.SP.DIRECTORY for x in m.groups()):
                new += f" (м. {html.escape(m[1])}, м. {html.escape(m[2])}, возможны другие точки)"
            m = re.search(r"\(МЦД\.? ([А-ЯЁа-яё-]+), (\d+ минут[ыа]? пешком)\)$", line)
            if m and m[1] in new and "МЦД" not in new and PB.SP.normalize(m[1]) in PB.SP.DIRECTORY:
                new += f" (МЦД {m[1]}, {m[2]})"
            m = re.fullmatch(r"(\d+[–-]\d+ мин\. от МЦД ([А-ЯЁа-яё-]+), м\. ([А-ЯЁа-яё-]+) или ([А-ЯЁа-яё-]+))\)?", line)
            if m and f"м. {m[3]}, " in new and m[4] not in new and all(
                    PB.SP.normalize(x) in PB.SP.DIRECTORY for x in m.groups()[1:]):
                new = new.replace(f"м. {m[3]}, ", "", 1) + f" ({m[1].replace(' или ', ' или м. ')})"
            m = re.fullmatch(r"(.+?) \(выход №\s*(\d+)\)", line, re.I)
            if m and f"м. {m[1]}," in new and "выход" not in new.lower():
                new = new.replace(f"м. {m[1]},", f"м. {m[1]} (выход № {m[2]}),")
            m = re.search(r"в (\d+)(?:-ти)? минутах пешком от м\. ([А-ЯЁа-яё-]+), (\d+)-й выход[а]?\)", line)
            if m and new.endswith("м. " + m[2]) and "выход" not in new.lower():
                new += f" ({m[1]} мин пешком, выход № {m[3]})"
        for station, minutes in re.findall(r"(?m)^[ \t]*🚇\s*([А-Яа-яЁё -]+?)\s+(\d+) мин[. \t]*$", g.get("_src", "")):
            if station.casefold() not in new.casefold() and PB.SP.normalize(station) in PB.SP.DIRECTORY:
                new += f", м. {station} ({minutes} мин)"
    candidate = text.replace(old, new, 1)
    return candidate if plain_len(_linked_footer(candidate)) <= limit else text


def _offer_context(text, g, lines, limit):
    """Enrich only the spare caption space. Keep the existing fields intact."""
    import vacancy_review
    if len(g.get("positions") or []) != 1:
        return text
    schedule = re.search(r"^⏰ (.+)$", text, re.M)
    income = re.search(r"^💰 С первого месяца можно зарабатывать более [\d ]+ ₽( при графике (.+))$", text, re.M)
    if schedule and income and vacancy_review._same_shift(income[2], schedule[1]):
        text = text[:income.start(1)] + text[income.end(1):]
    about, stage = vacancy_review.context(lines, _s(g.get("venue")), text)
    for label, detail, anchor in (("🎯", stage, "\n\n📩 "),
                                  ("🏢", about, "\n\n<blockquote")):
        if not detail:
            continue
        at = text.find(anchor)
        if at < 0:
            at = text.find("\n\n📩 ")
        if at < 0:
            continue
        candidate = text[:at] + "\n\n" + label + " " + html.escape(detail) + text[at:]
        if plain_len(_linked_footer(candidate)) <= limit:
            text = candidate
    return text


def render_fit(g, tags, conts, limit=1000):
    roles = g.get("positions") or []
    if len(roles) > 1 and any(isinstance(p, dict) and isinstance(p.get("details"), list)
                              and len(p["details"]) > 6 for p in roles):
        expanded = render(g, tags, conts, expand=True)
        if plain_len(_linked_footer(expanded)) <= limit and "…" not in expanded:
            return _linked_footer(expanded)
        # Discard only optional soft skills before falling back to the original budget.
        concise = re.sub(r"(?m)^• (?:Желание расти|Аккуратность|Командная работа)(?=\n|<|$)\n?", "", expanded)
        if plain_len(_linked_footer(concise)) <= limit and "…" not in concise:
            return _linked_footer(concise)
    if len(_s(g.get("place"), 400)) > 70:
        full = render(g, tags, conts, full_place=True)
        if plain_len(_linked_footer(full)) <= limit:
            return full
    for cut in range(0, 30):
        h = render(g, tags, conts, cut)
        if plain_len(h) <= limit:
            return h
    return h


CALL_WORDS = {"пиши", "пишите", "писать", "звони", "звоните", "звонить", "контакт", "контакты", "контакты:",
              "связь", "тел", "телефон", "номер", "номеру", "по", "или", "и", "в", "на", "whatsapp", "ватсап",
              "вотсап", "тг", "telegram", "телеграм", "обращаться", "вопросам", "всем", "резюме", "отклик",
              "откликнуться", "сюда", "лс", "личку", "менеджеру", "hr", "за", "подробностями", "подробности"}


def _call_only(line):
    """Строка, от которой после выноса контактов остался только призыв: «Звоните», «Пиши  или»."""
    words = re.findall(r"[a-zа-яё]+", line.lower())
    return bool(words) and not re.search(r"\d", line) and all(w in CALL_WORDS for w in words)


def tidy(s):
    s = (s or "").strip().strip("`").strip()
    s = re.sub(r"\*\*|__|^#+\s*", "", s, flags=re.M)        # markdown
    s = PB.CONTACT_RE.sub("", s).replace("[контакт]", "")
    s = B.HASHTAG_RE.sub("", s)
    s = "\n".join(re.sub(r"\s{2,}", " ", l).rstrip() for l in s.splitlines() if not _call_only(l))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def build(body, tags, conts):
    """Запасной пост без нейросети (HTML): хэштеги, текст, отклик, подвал."""
    e = html.escape
    parts = []
    if tags:
        parts += [" ".join(tags), ""]
    parts.append(e(body.strip()))
    if conts:
        parts.append("\n📩 <b>Отклик:</b> " + e(", ".join(conts)))
    parts += ["", e(FOOTER)]
    return "\n".join(parts)


def entities_html(text, entities):
    """Текст с форматированием Telegram (entities, смещения в UTF-16) → HTML для parse_mode=HTML."""
    tags = {"bold": ("<b>", "</b>"), "italic": ("<i>", "</i>"), "underline": ("<u>", "</u>"),
            "strikethrough": ("<s>", "</s>"), "code": ("<code>", "</code>"), "spoiler": ("<tg-spoiler>", "</tg-spoiler>"),
            "blockquote": ("<blockquote>", "</blockquote>"),
            "expandable_blockquote": ("<blockquote expandable>", "</blockquote>")}
    u = text.encode("utf-16-le")
    n = len(u) // 2
    opens, closes = {}, {}
    for en in entities or []:
        t = en.get("type")
        if t == "text_link":
            o, c = f'<a href="{html.escape(en.get("url", ""), quote=True)}">', "</a>"
        elif t in tags:
            o, c = tags[t]
        else:
            continue
        a, b = en["offset"], en["offset"] + en["length"]
        opens.setdefault(a, []).append((b, o))
        closes.setdefault(b, []).append((a, c))
    out, pos = [], 0
    for k in sorted(set(opens) | set(closes) | {n}):
        out.append(html.escape(u[pos * 2:k * 2].decode("utf-16-le")))
        out += [c for a, c in sorted(closes.get(k, []), key=lambda x: -x[0])]
        out += [o for b, o in sorted(opens.get(k, []), key=lambda x: -x[0])]
        pos = k
    return "".join(out)




# ---------- доступ ----------

def allowed(uid):
    return uid in B.ADMIN_IDS or uid in POST_IDS


POST_IDS = {int(x) for x in os.environ.get("POST_IDS", "703473452").replace(" ", "").split(",") if x}


# ---------- обложки ----------
# Обложки — только наши: папка covers/ и список BUILTIN ниже. Новая: файл в covers/ + строка в BUILTIN.

SCHEMA = """
CREATE TABLE IF NOT EXISTS post_covers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, prof TEXT, file_id TEXT, added INTEGER);
"""


COVER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "covers")
# Встроенные обложки (папка covers/): файл, название, профессия, слово в начале вакансии (важнее профессии)
BUILTIN = [
    ("01_kalyanshik.jpg", "Кальянщик", "kalyan", None),
    ("02_barista.jpg", "Бариста", "barista", None),
    ("03_barmen.jpg", "Бармен", "bar", None),
    ("04_oficiant.jpg", "Официант", "waiter", None),
    ("05_povar.jpg", "Повар", "cook", None),
    ("07_hostes.jpg", "Хостес", "hostess", None),
    ("08_administrator.jpg", "Администратор", None, r"администратор|\bадмин\b"),
    ("09_menedzher.jpg", "Менеджер", None, r"\bменеджер(?!у)|управляющ"),
    ("10_vakansiya.jpg", "Вакансия (общая)", None, None),
]
DEFAULT_COVER = "10_vakansiya.jpg"
_seeded = set()


def seed(con):
    """Колонки для встроенных обложек и сами обложки из covers/ (file_id появится после первой загрузки)."""
    if id(con) in _seeded:
        return
    cols = {r[1] for r in con.execute("PRAGMA table_info(post_covers)")}
    for c, typ in (("path", "TEXT"), ("kw", "TEXT"), ("hidden", "INTEGER DEFAULT 0"),
                   ("asset_sha256", "TEXT")):
        if c not in cols:
            con.execute(f"ALTER TABLE post_covers ADD COLUMN {c} {typ}")
    con.execute("UPDATE post_covers SET hidden=1 WHERE path='06_kurier.jpg' AND hidden=0")
    for f, name, prof, kw in BUILTIN:
        path = os.path.join(COVER_DIR, f)
        if not os.path.exists(path):
            continue
        with open(path, "rb") as asset:
            fingerprint = hashlib.sha256(asset.read()).hexdigest()
        if not con.execute("SELECT 1 FROM post_covers WHERE path=?", (f,)).fetchone():
            con.execute("INSERT INTO post_covers(name, prof, path, kw, added, asset_sha256) VALUES(?,?,?,?,?,?)",
                        (name, prof, f, kw, int(time.time()), fingerprint))
        else:
            con.execute("""UPDATE post_covers SET asset_sha256=?, file_id=NULL
                           WHERE path=? AND asset_sha256 IS NOT ?""", (fingerprint, f, fingerprint))
    con.commit()
    _seeded.add(id(con))


def pick_cover(con, text, prof):
    """Автовыбор: слово в начале вакансии (администратор, менеджер) → профессия → общая «Вакансия»."""
    seed(con)
    rows = [r for r in con.execute("SELECT * FROM post_covers WHERE hidden=0 AND path IS NOT NULL ORDER BY id")]
    head = "\n".join((text or "").splitlines()[:3]).lower()
    for r in rows:
        if r["kw"] and re.search(r["kw"], head, re.I):
            return r["id"]
    if prof:
        own = [r for r in rows if r["prof"] == prof]
        if own:
            return own[0]["id"]
    gen = [r for r in rows if r["path"] == DEFAULT_COVER]
    return gen[0]["id"] if gen else None


def _prof_of(name):
    p = PB.find_profs(name or "", [], B.PROF_TAGS) or []
    return p[0] if p else None


def covers(con, prof=None):
    seed(con)
    rows = con.execute("SELECT * FROM post_covers WHERE hidden=0 AND path IS NOT NULL ORDER BY id").fetchall()
    return sorted(rows, key=lambda r: (r["prof"] != prof, r["id"])) if prof else list(rows)


def _cover_label(con, d):
    c = d.get("cover")
    if c == "manual":
        return "📤 Готовая обложка"
    if c == "src":
        return "фото из исходника"
    if c == "gen":
        return "🎨 своя"
    if c:
        r = con.execute("SELECT name FROM post_covers WHERE id=?", (c,)).fetchone()
        return r["name"] if r else "нет"
    return "нет"


def _cover_file(con, d):
    """Что ставить фото: file_id выбранного фото, «cover:<id>» из списка или None."""
    if d.get("kind") == "button":
        return d.get("original_photo")
    c = d.get("cover")
    if c == "manual":
        return d.get("manual_fid")
    if c == "src":
        return d.get("photo")
    if c == "gen":
        return d.get("gen_fid")
    if c and con.execute("SELECT 1 FROM post_covers WHERE id=?", (c,)).fetchone():
        return f"cover:{c}"
    return None


def _upload(chat, path, caption, markup, *, disable_notification=False):
    """sendPhoto файлом с диска (multipart), с подписью и кнопками."""
    with open(path, "rb") as f:
        return _upload_bytes(chat, f.read(), caption, markup, disable_notification=disable_notification)


def _upload_bytes(chat, data, caption, markup, tries=3, *, disable_notification=False):
    """Загрузка фото; сеть иногда подвисает — до 3 попыток с паузой."""
    for i in range(tries):
        try:
            return _upload_once(chat, data, caption, markup, disable_notification=disable_notification)
        except B.TgUncertain:
            raise
        except B.TgError as e:
            if i == tries - 1 or not re.search(r"Timeout|timed out|Connection|Reset|Broken|RemoteDisconnected|OSError",
                                               str(e)):
                raise
            log.warning("posting upload retry %s: %s", i + 1, e)
            time.sleep(2 * (i + 1))


def _upload_once(chat, data, caption, markup, *, disable_notification=False):
    import uuid
    bd = "----ddpost" + uuid.uuid4().hex
    fields = {"chat_id": str(chat), "caption": caption, "parse_mode": "HTML"}
    if disable_notification:
        fields["disable_notification"] = "true"
    if markup:
        fields["reply_markup"] = json.dumps(markup, ensure_ascii=False)
    body = b"".join(f"--{bd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                    for k, v in fields.items())
    body += (f"--{bd}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"cover.jpg\"\r\n"
             f"Content-Type: image/jpeg\r\n\r\n").encode() + data + f"\r\n--{bd}--\r\n".encode()
    c = B.FastHTTPS("api.telegram.org", timeout=60)
    started=False
    try:
        c.connect()
        started=True
        c.request("POST", f"/bot{B.TOKEN}/sendPhoto", body=body,
                  headers={"Content-Type": f"multipart/form-data; boundary={bd}"})
        res = json.loads(c.getresponse().read().decode())
        if not isinstance(res,dict) or "ok" not in res:
            raise ValueError("unexpected response")
    except Exception as e:
        cls=B.TgUncertain if started else B.TgError
        raise cls(f"sendPhoto(upload): {e.__class__.__name__}") from e
    finally:
        c.close()
    if not res.get("ok"):
        raise B.TgError(f"sendPhoto(upload): {res.get('description')}")
    return res["result"]


def send_photo(con, chat, ref, caption, markup=None, *, disable_notification=False):
    """Фото по ссылке _cover_file(): встроенная обложка грузится с диска один раз, дальше — по file_id."""
    if not str(ref).startswith("cover:"):
        return B.tg("sendPhoto", chat_id=chat, photo=ref, caption=caption, parse_mode="HTML", reply_markup=markup, disable_notification=disable_notification)
    seed(con)
    r = con.execute("SELECT * FROM post_covers WHERE id=?", (int(ref[6:]),)).fetchone()
    if not r:
        raise B.TgError("обложка удалена")
    if r["file_id"]:
        try:
            return B.tg("sendPhoto", chat_id=chat, photo=r["file_id"], caption=caption, parse_mode="HTML",
                        reply_markup=markup, disable_notification=disable_notification)
        except B.TgUncertain:
            raise
        except B.TgError:
            if not r["path"]:
                raise
    m = _upload(chat, os.path.join(COVER_DIR, r["path"]), caption, markup, disable_notification=disable_notification)
    con.execute("UPDATE post_covers SET file_id=? WHERE id=?", (m["photo"][-1]["file_id"], r["id"]))
    con.commit()
    return m


def cover_kb(con, d):
    rows = []
    sug = d.get("suggest")
    for r in sorted(covers(con), key=lambda r: r["id"] != sug)[:24]:
        mark = "✅ " if d.get("cover") == r["id"] else ("⭐ " if r["id"] == sug else "")
        rows.append((mark + r["name"], f"po:cset:{r['id']}"))
    out = [rows[i:i + 2] for i in range(0, len(rows), 2)]
    out.insert(0, [(("✅ " if d.get("cover") == "manual" else "") + "📤 Загрузить готовую", "po:upload")])
    out.append([(("✅ " if d.get("cover") == "gen" else "") + "🎨 Сгенерировать из фото", "po:gen")])
    out.append([(("✅ " if not d.get("cover") else "") + "🚫 Без обложки", "po:cset:none")])
    out.append([("↩️ К превью", "po:back")])
    return B.kb(out)


# ---------- своя обложка: фото заведения + наше оформление (cover_gen.py, нужен Pillow) ----------

def download(file_id, tries=3):
    """Файл из Telegram → bytes. Сеть иногда подвисает — до 3 попыток, как и при загрузке."""
    path = B.tg("getFile", file_id=file_id)["file_path"]
    for i in range(tries):
        c = B.FastHTTPS("api.telegram.org", timeout=30)
        try:
            c.request("GET", f"/file/bot{B.TOKEN}/{path}")
            r = c.getresponse()
            data = r.read()
        except (OSError, http.client.HTTPException) as e:
            if i == tries - 1:
                raise B.TgError(f"скачивание фото: {e.__class__.__name__}: {e}")
            log.warning("posting download retry %s: %s", i + 1, e)
            time.sleep(2 * (i + 1))
            continue
        finally:
            c.close()
        if r.status != 200:
            raise B.TgError(f"getFile download: {r.status}")
        return data


def make_cover(con, uid, chat, photo_fid, quiet=False):
    """Собирает обложку из фото и текста черновика, ставит её в черновик. True — получилось."""
    d = _get(con, uid)
    try:
        import cover_gen as CG
    except ImportError:
        B.send(chat, "❌ На сервере нет Pillow: <code>apt install -y python3-pil</code>, потом перезапуск бота.")
        return False
    try:
        jpg = CG.render(download(photo_fid), CG.from_post(d.get("text", "")))
        m = _upload_bytes(chat, jpg, "", None)
    except Exception as e:
        log.exception("posting: cover gen")
        B.send(chat, f"❌ Не получилось собрать обложку: {html.escape(str(e))[:200]}")
        return False
    try:   # служебное фото убираем — обложка будет в превью
        B.tg("deleteMessage", chat_id=chat, message_id=m["message_id"])
    except B.TgError:
        pass
    d.update(cover="gen", gen_fid=m["photo"][-1]["file_id"], gen_src=photo_fid)
    d.pop("wait", None)
    _set(con, uid, d)
    return True


def refresh_cover(con, uid, chat):
    """Текст поменялся — своя обложка пересобирается из того же фото (ставка, фишка и т. п.)."""
    d = _get(con, uid)
    if d.get("cover") == "gen" and d.get("gen_src"):
        make_cover(con, uid, chat, d["gen_src"])


# ---------- «Индекс зарплат HoReCa» (/zp_post, только ADMIN_IDS) ----------
MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь"]


def _index_month():
    """Месяц выпуска: в первую неделю месяца — прошлый (индекс за 30 дней), дальше — текущий. → (ключ, «ноябрь», год)."""
    t = time.gmtime(time.time() + 3 * 3600)
    y, m = t.tm_year, t.tm_mon
    if t.tm_mday <= 7:
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y}-{m:02d}", MONTHS[m - 1], y


def _prev_key(key):
    y, m = map(int, key.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y}-{m:02d}"


def zp_post(con, uid, chat):
    """Индекс в черновик: картинка + текст с выводами, превью с обычными кнопками. В канал — только по кнопке."""
    rows, n = B.ZP.index_data(con)
    if not rows:
        B.send(chat, "📊 Для индекса мало данных: ни у одной профессии нет вилки по всем трём ступеням опыта.")
        return
    key, mon, year = _index_month()
    r = con.execute("SELECT value FROM state WHERE key=?", (f"zp_index:{_prev_key(key)}",)).fetchone()
    prev = json.loads(r[0]) if r else None
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, ?)", (f"zp_index:{key}", json.dumps(
        {x["prof"]: {"unit": x["unit"], "t": x["t"]} for x in rows})))
    con.commit()
    facts = B.ZP.index_facts(rows, prev)
    e = html.escape
    text = "\n".join(["#индекс", "", f"📊 <b>Индекс зарплат HoReCa — {mon} {year}</b>",
                      "Сколько платят в Москве и МО по вакансиям нашего канала за 30 дней — по опыту.", ""] +
                     [f"• {e(x)}" for x in facts] +
                     ["", "ℹ️ Считаем фиксированную часть ставки. Кальянщикам и барменам часто добавляют % от кассы "
                          "и чаевые — на руки выходит больше.",
                      "", "Посчитать свою вилку по опыту и району → @delaidelo24bot", "", e(FOOTER)])
    try:
        import cover_gen as CG
        jpg = CG.render_index(rows, f"HoReCa  ·  Москва и МО  ·  {mon} {year}", f"по {n} {'вакансии' if n % 10 == 1 and n % 100 != 11 else 'вакансиям'} канала за 30 дней")
        m = _upload_bytes(chat, jpg, "", None)
        fid = m["photo"][-1]["file_id"]
        try:
            B.tg("deleteMessage", chat_id=chat, message_id=m["message_id"])
        except B.TgError:
            pass
    except ImportError:
        fid = None
        B.send(chat, "⚠️ Нет Pillow — индекс без картинки (<code>apt install -y python3-pil</code>).")
    except Exception as ex:
        log.exception("posting: index image")
        fid = None
        B.send(chat, f"⚠️ Картинка не собралась: {html.escape(str(ex))[:200]} — индекс без картинки.")
    _set(con, uid, {"src": html.unescape(re.sub(r"<[^>]+>", "", text)), "text": text, "by": "manual", "kind": "index",
                    "rate_snapshot": B.RC.prepare(con, key),
                    "tags": ["#индекс"], "contacts": [], "cover": "gen" if fid else None, "gen_fid": fid})
    preview(con, uid, chat)


def index_tick(con):
    """1-го числа с 12:00 МСК — индекс админам на проверку (один раз за месяц)."""
    t = time.gmtime(time.time() + 3 * 3600)
    if t.tm_mday != 1 or t.tm_hour < 12:
        return
    key = f"zp_index_sent:{t.tm_year}-{t.tm_mon:02d}"
    if con.execute("SELECT 1 FROM state WHERE key=?", (key,)).fetchone():
        return
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, '1')", (key,))
    con.commit()
    index_to_admins(con, "📊 Индекс зарплат за месяц — проверь и опубликуй (в канал сам не уйдёт).")


def index_to_admins(con, note):
    """Индекс — черновиком каждому админу; незаконченный черновик не затираем."""
    for aid in B.ADMIN_IDS:
        try:
            if _get(con, aid):
                B.send(aid, note + "\nСейчас у тебя открыт другой черновик — закончи его и пришли /zp_post.")
            else:
                B.send(aid, note)
                zp_post(con, aid, aid)
        except Exception:
            log.exception("posting: index to admins")


# ---------- превью и кнопки ----------

REFERRAL_BUTTON_LABELS = {"friend": IV.CTA, "colleague": IV.ARTICLE}
BOT_LABEL = "🤖 Перейти в бот"
SHARE_LABEL = "📤 Поделиться с коллегой"
BUTTON_CHOICES = {**REFERRAL_BUTTON_LABELS, "bot": BOT_LABEL,
                  "share": SHARE_LABEL, "custom": "🔗 Своя кнопка со ссылкой",
                  "bot_share": "🤖 Бот + 📤 Поделиться с коллегой",
                  "bot_colleague": "🤖 Бот + " + IV.ARTICLE}


# Одно ожидание ввода на редактора. После перезапуска пост и очередь не меняются.
_button_edits = {}


def _button_version(d):
    fields = ("original", "original_entities", "original_photo", "button", "referral_button", "share_post")
    return hashlib.sha256(json.dumps([d.get(k) for k in fields], sort_keys=True).encode()).hexdigest()[:12]


def _edit_rows(d, qid=0):
    prefix = f"po:be:{qid}:{_button_version(d)}:"
    rows = [[("✏️ Исправить текст", prefix + "text"), ("🔘 Кнопки", prefix + "buttons")]]
    if d.get("button") or d.get("referral_button"):
        label = "➖ Убрать «Поделиться»" if d.get("share_post") else "➕ Поделиться с коллегой"
        rows.append([(label, prefix + "toggle")])
    if qid:
        rows.append([("🖼 Обложка", prefix + "photo")])
    if d.get("original_photo"):
        rows.append([("🚫 Убрать обложку", prefix + "remove")])
    return rows


def _button_choice(kind):
    if kind == "share":
        return {"share_post": True}
    if kind in REFERRAL_BUTTON_LABELS:
        return {"referral_button": kind}
    choice = {"button": [BOT_LABEL, f"https://t.me/{B.BOT_USERNAME}?start=channel_post"]}
    if kind == "bot_share":
        choice["share_post"] = True
    elif kind == "bot_colleague":
        choice["referral_button"] = "colleague"
    return choice


def _edit_target(con, uid, qid, version, mid):
    if qid:
        row = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
        d = _queued_draft(row) if row else {}
    else:
        row = None
        d = _get(con, uid)
        if d.get("preview_mid") != mid or d.get("wait"):
            return None, None
    if d.get("kind") != "button" or _button_version(d) != version:
        return None, None
    return d, row


def _save_button_edit(con, uid, chat, d, row):
    if not _check_len(con, chat, d):
        return False
    if row is None:
        return _save_original_preview(con, uid, chat, d)
    # Обе копии текста меняем вместе. Время не трогаем.
    with con:
        updated = con.execute("UPDATE post_queue SET text=?, draft=?, file_id=? WHERE id=? AND status='wait' AND draft=?",
                              (d["text"], json.dumps(d, ensure_ascii=False), d.get("original_photo"), row["id"], row["draft"]))
    if updated.rowcount:
        B.send(chat, "✅ Пост обновлён. Время публикации сохранено.")
        queue_one(con, chat, row["id"])
    else:
        B.send(chat, "Пост уже изменён или отправлен. Правка не сохранена.")
    return True


def _edit_button_action(con, uid, chat, mid, parts):
    if len(parts) != 5 or not parts[2].isdigit():
        return
    qid, version, action = int(parts[2]), parts[3], parts[4]
    if action == "cancel":
        pending = _button_edits.get(uid)
        if pending and pending[0] == version:
            _button_edits.pop(uid, None)
            B.send(chat, "Правка отменена. Пост сохранён без изменений.")
        _markup(chat, mid, None)
        return
    d, row = _edit_target(con, uid, qid, version, mid)
    if not d:
        B.send(chat, "Эта карточка устарела. Открой актуальное превью или /ochered.")
        return
    _button_edits.pop(uid, None)
    if action == "buttons":
        prefix = f"po:be:{qid}:{version}:"
        rows = [[(label, prefix + kind)] for kind, label in BUTTON_CHOICES.items()]
        rows.append([("↩️ Назад", prefix + "back")])
        _markup(chat, mid, B.kb(rows))
        return
    if action in ("back", "custom"):
        if qid:
            _markup(chat, mid, None)
            queue_one(con, chat, qid)
        else:
            _markup(chat, mid, _kb(con, d))
        if action == "back":
            return
    if action in ("text", "custom", "photo"):
        _qedit_set(con, uid, None)
        _pop_wait_q(con, uid)
        token = os.urandom(6).hex()
        prompt = ("Скопируй пост и пришли исправленный текст целиком с нужным форматированием. Кнопки и обложка сохранятся."
                  if action == "text" else "Пришли название кнопки и ссылку https:// на двух отдельных строках.")
        if action == "photo":
            prompt = "Пришли новую обложку как фото. Текст и кнопки сохранятся."
        if qid:
            prompt += "\nПока идёт правка, публикация остаётся в расписании."
        B.send(chat, prompt, B.kb([[("↩️ Отменить правку", f"po:be:{qid}:{token}:cancel")]]))
        _button_edits[uid] = (token, qid, version, mid, action, time.monotonic() + 900)
        return
    if action == "remove" and d.get("original_photo"):
        d.pop("original_photo")
    elif action == "toggle" and (d.get("button") or d.get("referral_button")):
        d["share_post"] = not d.get("share_post")
    elif action == "toggle":
        return
    elif action in BUTTON_CHOICES:
        for key in ("button", "referral_button", "share_post"):
            d.pop(key, None)
        d.update(_button_choice(action))
    else:
        return
    _save_button_edit(con, uid, chat, d, row)


def _edit_button_message(con, msg):
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    pending = _button_edits[uid]
    _, qid, version, mid, action, until = pending
    d, row = _edit_target(con, uid, qid, version, mid)
    if not d or time.monotonic() > until:
        _button_edits.pop(uid, None)
        B.send(chat, "Правка устарела. Ничего не изменено. Открой актуальную карточку.")
        return
    if action == "photo":
        if not msg.get("photo"):
            B.send(chat, "Пришли обложку как фото или отмени правку.")
            return
        d["original_photo"] = msg["photo"][-1]["file_id"]
        if _save_button_edit(con, uid, chat, d, row):
            _button_edits.pop(uid, None)
        return
    text = msg.get("text") or ""
    if not text.strip() or msg.get("forward_origin") or msg.get("forward_from_chat") or msg.get("forward_from"):
        B.send(chat, "Пришли новое сообщение текстом без пересылки или отмени правку.")
        return
    if action == "custom":
        button = _parse_button(text)
        if not button:
            B.send(chat, "Укажи название и полную ссылку https:// на двух строках.")
            return
        d.pop("referral_button", None)
        d["button"] = button
    else:
        d["original"] = text
        d["original_entities"] = msg.get("entities") or []
        d["text"] = entities_html(text, d["original_entities"])
    if _save_button_edit(con, uid, chat, d, row):
        _button_edits.pop(uid, None)


def _original_rows(d, post_url=None):
    rows = [[tuple(d["button"])]] if d.get("button") else []
    label = REFERRAL_BUTTON_LABELS.get(d.get("referral_button"))
    if label:
        rows.append([(label, "po:preview_button")])
    if d.get("share_post"):
        url = ("https://t.me/share/url?" + urlencode({"url": post_url})
               if post_url else "po:preview_button")
        rows.append([(SHARE_LABEL, url)])
    return rows


def _fixed_sound(d):
    return d.get("kind") == "index" or is_salary_index(d.get("text") or "")


def _sound_rows(d, qid=0):
    if _fixed_sound(d):
        return []
    label = "🔕 Без звука" if d.get("silent") else "🔔 Со звуком"
    return [[(label, f"po:sound:{qid}:{int(not d.get('silent'))}")]]


def _sound_params(d):
    return {"disable_notification": True} if d.get("silent") and not _fixed_sound(d) else {}


def _kb(con, d):
    if d.get("kind") == "button":
        rows = [*_original_rows(d),
                [("✅ Опубликовать", "po:pub"), ("🕒 Запланировать", "po:sched")],
                *_sound_rows(d),
                *_edit_rows(d),
                [("🖼 Обложка", "po:original_cover")],
                [("❌ Отмена", "po:cancel")]]
        return B.kb(rows)
    back = [[(f"🕒 Вернуть на {time.strftime('%d.%m %H:%M', time.gmtime(d['requeue_at'] + MSK))}", "po:requeue")]] \
        if d.get("requeue_at") and d["requeue_at"] > time.time() else []
    return B.kb(back + [[("✅ Опубликовать", "po:pub"), ("🕒 Запланировать", "po:sched")],
                 *_sound_rows(d),
                 [("🔁 Переписать ещё", "po:redo"), ("✏️ Исправить", "po:edit")],
                 [(("🖼 Обложки" if not d.get("cover") else f"🖼 Обложка: {_cover_label(con, d)}")[:60], "po:cover")],
                 [("❌ Отмена", "po:cancel")]])


def _limit(con, d):
    return CAPTION_MAX if _cover_file(con, d) else TEXT_MAX


def _nums(t):
    """Числа от 100: «4 500», «4.500», «4500» → 4500; «110-120 тыс» → 110, 120."""
    t = re.sub(r"(?<=\d)[\s\u00a0.,](?=\d{3}(?!\d))", "", html.unescape(re.sub(r"<[^>]+>", "", t or "")))
    return {int(x) for x in re.findall(r"\d+", t) if 100 <= int(x) < 10_000_000}


DISCR_RE = re.compile(r"девушк|\bпарн(?:я|ей|и)\b|мужчин|женщин|\bдо\s+\d{2}\s*лет|от\s+\d{2}\s+до\s+\d{2}\s*лет|"
                      r"славян|внешност|национальн|гражданств|прописк|\bрегистрац", re.I)


def _digits(x):
    return re.sub(r"\D", "", x)[-10:]


def dup_post(con, d, days=21):
    """Номер поста канала за 3 недели с тем же телефоном или @ником, или None."""
    keys = [c.lower() for c in d.get("contacts", []) if c.startswith("@")] + \
           [_digits(c) for c in d.get("contacts", []) if len(_digits(c)) == 10]
    if not keys or con is None:
        return None
    since = int(time.time()) - days * 86400
    for r in con.execute("SELECT message_id, text FROM posts WHERE date>=? ORDER BY date DESC LIMIT 400", (since,)):
        low, dig = (r["text"] or "").lower(), re.sub(r"\D", "", r["text"] or "")
        if any((k.startswith("@") and k in low) or (not k.startswith("@") and k in dig) for k in keys):
            return r["message_id"]
    return None


def bad_numbers(d):
    """Числа из заголовка (ставка), которых нет в исходнике: «5 000» при «500 р/ч, 2 500 смена»."""
    head = d.get("text", "").split("<blockquote", 1)[0]
    explicit = {int(x) * 1000 for x in re.findall(
        r"(?i)\b(?:выход|ставка|оплата|смена)\s*[:–—-]?\s*(\d{1,3})\s*т\b(?=\s*$)", d.get("src", ""), re.M)}
    src = explicit | _nums(d.get("src", "")) | {n * 1000 for n in _nums(d.get("src", "")) if n < 1000} | \
        {int(round(float(x.replace(",", ".")) * 1000)) for x in
         re.findall(r"(\d+(?:[.,]\d)?)\s*(?:к|k|тыс)\b", d.get("src", ""), re.I)}   # «5 к смена» = 5 000
    for left, right in re.findall(r"(?<![\d.,])(\d{1,3})\s*[-–—]\s*(\d{1,3})\s*(?:к|k|тыс)\b", d.get("src", ""), re.I):
        src.update((int(left) * 1000, int(right) * 1000))
    return sorted(n for n in _nums(head) - src if not re.search(rf"#\w*{n}", head))


def critical(d, con=None):
    """То, что нельзя публиковать одним нажатием: выдуманная ставка и повтор. Перед публикацией — подтверждение."""
    out = []
    if d.get("by") == "gpt" and d.get("shared_pay_check"):
        out.append("у должностей с разными ставками повторяется условие оплаты. Сверь с исходником")
    if d.get("by") == "raw" and d.get("local_summary"):
        out.append("автоматическая выжимка может пропустить условия. Сверь с исходником")
    bad = bad_numbers(d) if d.get("by") == "gpt" else []
    if bad:
        out.append("ставка в заголовке: " + ", ".join(f"{n:,}".replace(",", " ") for n in bad)
                   + " — такого числа нет в исходнике")
    n = dup_post(con, d)
    if n:
        out.append(f"этот контакт уже был в <a href=\"{B.post_link(n)}\">посте №{n}</a> за 3 недели — не повтор ли?")
    return out


def _crit_key(d):
    return hashlib.md5((d.get("text", "") + "|" + str(d.get("cover"))).encode()).hexdigest()[:12]


def guard(con, uid, chat, d, act):
    """True — можно публиковать/планировать. Иначе спрашиваем подтверждение (кнопки po:pubok / po:schedok)."""
    crit = critical(d, con)
    if not crit or d.get("crit_ok") == _crit_key(d):
        return True
    B.send(chat, "⚠️ <b>Перед публикацией проверь:</b>\n• " + "\n• ".join(crit)
           + "\n\nЕсли всё верно — подтверди. Если нет — «✏️ Исправить».",
           B.kb([[("✅ Проверил, всё верно", f"po:{act}ok")], [("✏️ Исправить", "po:edit")]]))
    return False


def checks(d, con=None):
    """Предупреждения к превью: выдуманные цифры, нет контакта, адреса, ставки, хэштега; закрыта; дубль; дискриминация."""
    out = []
    src = d.get("src", "")
    if B.is_closed(src):
        out.append("⚠️ В исходнике написано, что вакансия закрыта / неактуальна.")
    n = dup_post(con, d)
    if n:
        out.append(f"⚠️ Похоже, уже публиковали: <a href=\"{B.post_link(n)}\">пост №{n}</a> (тот же контакт).")
    if d.get("by") == "gpt" and not re.search(r"^#", d.get("text", "")):
        out.append("⚠️ Не понял профессию — хэштега нет. Добавь через «✏️ Исправить».")
    plain = html.unescape(re.sub(r"<[^>]+>", "", d.get("text", "")))
    kinds = {"пол": r"девушк|\bпарн(?:я|ей|и)\b|мужчин|женщин", "возраст": r"\bдо\s+\d{2}\s*лет|от\s+\d{2}\s+до\s+\d{2}\s*лет",
             "внешность": r"славян|внешност", "национальность": r"национальн",
             "гражданство/прописка": r"гражданств|прописк|\bрегистрац"}
    bad = [k for k, rx in kinds.items() if re.search(rx, plain, re.I)]
    if d.get("gender_cut") and d.get("by") == "gpt":
        out.append("ℹ️ Убрал требование к полу — в вакансиях его указывать нельзя: «"
                   + "», «".join(html.escape(x) for x in d["gender_cut"][:3])
                   + "». Если это не про пол — верни через «✏️ Исправить».")
    if d.get("citizen_cut") and d.get("by") == "gpt":
        out.append("ℹ️ Убрал требование к гражданству — в объявлении его писать нельзя: «"
                   + "», «".join(html.escape(x) for x in d["citizen_cut"][:2])
                   + "». Если нужно — верни через «✏️ Исправить».")
    if bad:
        out.append("⚠️ Есть требования: " + ", ".join(bad) + " — в объявлениях о работе такое могут счесть "
                   "дискриминацией. Лучше убрать через «✏️ Исправить».")
    head = d.get("text", "").split("<blockquote", 1)[0]
    bad = bad_numbers(d)
    if bad and d.get("by") == "gpt":
        out.append("⚠️ В заголовке есть числа, которых нет в исходнике: " + ", ".join(f"{n:,}".replace(",", " ")
                                                                                 for n in bad) + " — проверь ставку.")
    if d.get("by") == "gpt":
        import vacancy_review
        omissions = vacancy_review.omissions(d.get("src") or "", d.get("text") or "")
        omissions.extend(vacancy_guard.warnings(d.get("src") or "", d.get("text") or ""))
        if omissions:
            out.append("⚠️ Проверь совпадение с исходником — " + html.escape(", ".join(omissions)))
        cut = cut_words(html.unescape(re.sub(r"<[^>]+>", " ", d.get("text", ""))), d.get("src", ""))
        if cut:
            out.append("⚠️ Похоже, обрезано слово: " + ", ".join(f"«{a}» (в исходнике «{b}»)" for a, b in
                                                               sorted(cut.items())[:4]) + " — поправь через «✏️ Исправить».")
    if not d.get("contacts"):
        out.append("⚠️ Контакт для отклика не нашёл — добавь через «✏️ Исправить».")
    if d.get("by") == "gpt" and d.get("no_place"):
        out.append("⚠️ Нет адреса или метро — если в исходнике есть, добавь через «✏️ Исправить».")
    first = re.sub(r"<[^>]+>", "", head).split("\n")
    titles = [l for l in first if l.startswith(tuple(PROF_EMOJI.values()) + ("💼",))]
    if d.get("by") == "gpt":
        for line in titles:
            role, _, amount = line.partition(" — ")
            if re.search(r"\d", amount) and "₽" in amount and not UNIT_RE.search(amount) and not re.search(r"\d+\s*ч\b", amount):
                out.append(f"⚠️ {html.escape(role)} — проверь, за какой период указана ставка. В заголовке нет единицы оплаты.")
    if d.get("by") == "gpt" and titles and not any(re.search(r"\d", l) for l in titles):
        out.append("⚠️ В заголовке нет суммы ставки — проверь исходник.")
    return out


def preview(con, uid, chat):
    """Пост так, как он уйдёт в канал (с обложкой — фото с подписью), и кнопки под ним."""
    d = _get(con, uid)
    text = d.get("text", "")
    if d.get("kind") != "button":
        d["text"] = text = _clean_location_lines(text)
    notes = checks(d, con) if d.get("kind") != "index" else []
    if d.get("by") == "gpt" and d.get("shared_pay_check"):
        notes.append("⚠️ При разных ставках модель повторила условия оплаты. Не включил их в пост: "
                     + html.escape("; ".join(d["shared_pay_check"])) + ". Сверь с исходником и дополни через «✏️ Исправить».")
    if d.get("by") == "raw":
        why = html.escape(d.get("rewrite_error") or "Нет структурированного ответа YandexGPT")
        mode = "Собрал краткий черновик по исходнику. Проверь условия" if d.get("local_summary") else "Сохранил очищенный исходник"
        notes.append(f"⚠️ {why}. {mode}. «🔁 Переписать ещё» или «✏️ Исправить».")
    if plain_len(text) > _limit(con, d):
        notes.append(f"⚠️ {plain_len(text)} знаков, лимит {_limit(con, d)}"
                     + (" для поста с обложкой" if _cover_file(con, d) else "") + " — сократи («✏️ Исправить»).")
    if notes:   # отдельной строкой только предупреждения; сам пост — следующим сообщением
        B.send(chat, "\n".join(notes))
    fid = _cover_file(con, d)
    message = None
    if fid and plain_len(text) <= CAPTION_MAX:
        try:
            message = send_photo(con, chat, fid, text, _kb(con, d))
        except B.TgError as e:
            log.warning("posting preview photo: %s", e)
    if message is None:
        message = B.send(chat, text, _kb(con, d))
    if isinstance(message, dict) and message.get("message_id"):
        d["preview_mid"] = message["message_id"]
        _set(con, uid, d)


def start(con, msg, force=False):
    """Новое сообщение — предлагаем выбрать, как подготовить пост."""
    if not enabled():
        return False
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    original = msg.get("text") or msg.get("caption") or ""
    raw = norm_text(original)
    forwarded = bool(msg.get("forward_origin") or msg.get("forward_from_chat") or msg.get("forward_from"))
    if len(raw.strip()) < MIN_LEN and not (forwarded or force):
        return False
    if not raw.strip() and msg.get("media_group_id"):
        return True   # остальные фото альбома: подпись приходит только с одним из них
    if not raw.strip():
        B.send(chat, "В пересланном посте нет текста (длинные подписи с Premium Telegram боту не отдаёт). "
                     "Скопируй текст и пришли сообщением.")
        return True
    source_id = msg["message_id"]
    _set(con, uid, {"wait": "mode", "source_id": source_id, "source_msg": msg})
    B.send(chat, "Что сделать с постом?", B.kb([
        [("➕ Добавить кнопку к исходному тексту", f"po:mode_button:{source_id}")],
        [("✍️ Переписать вакансию", f"po:mode_rewrite:{source_id}")],
        [("❌ Отмена", f"po:mode_cancel:{source_id}")],
    ]))
    return True


def _start_rewrite(con, uid, chat, msg):
    raw = norm_text(msg.get("text") or msg.get("caption") or "")
    src_user, src_title = source_of(msg)
    skip = [src_user, B.channel_username() or "", B.BOT_USERNAME, "delaijobchat"]
    tags = hashtags(raw, B.post_tags(raw))
    prof = (PB.find_profs(raw, tags + B.post_tags(raw), B.PROF_TAGS) or [None])[0]
    d = {"src": raw, "src_user": src_user, "src_title": src_title,
         "photo": (msg.get("photo") or [{}])[-1].get("file_id"), "prof": prof, "tags": tags,
         "contacts": contacts(clean(raw, skip), skip),
         # обложку выбирают кнопкой; подходящая (администратор/менеджер по тексту → профессия → общая) — ⭐ первой
         "cover": None, "suggest": pick_cover(con, raw, prof)}
    B.send(chat, "✍️ Переписываю…")
    _rewrite(con, uid, d)
    preview(con, uid, chat)


def _send_original(chat, d, markup=None):
    params = _sound_params(d) if chat == B.CHANNEL else {}
    if markup is None and (chat != B.CHANNEL or d.get("button")):
        rows = [[tuple(d["button"])]] if chat == B.CHANNEL else _original_rows(d)
        markup = B.kb(rows)
    if d.get("original_photo"):
        return B.tg("sendPhoto", chat_id=chat, photo=d["original_photo"], caption=d["original"],
                    caption_entities=d["original_entities"], reply_markup=markup, **params)
    return B.tg("sendMessage", chat_id=chat, text=d["original"],
                entities=d["original_entities"], disable_web_page_preview=True, reply_markup=markup, **params)


def _publish_original(con, d):
    message = _send_original(B.CHANNEL, d)
    label = REFERRAL_BUTTON_LABELS.get(d.get("referral_button"))
    post_id = message["message_id"]
    if d.get("analytics"):
        message["_editorial"] = True
    # The post already exists. Never resend it if the second button fails.
    try:
        if d.get("share_post"):
            username = message.get("chat", {}).get("username") or B.channel_username()
            if not username:
                message["_button_warning"] = True
            else:
                rows = _original_rows(d, f"https://t.me/{username}/{post_id}")
                if label:
                    if not B.IV.attach_post_button(con, post_id, label, first_button=d.get("button"),
                                                   share_button=rows[-1][0]):
                        message["_button_warning"] = True
                else:
                    B.tg("editMessageReplyMarkup", chat_id=B.CHANNEL, message_id=post_id,
                         reply_markup=B.kb(rows))
        elif label and d.get("button"):
            if not B.IV.attach_post_button(con, post_id, label, first_button=d["button"]):
                message["_button_warning"] = True
        elif label:
            B.IV.attach_post_button(con, post_id, label)
    except Exception as exc:
        if "message is not modified" not in str(exc).lower():
            log.exception("Could not update buttons on published post %s", post_id)
            message["_button_warning"] = True
    return message


def _parse_button(text):
    label, _, url = text.strip().partition("\n")
    label, url = label.strip(), url.strip()
    try:
        target = urlsplit(url)
        valid = url.startswith(("https://", "http://")) and target.hostname and not any(c.isspace() for c in url)
    except ValueError:
        valid = False
    return [label, url] if label and valid else None


def _button_input(con, uid, chat, d, text):
    button = _parse_button(text)
    if not button:
        B.send(chat, "Пришли подпись кнопки на первой строке и полную ссылку https:// или http:// на второй.")
        return
    _preview_original(con, uid, chat, d["source_msg"], {"button": button})


def _preview_original(con, uid, chat, msg, button):
    original = msg.get("text") or msg["caption"]
    entities = msg.get("entities" if msg.get("text") else "caption_entities") or []
    draft = {"kind": "button", "original": original, "original_entities": entities,
             "text": entities_html(original, entities), **button}
    _save_original_preview(con, uid, chat, draft)


def _save_original_preview(con, uid, chat, draft):
    try:
        m = _send_original(chat, draft, _kb(con, draft))
    except B.TgError as e:
        B.send(chat, f"Не удалось показать пост с кнопкой: {html.escape(str(e))}.")
        return
    old_mid = draft.get("preview_mid")
    draft["preview_mid"] = m["message_id"]
    _set(con, uid, draft)
    if old_mid and old_mid != draft["preview_mid"]:
        _markup(chat, old_mid, None)
    return True


HAS_NOEXP_RE = re.compile(r"опыт\w*\s+(?:работы\s+)?не\s+(?:обязател|требу|нуж|важ)|без\s+опыта|научим|обучим|обучение с нуля", re.I)


def ensure_noexp(g, src):
    """Если в исходнике «опыт не нужен / научим», а нейросеть это потеряла — ставим первым требованием."""
    note = _beginner_note(src).lower()
    pos = [p for p in g.get("positions", []) if isinstance(p, dict)]
    if not note or not pos:
        return g
    for p in pos:
        req = p.get("requirements") if isinstance(p.get("requirements"), list) else []
        have = any(isinstance(x, str) and HAS_NOEXP_RE.search(x) for x in req + (p.get("details") or []))
        if not have and len(pos) == 1:   # несколько должностей — не знаем, к какой относится
            p["requirements"] = [note] + [x for x in req if isinstance(x, str)]
    return g


WORD_RE = re.compile(r"[А-Яа-яЁё]{4,}")
OWN_WORDS = {"отклик", "анкету", "вакансию", "разместить", "ищешь", "оставь"}   # наши подписи, не из исходника


def cut_words(text, src):
    """Слова, которые нейросеть обрезала: «Красива форма» при «Красивая форма» в исходнике → {«красива»: «красивая»}.
    Только если в исходнике есть та же пара слов с полным словом (падежи вроде «администратор/а» не трогаем)."""
    low = re.sub(r"\s+", " ", (src or "").lower())
    have = set(re.findall(r"[а-яё]{4,}", low))
    toks = re.findall(r"[а-яё]+", (text or "").lower())
    out = {}
    for i, w in enumerate(toks):
        if len(w) < 4 or w in have or w in OWN_WORDS:
            continue
        # обрезка — одна потерянная гласная/й/ь в конце («красива(я)»); «работа/работать» — это пересказ, не трогаем
        for h in (h for h in have if h.startswith(w) and len(h) == len(w) + 1 and h[-1] in "аяеёиийоуюыьэ"):
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            prv = toks[i - 1] if i else ""
            if (nxt and f"{h} {nxt}" in low and f"{w} {nxt}" not in low) or \
                    (prv and f"{prv} {h}" in low and f"{prv} {w}" not in low):
                out[w] = h
                break
    return out


def mend(x, src):
    """Восстанавливает обрезанные слова по исходнику (регистр первой буквы сохраняем)."""
    fix = cut_words(x, src)
    def sub(m):
        w = m.group(0); f = fix.get(w.lower())
        return (f[:1].upper() + f[1:] if w[:1].isupper() else f) if f else w
    return WORD_RE.sub(sub, x) if fix else x


NOCALL_RE = re.compile(r"не\s+звон|без\s+звонков|звонки\s+не\s+принима|только\s+(?:сообщени|писать|пишите)", re.I)


def keep_nocall(g, src):
    """«НЕ ЗВОНИТЬ!» в исходнике, а нейросеть потеряла — дописываем в отклик: иначе работодателю начнут звонить."""
    note = g.get("contact_note") if isinstance(g.get("contact_note"), str) else ""
    if re.search(r"не\s+звон", src or "", re.I) and not NOCALL_RE.search(note):
        g["contact_note"] = (note.rstrip(" .;,") + ", не звонить") if note.strip() else "не звонить"
    return g


def _benefit_lines(src):
    for line in src.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        line = re.sub(r"^[^\w]+(?:\d[.)]\s+)?|^\d[.)]\s+", "", line).rstrip(" .;,!✅❗️")
        line = re.sub(r"(?i)^зп\b", "Зарплата", line)
        line = re.sub(r"(?i)\s+зп\b", " зарплаты", line)
        line = re.sub(r"(?i)\s+— без задержек$", " без задержек", line)
        if line:
            yield line


def _beginner_note(src):
    """Обучение сотрудников само по себе не означает приём без опыта."""
    explicit = taught = False
    for line in _benefit_lines(src):
        if re.search(r"без опыта.{0,12}не (?:бер|рассматр|приним)|не (?:бер[её]м|рассматриваем|принимаем) без опыта", line, re.I):
            return ""
        if re.fullmatch(r"опыт: любой опыт|рассматриваются кандидаты как с опытом работы, так и без него", line, re.I):
            explicit = True
            continue
        if re.search(r"\bопыт\b(?! (?:работы )?не (?:обязателен|нужен|требуется|важен))"
                     r"(?:(?: работы)?$|.{0,45}\b(?:от \d|обязателен|не менее|не меньше|\d+ (?:лет|год|мес)))", line, re.I):
            return ""
        if re.fullmatch(r"(?:(?:можно|бер[её]м|рассмотрим|рассматриваем|принимаем) )?без опыта(?: работы)?"
                        r"|опыт(?: работы)? не (?:обязателен|нужен|требуется|важен)", line, re.I):
            explicit = True
        elif re.fullmatch(r"(?:можно без опыта|опыт(?: работы)? не (?:требуется|обязателен))"
                          r"[\s.,!❗️;–—-]+(?:всему )?(?:научим|обучим)(?: с нуля)?", line, re.I):
            explicit = taught = True
        elif re.fullmatch(r"(?:обучение(?: профессии [а-яё-]+)?|научим|обучим) с нуля", line, re.I):
            taught = True
    if taught and explicit:
        return "Можно без опыта, всему научим"
    return "Научим с нуля" if taught else ("Можно без опыта" if explicit else "")


def _taxi_offer(line):
    """Сохраняем вместе лимит, географию и время. Не копируем произвольный хвост строки."""
    line = re.split(r"\.\s+(?=такси\b)|\s+\+\s+(?=частичная компенсация такси)", line, flags=re.I)[-1]
    line = re.split(r"\s*,\s*(?=стафф? |\d-х разовое питание)", line, flags=re.I)[0].strip()
    if re.fullmatch(r"если смена закончилась поздно, то оплачиваем такси", line, re.I):
        return "Оплата такси при позднем окончании смены"
    m = re.fullmatch(r"такси за сч[её]т заведения в пределах МКАД \(до (\d[\d ]*)\s*₽\)", line, re.I)
    if m:
        return f"Такси до {m[1].strip()} ₽ в МКАД"
    if re.search(r"\(такси после смены в пят\. и субб\. оплачивается\)$", line, re.I):
        return "Оплата такси после смены в пт и сб"
    line = re.sub(r"(?i)такси- +", "такси ", line)
    line = re.sub(r"(?i)\bмкад\b", "МКАД", line)
    line = re.sub(r"(?i)(\d+)%, если уезжаете после", r"\1% после", line)
    line = re.sub(r"(?i)(\d)\s*(?:₽|р(?:уб)?\b)", r"\1 ₽", line)
    line = re.sub(r"(?i)(такси \d{3,4})$", r"\1 ₽", line)
    if re.fullmatch(r"(?:(?:частичная )?компенсация (?:за |\d+% стоимости )?такси|(?:частичная )?оплата такси|оплачиваемое такси"
                    r"|корпоративное такси|такси (?:в пределах мкад в ночное время|оплачивается|за сч[её]т заведения))"
                    r"(?: ?(?:\(\d[\d ]* ₽\)|(?:до )?\d[\d ]* ₽|\d+%(?: после \d\d:\d\d)?|при задержках|\(при задержках\)"
                    r"|при закрытии смены после \d\d:\d\d|после \d\d:\d\d|в пятницу и субботу — \d+%))?", line, re.I):
        return line
    return ""


# Берём целые условия из исходника. Подсказки модели выбирают порядок внутри одного приоритета.
_BENEFITS = (
    ("food", r"вкусное питание два раза в день|бесплатное полноценное питание|еда и напитки по себестоимости|"
             r"(?:(?:бесплатное|горячее|двухразовое|тр[её]хразовое|[23](?:-х)?[ -]разовое|стафф?)[ -]){1,3}"
             r"питание(?: (?:для сотрудников|от ресторана|[23] раза в день|в смену))?"
             r"|питание (?:и форма|для сотрудников|[23] раза(?: в день)?(?: \(по выходным [23] раза\))?)"),
    ("contract", r"(?:официальное )?(?:оформление|трудоустройство) (?:по )?тк(?: рф)?(?: с первого рабочего дня)?"
                 r"|официальное (?:оформление|трудоустройство)"),
    ("pay", r"(?:(?:стабильные|еженедельные|ежедневные) )?(?:выплат[аы](?: зп| зарплаты| заработной платы)?"
            r"|оплата|зарплата|зп|заработная плата) (?:без задержек|ежедневно|еженедельно|каждую неделю"
            r"|кажды[ей] \d+ дней|каждые две недели|(?:2|два) раза в месяц|(?:сразу )?(?:после|в конце) смены)"
            r"(?: (?:строго )?без задержек)?|(?:ежедневные|еженедельные) выплаты"),
    ("home", r"(?:бесплатное (?:жиль[её]|проживание)|жиль[её] за сч[её]т компании)"),
    ("ride", r"(?:бесплатн(?:ый развоз|ая развозка)|развоз (?:после смены|до дома|за сч[её]т компании))"),
    ("start", r"(?:быстрый )?выход на работу в день обращения"),
    ("combine", r"можно совмещать(?: с (?:уч[её]бой|другой работой))?|гибкий график(?: работы)?"),
    ("support", r"на смене есть помощник|оплачиваем профильные курсы по кофейной индустрии и латте-арту"),
    ("bonus", r"премии(?: за качественную работу)?|медкнижка за сч[её]т (?:компании|заведения)"
              r"|униформа за сч[её]т организации|корпоративное обучение|бесплатное обучение"),
)
_COMMON = re.compile(r"^(?:общие условия|для всех(?: сотрудников)?|условия для всех|для обеих должностей)(?:$| *[:—-] *)", re.I)


def _shared_lines(lines, pos):
    """Только явный общий раздел или та же строка в каждой из разных должностей."""
    titles = {re.sub(r"[-\s]+", " ", _s(p.get("title")).casefold()) for p in pos}
    titles.discard("")
    shared, owners, seen = [], {}, set()
    common, role = False, None
    for line in lines:
        low = re.sub(r"[-\s]+", " ", line.casefold())
        if _COMMON.match(line):
            common, role = True, None
            line = _COMMON.sub("", line)
        elif len(titles) == len(pos) and all(t in low.split(", ") for t in titles):
            seen.update(titles)
            common, role = True, None
            continue
        elif low.translate(str.maketrans("aeop", "аеор")).rstrip(":") in (
                "мы предлагаем", "что мы предлагаем", "предоставляем") and len(seen) == len(pos):
            common, role = True, None
            continue
        else:
            title = next((t for t in sorted(titles, key=len, reverse=True)
                          if low == t or low.startswith((t + " ", t + ":"))), None)
            if title or line.endswith(":"):
                common, role = False, title
                if title:
                    seen.add(title)
                continue
        if common:
            shared.append(line)
        elif role:
            owners.setdefault(line, set()).add(role)
    shared.extend(x for x, roles in owners.items() if len(roles) == len(pos))
    return shared


def fix_highlight(g, src):
    pos = [p for p in g.get("positions", []) if isinstance(p, dict)]
    hints = [s.lower() for s in g["highlight"] if isinstance(s, str) and s.strip()] if isinstance(g.get("highlight"), list) else []
    multi = len(pos) > 1
    offers = {}
    taxi = []
    lines = list(_benefit_lines(src))
    if multi:
        lines = _shared_lines(lines, pos)
    for line in lines:
        if re.search(r"(?i)(?:^|\. )(?:различные )?конкурсы с вознаграждением(?: 💸)?$", line):
            offers["bonus"] = "Конкурсы с вознаграждением"
            continue
        if re.fullmatch(r"(?i)гибкий график *\( *есть возможность со[а-яё]+ с уч[её]бой *\)", line):
            line = "Гибкий график"
        if re.search(r"(?i)(?:^|\. )еда и напитки по себестоимости$", line):
            line = "Еда и напитки по себестоимости"
        if re.fullmatch(r"(?i)бесплатное питание, дружный коллектив", line):
            line = "Бесплатное питание"
        if re.fullmatch(r"(?i)быстрый выход на работу в день обращения", line):
            offers["start"] = "Выход в день обращения"
            continue
        if re.fullmatch(r"(?i)комфортная обстановка в коллективе, стабильные выплаты без задержек", line):
            line = "Стабильные выплаты без задержек"
        if re.fullmatch(r"(?i)оплата ежедневно", line):
            line = "Ежедневные выплаты"
        if re.fullmatch(r"(?i)(?:зарплата|за|выплаты) сразу после смены", line):
            line = "Выплаты сразу после смены"
        if re.fullmatch(r"(?i)вкусное питание два раза в день", line):
            line = "Питание 2 раза в день"
        if re.fullmatch(r"(?i)стафф? питание", line):
            line = "Стафф-питание"
        if re.fullmatch(r"(?i)(?:поддерживаем профессиональное развитие и )?оплачиваем (?:профильные )?курсы по кофейной индустрии и латте-арту", line):
            offers["support"] = "Оплата курсов по кофе и латте-арту"
            continue
        if re.search(r"\bтакси\b", line, re.I):
            taxi.append(_taxi_offer(line))
            continue
        if PREMIUM_RE.fullmatch(line):
            offers["bonus"] = "Премии"
        for kind, pattern in _BENEFITS:
            if re.fullmatch(pattern, line, re.I):
                offers.setdefault(kind, line)
                break
    perks = [x for x in g["perks"] if isinstance(x, str)] if isinstance(g.get("perks"), list) else []
    if not multi and (note := _beginner_note(src)):
        offers["experience"] = note
    elif not multi:
        perks = [x for x in perks if not re.fullmatch(r"без опыта|можно без опыта|опыт(?: работы)? не (?:нужен|обязателен|требуется)", x, re.I)]
    if len(taxi) == 1 and taxi[0] and len(taxi[0]) <= 70:
        value = taxi[0]
        if not any("такси" in str(p.get("pay")).lower() for p in pos):
            offers["taxi"] = value
            perks = [value] + [x for x in perks if "такси" not in x.lower()
                               or re.search(r"питани|скидк|выплат|преми", x, re.I)]
    if "taxi" not in offers and len(pos) == 1:
        pay = _s(pos[0].get("pay"), 400).lower()
        perks = [x for x in perks if not ("такси" in x.lower() and x.lower() in pay)]
    if "combine" in offers and "гибкий график" in offers["combine"].lower():
        if not any("гибкий график" in str(p.get("details")).lower() for p in pos):
            perks.append(offers["combine"])
    if "start" in offers:
        perks = [offers["start"] if x.lower() == "быстрый выход на работу" else x for x in perks]
    if multi:
        # Не дублируем локальное условие одной роли в общих плюсах.
        perks = [x for x in perks if not any(x.casefold() == str(d).casefold()
                 for p in pos for d in (p.get("details") or []))]
    if not multi and "food" in offers and "бесплат" not in offers["food"].lower() and not re.search(
            r"бесплат\w*.{0,30}питани|питани.{0,30}бесплат", src, re.I):
        def food_detail(x):
            if isinstance(x, str) and re.fullmatch(r"бесплатное питание(?: для стафф?а)?", x, re.I):
                return offers["food"]
            return x
        perks = [food_detail(x) for x in perks]
        for p in pos:
            if isinstance(p.get("details"), list):
                p["details"] = [food_detail(x) for x in p["details"]]
    g["perks"] = list(dict.fromkeys(perks))

    def hint_order(k):
        for i, hint in enumerate(hints):
            if (k == "taxi" and "такси" in hint) or hint in offers[k].lower():
                return i
        return len(hints)

    def rank(k):
        priority = 5
        if k == "experience":
            priority = 0
        elif k == "combine" and "график" in offers[k].lower():
            priority = 1
        elif k == "pay" and re.search(r"ежеднев|(?:после|в конце) смены", offers[k], re.I):
            priority = 2
        elif k in ("home", "ride", "taxi"):
            priority = 3
        elif k == "pay":
            priority = 4
        return priority, hint_order(k)

    g["highlight"] = [offers[k] for k in sorted(offers, key=rank) if len(offers[k]) <= 50]
    # Keep verified benefits that would otherwise disappear when priorities change.
    for k in ("pay", "home", "ride", "food"):
        if k in offers and not any(_dup(x, offers[k]) for x in g["perks"]):
            g["perks"].append(offers[k])
    return g


MONTHS_RE = r"(?:январ|феврал|март|апрел|ма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр)\w*"


def _one_day(src):
    """Подмена / разовая смена: «подмена», «подработка», «на 05.12», «на 31 декабря» — но не «открытие на 20 декабря»."""
    if re.search(r"подмен|разов\w*\s+(?:смен|выход|работ)|подработ|выход\w*\s+на\s+\d", src, re.I):
        return True
    if re.search(rf"\bна замену\s+(?:(?:завтра|сегодня)\s+)?\d{{1,2}}(?:\.\d{{2}}|\s+{MONTHS_RE})\b", src, re.I):
        return True
    for x in re.finditer(rf"\bна\s+\d{{1,2}}(?:\.\d{{2}}|\s+{MONTHS_RE})", src, re.I):
        if not re.search(r"запланирован|открыти|открыва|старт|запуск", src[max(0, x.start() - 40):x.start()], re.I):
            return True
    return False


def shift_dates(src):
    """Даты подмены: «8,9,10 декабря» → «8–10 декабря», «2.12, 3.12» → «2–3.12», «31 декабря … 1 января» →
    «31 декабря – 1 января». Одна дата — как есть."""
    src = PB.without_hours(src)
    ms = list(re.finditer(rf"(?<![:\d])\b(\d{{1,2}})((?:\s*(?:,|и|-|–|—|по)\s*\d{{1,2}}\b)*)\s+({MONTHS_RE})", src, re.I))
    if ms:
        a = ms[0]
        days = [a.group(1)] + re.findall(r"\d{1,2}", a.group(2))
        mon = a.group(3).lower()
        if re.search(r",|и", a.group(2)) and any(int(y)!=int(x)+1 for x,y in zip(days,days[1:])):
            return ", ".join(days) + " " + mon
        first = f"{days[0]}–{days[-1]} {mon}" if days[-1] != days[0] else f"{days[0]} {mon}"
        b = next((x for x in ms[1:] if x.group(3).lower()[:4] != mon[:4]), None)
        if b and len(days) == 1:
            last = ([b.group(1)] + re.findall(r"\d{1,2}", b.group(2)))[-1]
            return f"{days[0]} {mon} – {last} {b.group(3).lower()}"
        return first
    # Keep compact ranges and short years, without reading minutes as days.
    ds = []
    for x in re.finditer(r"(?<![\d.:])\b(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\.(\d{2})(?:\.(?:20)?\d{2})?(?!\d)(?![.:]\d)", src):
        if x[2] and 1 <= int(x[1]) <= int(x[2]) <= 31 and 1 <= int(x[3]) <= 12:
            ds.extend((str(day).zfill(len(x[1])), x[3]) for day in range(int(x[1]), int(x[2])+1))
        else:
            ds.append((x[2] or x[1], x[3]))
    full = re.findall(r"(?<![\d.])(?:0?[1-9]|[12]\d|3[01])\.(?:0[1-9]|1[0-2])\.20\d\d\b", src)
    if len(set(full)) == 1 and len(set(ds)) == 1:
        return full[0]
    ds = [x for k, x in enumerate(ds) if x not in ds[:k] and 1 <= int(x[0]) <= 31 and 1 <= int(x[1]) <= 12]
    if not ds:
        return ""
    (d1, m1), (d2, m2) = ds[0], ds[-1]
    if (d1, m1) == (d2, m2):
        return f"{d1}.{m1}"
    if not re.search(r"\d{1,2}\.\d{2}\s*(?:[-–—]|по)\s*\d{1,2}\.\d{2}", src) and any(
            x[1]!=y[1] or int(y[0])!=int(x[0])+1 for x,y in zip(ds,ds[1:])):
        return ", ".join(f"{d}.{m}" for d,m in ds)
    return f"{d1}–{d2}.{m1}" if m1 == m2 else f"{d1}.{m1}–{d2}.{m2}"


def keep_date(g, src):
    """Подмена / разовая смена на дату («На 1 декабря») — дата идёт первой в графике, нейросеть её теряет."""
    pos = [p for p in g.get("positions", []) if isinstance(p, dict)]
    if len(pos) > 1:
        src = "\n".join(_shared_lines(list(_benefit_lines(src)), pos))
    # Optional cover shifts are not an offer for a single day.
    src = "\n".join(line for line in src.splitlines() if not re.search(
        r"(?i)возможн\w*.*подмен|подмен\w*.*по желанию|иногда.*подмен", line))
    if not _one_day(src):
        return g
    if re.search(r"(?i)\b(?:без подмен\w*|подмен\w* не (?:нужн\w*|требу\w*)|не подмена|не разовая смена)\b", src):
        return g
    period = vacancy_guard.work_period(src)
    date = period or shift_dates(src)
    if not date and not re.search(
            r"(?im)^[^\w\n]*(?:(?:нужна|требуется|на) +)?(?:подмена|подмену|разовая смена|разовый выход)"
            r"(?:[ .!]*$| +(?:с +)?\d{1,2}:\d{2})", src):
        return g
    label = "Подмена" if re.search(r"\bподмен[ауы]\b", src, re.I) else "Разовая смена"
    if re.search(r"(?i)#ищу_подмену\b", src) and re.search(r"[–,]", date or ""):
        label = "Подмена"
    if period:
        label = "Подработка"
    if date:
        label += " · " + date
    hl = [x for x in (g.get("highlight") or []) if isinstance(x, str) and (not date or date not in x)]
    if period:
        hl = [x for x in hl if not re.match(r"(?i)разовая смена|подработка", x)]
    g["highlight"] = [label] + hl
    return g


def lift_fields(g):
    """Нейросеть иногда кладёт плюсы, фишку и отклик внутрь должности — поднимаем наверх, иначе они теряются."""
    for k in ("perks", "highlight", "contact_note"):
        top = g.get(k)
        empty = not top or (isinstance(top, list) and not any(isinstance(x, str) and x.strip() and x != "null" for x in top))
        if not empty:
            continue
        for p in g.get("positions") or []:
            if isinstance(p, dict) and p.get(k):
                g[k] = p[k]
                break
    return g


def _local_summary(base, tags, contacts_found):
    """Консервативная выжимка. Не угадываем должность по тегу или сумму по цифрам."""
    roles = {"кальянного мастера": "💨 Кальянный мастер",
             "официанта": "🍽 Официант", "бармена": "🍸 Бармен", "бариста": "☕ Бариста",
             "повара": "👨‍🍳 Повар", "хостес": "🛎 Хостес", "кальянщика": "💨 Кальянщик"}
    lines = [re.sub(r"^[^\w]+", "", s).strip() for s in tidy(base).splitlines() if s.strip()]
    if not lines or len(tags) > 1 or DISCR_RE.search(base):
        return
    first = lines[0].lower()
    found = [k for k in roles if re.search(r"\b"+k+r"\b", first)]
    if len(found) != 1 or re.search(r"\b(?:и|или)\b|[,/]", first):
        return
    wages = [s for s in lines if re.search(r"\d\s*(?:₽|руб|р\b|[кk]\b)", s, re.I)]
    if len(wages) != 1 or len(wages[0]) > 90 or not re.match(
            r"(?i)^(?:фикс[а]?|ставка|оклад|оплата|з/п|зарплата)\s*[:–—-]?\s*(?:от\s*)?\d", wages[0]):
        return
    title = roles[found[0]]
    venue = re.search("«[^»]+»", lines[0])
    address = next((s for s in lines if re.search(r"(?i)\b(?:ул\.|улица\b|просп\.|м\. |метро |адрес\b)", s)), "")
    details = []
    for line in lines[1:]:
        if line in (address, wages[0]) or not line:
            continue
        if re.search(r"(?i)отклик|резюме", line):
            continue
        match = re.search(r"(?i)\((опыт [^()]+)\)", line)
        if match:
            line = _cap(match[1])
        if re.search(r"(?i)выплат|график|смен[ыа]:|опыт|питани|чаев|чай\b|%|резюме|совмещ|штраф|удержан|стажиров|документ", line):
            details.append(line.rstrip(";,"))
    if not details:
        return
    e = html.escape
    where = " · ".join(filter(None, [venue[0] if venue else "", address]))
    head = ([" ".join(tags), ""] if tags else []) + [f"<b>{title} — {e(wages[0])}</b>"]
    if where:
        head.append("📍 " + e(where))
    combine = next((x for x in details if x.rstrip(".").lower() == "можно совмещать с другой работой"), None)
    if combine and len(details) > 1:
        head.append("⭐ Можно совмещать с другой работой")
        details.remove(combine)
    head += ["", "<blockquote expandable>" + "\n".join("• " + e(x) for x in dict.fromkeys(details)) + "</blockquote>"]
    if contacts_found:
        note = next((s for s in lines if re.search(r"(?i)резюме|фото", s) and "отклик" in s.lower()), "")
        note = re.sub(r"(?i)^отклик[^:]*:\s*[-—–]?\s*", "", note).strip(" .")
        head += ["", "📩 <b>Отклик:</b> " + e(", ".join(contacts_found)) + (f" ({e(note)})" if note else "")]
    result = "\n".join(head + ["", e(FOOTER)])
    return result if plain_len(result) <= CAPTION_MAX - 24 else None


def _messenger(note, src):
    """Только явный контекст связи. «Пишите Максу» и «менеджер Макс» — люди."""
    app = r"(?:telegram|телеграмм?|тг|tg|wa|whatsapp|ватсап)"
    marker = rf"\b(?:{app}\s*(?:или|и|/|,)\s*(?:в\s+)?|(?:в|через|мессенджер(?:е)?)\s+)(?:макс|max)\b"
    lines = [line for line in src.splitlines() if not re.search(r"канал|подписывай|подписаться", line, re.I)]
    # Одиноко стоящее имя после запятой неоднозначно. Список из трёх площадок — явный.
    lines = [line for line in lines if not re.search(r",\s*Макс\b", line)
             or len(re.findall(rf"\b{app}\b", line, re.I)) >= 2]
    if not any(re.search(marker, line, re.I) or line.strip() == "MAX" for line in lines):
        return note
    note = re.sub(r"\bтелеграмм?\b", "Telegram", _s(note, 400), flags=re.I)
    note = re.sub(rf"(?i)(\b(?:{app}\s*(?:или|и|/|,)\s*(?:в\s+)?|(?:в|через|мессенджер(?:е)?)\s+))"
                  r"(?:макс[уе]?|max)\b", r"\1MAX", note)
    if not re.search(r"\bMAX\b", note) and not re.search(r"\b(?:менеджер|администратор|зовут)\s+Макс\b", src, re.I):
        if not re.search(r"(?i)\bмаксу\b", src):
            note = re.sub(r"(?i)\bмаксу\b", "в MAX", note)
    if not re.search(r"\bMAX\b", note):
        note = ("Связь через MAX, " + note).rstrip(", ")
    return note


def _pay_echo(detail, pay):
    """Сравниваем целые суммы и условия внутри одной роли, не отдельные цифры."""
    def key(s):
        s = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", s.casefold())
        return re.sub(r"\s*(?:/смена|за смену|смена)$", "", s).strip()
    x, y = key(detail), key(pay)
    if x in ("чаевые", "доход за счет чаевых", "общий доход за счет чаевых"):
        return bool(re.search(r"(?:^|\+ |, )чаевые(?:$|,| \+| \d)", y))
    if re.fullmatch(r"ставка \d+ ₽", x):
        return re.match(re.escape(x[7:]) + r"(?:$| за смену| \+|,)", y) is not None
    if re.fullmatch(r"преми[ия] (?:от |до )?\d+ ₽", x):
        return x in re.split(r"\s*\+\s*|,\s*", y)
    return x == y and "₽" in x


def _role_income(pos, src):
    """Восстанавливаем явно указанный общий доход только у его владельца."""
    money = r"(\d{1,3}(?:[ .]?\d{3}))\s*(?:₽|р\.?)"
    for p in pos:
        title = _s(p.get("title"))
        pattern = (rf"^\s*{re.escape(title)}\s*[-–—]\s*ставка\s+{money}\s*\+\s*чаевые\s+"
                   rf"общий доход\s+от\s+{money}\s+(?:за смену|смена)\s*\+\s*премии от\s+{money}\s*$")
        hits = re.findall(pattern, src, re.I | re.M)
        if not title or len(hits) != 1 or sum(_s(q.get("title")) == title for q in pos) != 1:
            continue
        rate, total, bonus = [re.sub(r"[ .]", "", x) for x in hits[0]]
        raw = _s(p.get("pay"), 400)
        amounts = re.findall(r"\d+", re.sub(r"(?<=\d) (?=\d{3}\b)", "", raw))
        if (not amounts or amounts[0] != rate or set(amounts) - {rate, total, bonus}
                or re.search(r"%|после|при |если|в месяц|стажир|налог|гарант|вычет|бонус|план", raw, re.I)):
            continue
        p["pay"] = f"{rate} ₽ + чаевые, общий доход от {total} ₽ за смену, премии от {bonus} ₽"
        for q in pos:
            kept = []
            for x in _list(q.get("details"), 20, 400):
                m = re.fullmatch(r"(?i)(?:средний |общий )?доход от ([\d ]+) ₽(?: за смену| смена)?", x)
                if m:
                    value = m[1].replace(" ", "")
                    qpay = _s(q.get("pay"), 400).replace(" ", "")
                    if (value == total and (q is p or total not in qpay)
                            and re.sub(r"(?<=\d)[ .](?=\d{3}\b)", "", src).count(total) == 1
                            or re.search(r"премииот" + value + "₽", qpay, re.I)):
                        continue
                if (re.fullmatch(r"(?i)(?:помощь в обслуживании гостей|обслуживание гостей|средний доход зависит от чаевых)", x)
                        and not re.search(r"обслужив|зависит от чаевых", src, re.I)):
                    continue
                kept.append(x)
            q["details"] = kept


def _common_terms(g, pos, src):
    """Общие условия извлекаем из явного раздела, не переносим ставку между ролями."""
    parts = re.split(r"(?im)^[^\w\n]*мы предлагаем\s*:[ \t]*$", src)
    if len(parts) != 2:
        return
    lines = list(_benefit_lines(parts[1]))
    terms = []
    for line in lines:
        if re.fullmatch(r"(?i)подбер[её]м график \d/\d(?:, \d/\d)+", line):
            continue
        if re.fullmatch(r"(?i)зарплата без задержек \d раза? в месяц", line):
            terms.append((r"зарплата без задержек(?: \d раза? в месяц)?", line))
        elif re.fullmatch(r"(?i)3[хx] бесплатное питание", line):
            terms.append((r"(?:3[хx] |тр[её]хразовое )?бесплатное питание", "Бесплатное трёхразовое питание"))
        elif re.fullmatch(r"(?i)предоставляем униформу", line):
            terms.append((r"(?:предоставляем |предоставление )?униформ[аыу]", "Униформа"))
        elif re.fullmatch(r"(?i)дружный коллектив|пешая доступность от метро", line):
            terms.append((line, line))
        else:
            break
    def other(x):
        return not any(re.fullmatch(rx, x, re.I) for rx, _ in terms)
    remaining = [x for x in _list(g.get("perks"), 12, 400) if other(x)]
    if not terms or len(terms) + len(remaining) > 6:
        return
    for p in pos:
        p["details"] = [x for x in _list(p.get("details"), 20, 400) if other(x)]
    g["perks"] = [value for _, value in terms] + remaining


_CLOCK_RANGE = re.compile(r"(?<!\d)(?:с\s+)?(\d{1,2})[:.]00\s*(?:[–—-]|до)\s*(\d{1,2})[:.]00(?!\d)", re.I)


def _fix_duration(p, src):
    """Repair only a time range contradicted by an explicit length in the source."""
    schedule = _s(p.get("schedule"), 400)
    if not schedule:
        return

    def replace(match):
        a, b = map(int, match.groups())
        if not 1 <= a < b <= 24:
            return match[0]
        span = rf"(?<![\d:.])0?{a}\s*[–—-]\s*0?{b}\s*(?:час(?:а|ов)?|ч)\b"
        clock = rf"\b0?{a}(?:[:.]00)?\s*(?:до|[–—-])\s*0?{b}(?:[:.]00)?\b"
        if not re.search(span, src, re.I) or re.search(clock, re.sub(span, "", src, flags=re.I), re.I):
            return match[0]
        if re.search(rf"\bс\s+{span}", src, re.I):
            return match[0]
        return f"по {a}–{b} часов" if 5 <= b <= 20 else f"по {a}–{b} ч"

    fixed = _CLOCK_RANGE.sub(replace, schedule)
    if fixed != schedule:
        p["schedule"] = fixed
        if isinstance(p.get("details"), list):
            def repeated(line):
                m = re.fullmatch(r"(?:рабочий день|смена|продолжительность смены)?\s*[:–—-]?\s*"
                                 r"(?:по )?(\d{1,2})\s*[–—-]\s*(\d{1,2})\s*(?:часов|ч)\.?",
                                 _s(line), re.I)
                return m and f"по {m[1]}–{m[2]} ч" in fixed
            p["details"] = [s for s in p["details"] if not repeated(s)]


def _review_fields(g, src):
    pos = [p for p in g["positions"] if isinstance(p, dict)]
    g["contact_note"] = _messenger(g.get("contact_note"), src)
    _role_income(pos, src)
    # Строгое сопоставление «500 р/ч - 2500 смена»: не умножаем ставку на число сотрудников.
    for p in pos:
        pay = _s(p.get("pay"))
        if not re.fullmatch(r"\d[\d ]* ₽ (?:за смену|смена)", pay) or not (_nums(pay) - _nums(src)):
            continue
        title = _s(p.get("title"))
        matches = re.findall(rf"(?im)^[^\n]*\b{re.escape(title)}(?:а|ы)?\b[^\n]*?"
                             r"\b(\d{3,4})\s*[р₽]/ч\s*[-–—]\s*(\d{4,5})\s+смена\s*$", src)
        if len(matches) == 1 and len(title) > 2 and any(re.fullmatch(rf"(?i)ставка {matches[0][0]} ₽ в час", x)
                                     for x in _list(p.get("details"), 10, 90)):
            p["pay"] = matches[0][1] + " ₽ за смену"
    _common_terms(g, pos, src)
    for p in pos:
        title = re.sub(r"(?i)\bпосудомойка\b", "посудомойщица", _s(p.get("title"), 200))
        title = {"км": "Кальянщик", "пкм": "Помощник кальянного мастера"}.get(title.casefold(), title)
        p["title"] = _cap(re.sub(r"(?i)\bбармэн\b", "Бармен", title))
        if len(pos) == 1:
            _fix_duration(p, src)
        pay = _s(p.get("pay"), 400)
        if re.search(r"₽\s*(?:за )?\d+\s*ч\b", pay):
            pay = re.sub(r"₽\s*(?:за )?(\d+)\s*ч\b", r"₽ за \1 ч", pay)
            pay = re.sub(r"ч\s*(?:и|\+)\s*(?=\d[\d ]*₽ за \d+ ч)", "ч или ", pay)
            p["pay"] = pay
        if (re.search(r"(?i)\bпостоянная работа\b", _s(p.get("schedule"), 400))
                and any(x.casefold() == "постоянная работа" for x in _list(p.get("details"), 20, 400))):
            p["schedule"] = re.sub(r"(?i)(?<=\d) постоянная работа(?=;|,|$)", "", _s(p.get("schedule"), 400))
        if len(pos) == 1 and re.search(r"(?im)^\W*строго с документами\s*[.!]?\s*$", src):
            for field in ("details", "requirements"):
                p[field] = [x for x in _list(p.get(field), 20, 400)
                            if not re.fullmatch(r"(?i)(?:строго |смена )?с документами", x)]
            p["requirements"].insert(0, "Строго с документами")
    _review_conditions(g, pos, src)


def _review_conditions(g, pos, src):
    """Условия и ограничения не превращаем в преимущества работодателя."""
    g["_conditions"] = notes = []
    def omit(obj, field, pattern):
        if isinstance(obj.get(field), list):
            obj[field] = [x for x in obj[field] if not re.fullmatch(pattern, _s(x, 400), re.I)]

    def exclude(pattern):
        for field in ("perks", "highlight"):
            omit(g, field, pattern)
        for p in pos:
            omit(p, "details", pattern)

    single = len(pos) == 1
    header = re.search(r"(?im)^[^\w\n]*общие условия(?: и требования)?\s*:", src)
    common = src if single else src[header.end():] if header else ""
    for line in _benefit_lines(common):
        if re.fullmatch(r"такси не (?:предусмотрено|оплачивается|компенсируется)", line, re.I):
            exclude(re.escape(line))
            notes.append("🚕 " + _cap(line.lower()))
        match = re.fullmatch(r"Желательно проживание в ([\w -]{2,60}), так как "
                             r"развоз и оплата такси/проезда не предусмотрены", line, re.I)
        if match:
            exclude(r"(?:желательно )?проживание в " + re.escape(match[1]) + r"(?: приветствуется)?")
            notes.extend(["📌 Желательно проживание в " + match[1],
                          "🚕 Развоза и компенсации расходов на такси или проезд нет"])
    if (re.search(r"если опыта немного[^.\n]*научим", common, re.I)
            and not re.search(r"без опыта|опыт не обязателен", src, re.I)):
        for p in pos:
            omit(p, "requirements", r"опыт не обязателен|без опыта")
        notes.append("📚 Готовы обучать кандидатов с небольшим опытом")
    if not single:
        return
    p = pos[0]
    pay = _s(p.get("pay"), 400)
    for m in re.finditer(r"\bтакси\s+(\d+)\s*₽", pay, re.I):
        exclude(r"такси\s*" + m[1] + r"\s*(?:₽|р|руб)")
    if re.search(r"(?im)(?:^|\()\s*возможно обучение\s*(?:[),.]|$)", src):
        exclude(r"обучение(?: возможно)?|возможно[е]? обучение")
        if re.search(r"(?im)^[^\w\n]*опыт от полугода\s*$", src):
            omit(p, "requirements", r"опыт от полугода")
            omit(p, "details", r"опыт от полугода")
            notes.append("👤 Опыт от полугода. Возможно обучение")
        else:
            notes.append("📚 Возможно обучение")
    if re.search(r"(?im)^\s*\(без уч[её]та чаевых\)\s*$", src) and "=" in pay and "чаев" not in pay.lower():
        p["pay"] = pay.replace(" = ", ", общий доход ") + " без учёта чаевых"
    if re.search(r"возможна оплата посменно,\s*по договор[её]нности", src, re.I):
        if re.fullmatch(r"по договор[её]нности", _s(p.get("schedule")), re.I) and not re.search(r"график", src, re.I):
            p["schedule"] = ""
        exclude(r"возможна оплата посменно, по договор[её]нности")
        notes.append("💳 Посменная оплата возможна по договорённости")


def vacancy_footer():
    bot = html.escape(B.BOT_USERNAME.lstrip("@"), quote=True)
    return (f'📝 <a href="https://t.me/{bot}?start=anketa">Оставить анкету</a>\n'
            '💼 <a href="https://t.me/delaidelojob?direct">Разместить вакансию</a>')


def assemble(d, g):
    """Сырой ответ нейросети (или None) + исходник → пост в d["text"]. Без сети и базы: так же пересобираются
    образцы (/obrazcy) при проверке правок."""
    skip = [d.get("src_user"), B.channel_username() or ""]
    base = clean(d["src"], skip)
    full_skip = skip + [B.BOT_USERNAME, "delaijobchat"]
    d["contacts"] = contacts(clean(d["src"], full_skip), full_skip)   # «🔁 Переписать ещё» — тоже заново
    if g:
        for key in ("_places","_place_choice","_usual","_minimum"):
            g.pop(key, None)
        g = lift_fields(g)
        vacancy_guard.prepare(g, d["src"])
        g["_src"] = base
        g = keep_nocall(keep_date(fix_highlight(ensure_noexp(g, base), base), d["src"]), base)   # дата — по исходнику с хэштегами (#подработка)
        d["gender_cut"] = drop_gender(g)
        d["citizen_cut"] = list(dict.fromkeys(drop_citizen(g) or []))
        if (len(g["positions"]) == 1 and isinstance(g["positions"][0], dict)
                and re.search(r"(?im)^\s*#бармен_официант\s*$", d["src"])
                and re.fullmatch(r"бармен|официант", _s(g["positions"][0].get("title")), re.I)
                and not re.search(r"\b(?:бармен|официант)\w*\b", base, re.I)):
            g["positions"][0]["title"] = "Бармен-официант"
        _review_fields(g, base)
        import vacancy_terms
        import vacancy_review
        lines = list(_benefit_lines(base))
        vacancy_terms.apply(g, lines)
        vacancy_review.recover(g, lines)
        vacancy_review.restore_places(g, base)
        vacancy_guard.refine(g, base, lines)
        g = add_metro(g, base)
        d["no_place"] = not _clean_place(_s(g.get("place")))
    d.pop("local_summary", None)
    d.pop("shared_pay_check", None)
    d["by"] = "gpt" if g else "raw"
    if g:   # с запасом под обложку (1024): лишние подробности срезаются с конца
        titles = "\n".join(_s(p.get("title")) for p in g.get("positions", []) if isinstance(p, dict))
        # хэштеги — по названиям должностей (в тексте уборщицы есть «чистка кальянов» — это не #км);
        # #пкм/#универсал из исходника добавляем, только если такая должность есть
        own = title_tags(titles)
        d["tags"] = own or d["tags"]
        pay_details = {}
        for role in g["positions"]:
            if not isinstance(role, dict):
                continue
            for x in _list(role.get("details"), 10, 90):
                if (re.search(r"₽|%|\bставк", x, re.I)
                        and not re.search(r"такси|проезд|питани|скидк|компенсаци", x, re.I)):
                    pay_details.setdefault(x.casefold(), set()).add(_s(role.get("pay")))
        ambiguous = [x for x, values in pay_details.items() if len(values) > 1]
        if ambiguous:
            d["shared_pay_check"] = ambiguous
            g["_ambiguous"] = ambiguous
        d["text"] = render_fit(g, d["tags"], d["contacts"], CAPTION_MAX - 24)
        d["text"] = _restore_routes(d["text"], g, lines, CAPTION_MAX - 24)
        d["text"] = _offer_context(d["text"], g, lines, CAPTION_MAX - 24)
    else:   # без нейросети — очищенный исходник без контактов (они уйдут строкой «Отклик»)
        short = _local_summary(base, d["tags"], d["contacts"]) if d.get("rewrite_error") else None
        if short:
            d["local_summary"] = True
        d["text"] = short or build(tidy(PB.CONTACT_RE.sub("", base)), d["tags"], d["contacts"])
    d["text"] = _linked_footer(d["text"])
    return d


def _rewrite(con, uid, d):
    skip = [d.get("src_user"), B.channel_username() or ""]
    tags0 = list(d.get("tags0") or d.get("tags") or [])
    d["tags0"] = tags0
    d.pop("rewrite_error", None)
    try:
        g = gpt_rewrite(clean(d["src"], skip))
    except RewriteError as exc:
        log.warning("YandexGPT (пост) %s", exc)
        d["rewrite_error"] = str(exc)
        g = None
    raw = json.loads(json.dumps(g, ensure_ascii=False)) if g else None   # копия до правок кода
    d["tags"] = list(tags0)
    assemble(d, g)
    d["sample_id"] = sample_save(con, uid, d, raw)
    d.pop("wait", None)
    _set(con, uid, d)


# ---------- образцы: исходник + ответ нейросети + что собрал бот + что вышло в канал ----------
# Образцы создаёт только _rewrite. У постов из «Добавить кнопку» нет sample_id.
SAMPLES_KEEP = 1500


def _samples_table(con):
    con.execute("CREATE TABLE IF NOT EXISTS post_samples(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, uid INTEGER, "
                "src TEXT, src_user TEXT, tags0 TEXT, gpt TEXT, bot TEXT, final TEXT, status TEXT, msg_id INTEGER)")


def sample_save(con, uid, d, raw):
    try:
        _samples_table(con)
        cur = con.execute("INSERT INTO post_samples(ts, uid, src, src_user, tags0, gpt, bot, status) "
                          "VALUES(?,?,?,?,?,?,?,'draft')",
                          (int(time.time()), uid, d.get("src", ""), d.get("src_user") or "",
                           json.dumps(d.get("tags0") or [], ensure_ascii=False),
                           json.dumps(raw, ensure_ascii=False) if raw else None, d.get("text", "")))
        con.execute("DELETE FROM post_samples WHERE id <= ?", (cur.lastrowid - SAMPLES_KEEP,))
        con.commit()
        return cur.lastrowid
    except Exception:
        log.exception("posting: sample_save")
        return None


def sample_final(con, sid, text, status, msg_id=None):
    if not sid:
        return
    try:
        _samples_table(con)
        con.execute("UPDATE post_samples SET final=?, status=?, msg_id=COALESCE(?, msg_id) WHERE id=?",
                    (text, status, msg_id, sid))
        con.commit()
    except Exception:
        log.exception("posting: sample_final")


def _send_doc(chat, name, data, caption=""):
    import uuid
    bd = "----ddsmp" + uuid.uuid4().hex
    body = b"".join(f"--{bd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                    for k, v in {"chat_id": str(chat), "caption": caption}.items())
    body += (f"--{bd}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{name}\"\r\n"
             f"Content-Type: application/json\r\n\r\n").encode() + data + f"\r\n--{bd}--\r\n".encode()
    c = B.FastHTTPS("api.telegram.org", timeout=120)
    try:
        c.request("POST", f"/bot{B.TOKEN}/sendDocument", body=body,
                  headers={"Content-Type": f"multipart/form-data; boundary={bd}"})
        res = json.loads(c.getresponse().read().decode())
    finally:
        c.close()
    if not res.get("ok"):
        raise B.TgError(f"sendDocument: {res.get('description')}")


def samples_export(con, chat, arg=""):
    """/obrazcy [дни] — файл с образцами (по умолчанию все). Только админам."""
    _samples_table(con)
    days = int(arg) if arg.isdigit() else 0
    since = int(time.time()) - days * 86400 if days else 0
    rows = con.execute("SELECT * FROM post_samples WHERE ts>=? ORDER BY id", (since,)).fetchall()
    if not rows:
        B.send(chat, "Образцов пока нет. Они сохраняются при выборе «Переписать вакансию».")
        return
    lines = []
    for r in rows:
        x = dict(r)
        for k in ("gpt", "tags0"):
            x[k] = json.loads(x[k]) if x[k] else None
        lines.append(json.dumps(x, ensure_ascii=False))
    pub = sum(1 for r in rows if r["status"] == "pub")
    edited = sum(1 for r in rows if r["status"] == "pub" and r["final"] and r["final"] != r["bot"])
    name = time.strftime("obrazcy_%Y%m%d.jsonl", B.msk_now())
    try:
        _send_doc(chat, name, ("\n".join(lines) + "\n").encode(),
                  f"Образцов: {len(rows)} · вышло в канал: {pub} · из них правили руками: {edited}. "
                  "Перешли файл Claude.")
    except Exception as e:
        B.send(chat, f"❌ Не отправил файл: {html.escape(str(e))}")


PATCH_RE = re.compile(r"^\s*(?P<k>фишк\w*|⭐|адрес|место|📍|метро|м\.|ставка|оплата|зп|💰|график|🗓|⏰|отклик|контакт\w*|📩)\s*[:—-]?\s*",
                      re.I)


def apply_patch(h, msg_text):
    """Короткая правка одной строкой: «адрес …», «ставка …», «график …», «отклик …».
    Возвращает (новый HTML, что поменяли) или (None, причина)."""
    t = (msg_text or "").strip()
    tg = re.fullmatch(r"(?:(?:теги|тег|хэштеги?|хештеги?)\s*[:—-]?\s*)?((?:#[\w]+[\s,]*)+)", t, re.I)
    if tg and "\n" not in t:   # «#пкм» или «теги #пкм #универсал» — меняем первую строку
        tags = " ".join(re.findall(r"#\w+", tg.group(1))).lower()
        lines = h.split("\n")
        if lines and lines[0].startswith("#"):
            lines[0] = tags
        else:
            lines[0:0] = [tags, ""]
        return "\n".join(lines), "хэштеги"
    if re.fullmatch(r"(?:подробност\w*|спойлер\w*|блок)\s*[:—-]?\s*(?:-|—|убрать|нет)", t, re.I):
        if not BLOCK_RE.search(h):
            return None, "блока подробностей и так нет"
        return re.sub(r"\n{3,}", "\n\n", BLOCK_RE.sub("", h)).strip(), "подробности (убрал)"
    m = PATCH_RE.match(t)
    if not m or "\n" in t or len(t) > 250:
        return None, None
    key, val = m.group("k").lower(), t[m.end():].strip()
    if (key.startswith("фишк") or key == "⭐") and re.fullmatch(r"\s*[-—]?\s*", t[m.end("k"):]):
        val = "-"                                # «фишка -» — разделитель съел минус
    if key in ("м.", "метро"):
        val = t                                  # «м. Арбатская …» — целиком
    if not val:
        return None, "пустое значение"
    e = html.escape(val)
    lines = h.split("\n")
    heads = [i for i, l in enumerate(lines) if l.startswith("<b>") and not l.startswith("<b>Отклик")
             and " — " in l and "<blockquote" not in l]
    if key.startswith("фишк") or key == "⭐":
        i = next((i for i, l in enumerate(lines) if l.startswith("⭐ ")), None)
        if val in ("-", "—", "убрать", "нет"):
            if i is None:
                return None, "фишки и так нет"
            del lines[i]
            return "\n".join(lines), "фишку (убрал)"
        new = f"⭐ {_cap(e)}"
        if i is not None:
            lines[i] = new
        else:
            j = next((i for i, l in enumerate(lines) if l.startswith("📍 ")), heads[-1] if heads else None)
            if j is None:
                return None, "не нашёл, куда вставить фишку — пришли пост целиком"
            lines.insert(j + 1, new)
        return "\n".join(lines), "фишку"
    if key in ("адрес", "место", "📍", "метро", "м."):
        i = next((i for i, l in enumerate(lines) if l.startswith("📍 ")), None)
        if i is not None:
            venue = re.match(r"📍 («[^»]*»)", lines[i])
            lines[i] = f"📍 {venue.group(1) + ' · ' if venue else ''}{e}"
        elif heads:
            lines.insert(heads[-1] + 1, f"📍 {e}")
        else:
            return None, "не нашёл, куда вставить адрес"
        return "\n".join(lines), "адрес"
    if key in ("ставка", "оплата", "зп", "💰"):
        if len(heads) != 1:
            return None, "в посте несколько должностей — пришли пост целиком"
        i = heads[0]
        lines[i] = re.sub(r" — .*</b>$", f" — {e}</b>", lines[i])
        return "\n".join(lines), "ставку"
    if key in ("график", "🗓", "⏰"):
        for i, l in enumerate(lines):
            j = max(l.find("🗓 "), l.find(SCH + " "))
            if j >= 0:
                lines[i] = l[:j] + f"{SCH} {_cap(e)}"
                return "\n".join(lines), "график"
        i = next((i for i, l in enumerate(lines) if l.startswith("<blockquote expandable>")), None)
        if i is not None:
            lines[i] = lines[i].replace("<blockquote expandable>", f"<blockquote expandable>{SCH} {_cap(e)}\n", 1)
            return "\n".join(lines), "график"
        # блока подробностей нет — создаём после адреса или заголовка
        j = next((i for i, l in enumerate(lines) if l.startswith("📍 ")), heads[-1] if heads else None)
        if j is None:
            return None, "не нашёл, куда вставить график — пришли пост целиком"
        lines[j + 1:j + 1] = ["", f"<blockquote expandable>{SCH} {_cap(e)}</blockquote>"]
        return "\n".join(lines), "график"
    # отклик
    i = next((i for i, l in enumerate(lines) if l.startswith("📩 ")), None)
    new = f"📩 <b>Отклик:</b> {e}"
    if i is not None:
        lines[i] = new
    else:
        j = next((i for i, l in enumerate(lines) if l.startswith("📝 ")), len(lines))
        lines[j:j] = [new, ""]
    return "\n".join(lines), "отклик"


PATCH_HELP = ("Не понял правку. Можно одной строкой: <code>фишка такси после закрытия</code> "
              "(<code>фишка -</code> — убрать), <code>адрес м. Арбатская, ул. Новый Арбат 21</code>, "
              "<code>ставка 4 000 ₽ за смену + %</code>, <code>график 2/2 с 12:00</code>, "
              "<code>отклик @username</code>, <code>#пкм</code> — хэштеги, <code>подробности -</code> — убрать свёрнутый блок — или пришли пост целиком.")


# не форматирование поста: ссылки/ники и моноширинный шрифт (текст скопировали из блока кода) — снимаем
PLAIN_ENTS = ("url", "mention", "hashtag", "cashtag", "bot_command", "phone_number", "email", "pre", "code")
BLOCK_RE = re.compile(r"<blockquote[^>]*>.*?</blockquote>", re.S)


DETAIL_RE = re.compile(r"<blockquote\s+expandable\s*>(.*?)</blockquote>", re.S)


def _edit_prompt(con, uid, chat, d):
    _qedit_set(con, uid, None)
    d["wait"] = "edit"
    d.pop("detail_edit", None)
    blocks = list(DETAIL_RE.finditer(d["text"]))
    prompt = ("Пришли исправленный пост целиком (зажми превью → «Копировать», поправь, отправь) "
              "или одну строку с правкой — <code>фишка …</code>, <code>адрес …</code>, "
              "<code>ставка …</code>, <code>график …</code>, <code>отклик …</code>.")
    rows = []
    if blocks:
        token = secrets.token_hex(6)
        d["detail_edit"] = {"token": token, "key": _crit_key(d)}
        prompt += ("\n\nЧтобы изменить только свёрнутый блок, нажми кнопку ниже. "
                   "Бот пришлёт подробности отдельным сообщением. Скопируй их, поправь "
                   "и отправь весь блок одним сообщением без оформления цитаты.")
        for i in range(len(blocks)):
            label = "✏️ Изменить подробности" + (f" · {i+1}" if len(blocks) > 1 else "")
            rows.append([(label, f"po:details:{token}:{i}")])
        rows.append([("↩️ К превью", f"po:details:{token}:back")])
    _set(con, uid, d)
    B.send(chat, prompt, B.kb(rows) if rows else None)


def _details_action(con, uid, chat, mid, parts, d):
    ctx = d.get("detail_edit") or {}
    if (len(parts) != 4 or parts[2] != ctx.get("token") or not d.get("text")
            or ctx.get("key") != _crit_key(d) or d.get("wait") not in ("edit", "details")):
        B.send(chat, "Эта кнопка устарела. Нажми «Исправить» под последним превью.")
        return
    if parts[3] == "back":
        d.pop("wait", None)
        _set(con, uid, d)
        _markup(chat, mid, None)
        preview(con, uid, chat)
        return
    blocks = list(DETAIL_RE.finditer(d["text"]))
    if d["wait"] != "edit" or parts[3] not in {str(i) for i in range(len(blocks))}:
        return
    idx = int(parts[3])
    # Keep the message itself free of instructions, quotes and other post fields.
    markup = B.kb([[("↩️ Отменить правку", f"po:details:{ctx['token']}:back")]])
    body = blocks[idx][1].strip()
    sent = B.send(chat, body or "Пришли текст подробностей.", markup)
    ctx.update(index=idx, mid=sent.get("message_id") if isinstance(sent, dict) else None)
    d["wait"] = "details"
    _set(con, uid, d)
    _markup(chat, mid, None)
    if d.get("preview_mid"):
        _markup(chat, d["preview_mid"], None)


def _save_details(con, msg, d):
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    ctx = d.get("detail_edit") or {}
    blocks = list(DETAIL_RE.finditer(d.get("text", "")))
    idx = ctx.get("index", -1)
    if not 0 <= idx < len(blocks) or ctx.get("key") != _crit_key(d):
        d.pop("wait", None)
        _set(con, uid, d)
        B.send(chat, "Черновик изменился. Подробности не сохранены. Нажми «Исправить» заново.")
        return
    reply = msg.get("reply_to_message") or {}
    if reply and ctx.get("mid") and reply.get("message_id") != ctx["mid"]:
        B.send(chat, "Ответь на сообщение с подробностями или отправь блок отдельным сообщением.")
        return
    raw = msg.get("text") or ""
    if not raw.strip() or any(k.startswith("forward_") for k in msg):
        B.send(chat, "Пришли только текст подробностей одним сообщением, без пересылки.")
        return
    if re.search(r"(?m)^\s*📩\s*Отклик|^\s*📝\s*Оставить анкету", raw):
        B.send(chat, "Похоже, ты прислал весь пост. Нужен только блок подробностей, без строки отклика.")
        return
    # Telegram quotes cannot be nested. Keep inline styling, never interpret pasted HTML.
    ents = [e for e in msg.get("entities", ()) if e.get("type") not in
            (*PLAIN_ENTS, "blockquote", "expandable_blockquote")]
    body = entities_html(raw, ents).strip()
    block = blocks[idx]
    new = d["text"][:block.start(1)] + body + d["text"][block.end(1):]
    limit = _limit(con, d)
    if plain_len(new) > limit:
        B.send(chat, f"С подробностями получается {plain_len(new)} знаков при лимите {limit}. "
                     "Сократи блок и пришли его ещё раз. Черновик не изменён.")
        return
    updated = dict(d, text=new)
    updated.pop("wait", None)
    updated.pop("crit_ok", None)
    _set(con, uid, updated)
    try:
        preview(con, uid, chat)
    except B.TgError:
        _set(con, uid, d)
        B.send(chat, "Не удалось показать новое превью. Вернул прежний блок. Пришли правку ещё раз.")
        return
    if ctx.get("mid"):
        _markup(chat, ctx["mid"], None)


def keep_details(old, new):
    """iPhone копирует пост без свёрнутого блока подробностей — возвращаем его из прежней версии.
    → (html, вернули ли блок). Пустые блоки и лишние пустые строки убираем."""
    new = re.sub(r"<blockquote[^>]*>\s*</blockquote>", "", new or "")
    new = re.sub(r"\n{3,}", "\n\n", "\n".join(l.rstrip() for l in new.split("\n"))).strip()
    # A plain-text copy may lose Telegram text_link entities in both editors.
    footer = vacancy_footer()
    if (old or "").endswith((footer, footer.replace("\n", " · "))):
        for labels in (VACANCY_LABELS, VACANCY_LABELS.replace("\n", " · ")):
            if new.endswith(labels):
                new = new[:-len(labels)] + footer
                break
    old_b = BLOCK_RE.search(old or "")
    if not old_b or BLOCK_RE.search(new):
        return new, False
    lines = new.split("\n")
    j = next((i for i, l in enumerate(lines) if re.match(r"(?:<b>)?📩|📝", l)), len(lines))
    while j and not lines[j - 1].strip():
        j -= 1
    lines[j:j] = ["", old_b.group(0), ""] if j < len(lines) else ["", old_b.group(0)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip(), True


def auto_format(plain):
    """Правка пришла без форматирования (Android копирует голый текст) — восстанавливаем наш формат:
    жирные «эмодзи Должность — ставка», подробности (⏰ … ✅) в свёрнутом блоке, жирное «Отклик:»."""
    e = html.escape
    lines = plain.strip("\n").splitlines()
    heads = tuple(PROF_EMOJI.values()) + ("💼",)
    q_start = next((i for i, l in enumerate(lines) if l.startswith(("🗓", SCH, "• ", "👤"))
                    and not (l.startswith(("🗓", SCH)) and i and lines[i - 1].strip())), None)   # 🗓 сразу под адресом — не спойлер
    q_end = next((i for i, l in enumerate(lines) if l.startswith(("📩", "📝"))), len(lines))
    out = []
    for i, l in enumerate(lines):
        x = e(l)
        if l.startswith(heads) and " — " in l and (q_start is None or i < q_start):
            x = f"<b>{x}</b>"
        elif l.startswith("📩 Отклик:"):
            x = "📩 <b>Отклик:</b>" + e(l[len("📩 Отклик:"):])
        out.append(x)
    if q_start is not None and q_start < q_end:
        body = out[q_start:q_end]
        while body and not body[-1].strip():   # пустые строки перед «Отклик» — за блоком
            body.pop()
        n = q_start + len(body)
        out = out[:q_start] + [f"<blockquote expandable>{chr(10).join(body)}</blockquote>"] + out[n:]
    return "\n".join(out)


def on_edit_text(con, msg):
    """Прислали исправленный текст поста целиком."""
    uid = msg["from"]["id"]
    d = _get(con, uid)
    new, what = apply_patch(d.get("text", ""), msg.get("text"))
    if new or what:
        d.pop("wait", None)
        if new:
            d["text"] = new
            d["src"] = d.get("src", "") + "\n" + msg["text"]   # свои цифры — не «выдуманные»
            if what == "адрес":
                d["no_place"] = False
            _set(con, uid, d)
            B.send(msg["chat"]["id"], f"✏️ Поменял {what}.")
            refresh_cover(con, uid, msg["chat"]["id"])
        else:
            _set(con, uid, d)
            B.send(msg["chat"]["id"], f"⚠️ Не поменял: {what}.")
        preview(con, uid, msg["chat"]["id"])
        return
    if len((msg.get("text") or "").strip()) < MIN_LEN:
        B.send(msg["chat"]["id"], PATCH_HELP)
        return
    ents = [x for x in (msg.get("entities") or []) if x.get("type") not in PLAIN_ENTS]
    # с форматированием — сохраняем как есть; без (Android копирует голый текст, моноширинный текст
    # из заметок/чатов) — восстанавливаем наш формат
    new = (entities_html(msg["text"], ents) if ents else auto_format(msg.get("text") or "")).strip()
    d["text"], kept = keep_details(d.get("text", ""), new)
    if kept:
        B.send(msg["chat"]["id"], "ℹ️ Свёрнутый блок подробностей не скопировался — вернул его из прошлой версии.")
    d["by"] = "manual"
    d.pop("wait", None)
    _set(con, uid, d)
    refresh_cover(con, uid, msg["chat"]["id"])
    preview(con, uid, msg["chat"]["id"])


def _markup(chat, mid, markup):
    try:
        B.tg("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup=markup)
    except B.TgError as e:
        if "not modified" not in str(e):
            log.warning("posting markup: %s", e)


# Ready-made artwork bypasses cover_gen. A new action cancels the photo prompt.
_cover_uploads = {}


def _request_cover(con, uid, chat, mid, qid):
    if qid:
        row = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
        if not row or _queued_draft(row).get("kind") == "button":
            B.send(chat, "Открой актуальную карточку в очереди.")
            return
        target = (row["text"], row["file_id"], row["at"])
        back = f"po:qone:{qid}"
    else:
        d = _get(con, uid)
        if not d.get("text") or d.get("kind") == "button" or d.get("preview_mid") != mid or d.get("wait"):
            B.send(chat, "Открой последнее превью вакансии.")
            return
        target = (d["text"], _cover_file(con, d), mid)
        back = "po:back"
    if plain_len(target[0]) > CAPTION_MAX:
        B.send(chat, f"Сначала сократи текст до {CAPTION_MAX} знаков.")
        return
    _button_edits.pop(uid, None)
    _qedit_set(con, uid, None)
    _cover_uploads[uid] = (chat, mid, qid, target, time.monotonic() + 900)
    _markup(chat, mid, B.kb([[("↩️ Назад", back)]]))
    B.send(chat, "Пришли одну готовую обложку как фото без подписи. Поставлю её без изменений. "
                 "На загрузку есть 15 минут.")


def _receive_cover(con, msg):
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    origin, mid, qid, target, until = _cover_uploads[uid]
    if origin != chat:
        return
    if time.monotonic() > until:
        _cover_uploads.pop(uid, None)
        B.send(chat, "Время загрузки истекло. Выбери обложку заново.")
        return
    if not msg.get("photo") or msg.get("caption") or msg.get("media_group_id"):
        B.send(chat, "Нужно одно фото без подписи. Для отмены нажми «Назад».")
        return
    _cover_uploads.pop(uid, None)
    fid = msg["photo"][-1]["file_id"]
    if qid:
        cur = con.execute("UPDATE post_queue SET file_id=? WHERE id=? AND status='wait' "
                          "AND text=? AND file_id IS ? AND at=?", (fid, qid, *target))
        con.commit()
        if not cur.rowcount:
            B.send(chat, "Пост изменился или уже вышел. Обложку не заменил.")
            return
        _markup(chat, mid, None)
        queue_one(con, chat, qid)
    else:
        d = _get(con, uid)
        if d.get("wait") or d.get("kind") == "button" or (d.get("text"), _cover_file(con, d), d.get("preview_mid")) != target:
            B.send(chat, "Черновик изменился. Открой последнее превью.")
            return
        d.update(cover="manual", manual_fid=fid)
        _set(con, uid, d)
        _markup(chat, mid, None)
        preview(con, uid, chat)


def callback(con, uid, chat, mid, data):
    if not allowed(uid):
        return
    parts = data.split(":")
    act = parts[1] if len(parts) > 1 else ""
    if act == "details":
        if uid == chat:
            _details_action(con, uid, chat, mid, parts, _get(con, uid))
        return
    pending = _get(con, uid) if uid == chat else {}
    if pending.get("wait") == "details" and act != "edit":
        token = pending["detail_edit"]["token"]
        B.send(chat, "Сначала пришли исправленные подробности или отмени правку.",
               B.kb([[("↩️ Отменить правку", f"po:details:{token}:back")]]))
        return
    _cover_uploads.pop(uid, None)
    if act == "upload":
        if len(parts) == 2:
            _request_cover(con, uid, chat, mid, 0)
        elif len(parts) == 3 and parts[2].isdecimal():
            _request_cover(con, uid, chat, mid, int(parts[2]))
        return
    if act == "sound":
        if len(parts) != 4 or not parts[2].isdecimal() or parts[3] not in ("0", "1"):
            return
        qid, silent = int(parts[2]), parts[3] == "1"
        if qid:
            row = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
            d = _queued_draft(row) if row else {}
            if d:
                d["text"] = row["text"]
            if not d or _fixed_sound(d):
                B.send(chat, "Пост недоступен. Проверь /ochered.")
                return
            d["silent"] = silent
            changed = con.execute("UPDATE post_queue SET draft=? WHERE id=? AND status='wait' AND draft=?",
                                  (json.dumps(d, ensure_ascii=False), qid, row["draft"]))
            con.commit()
            if not changed.rowcount:
                B.send(chat, "Пост изменился. Проверь /ochered.")
                return
            _markup(chat, mid, _queue_kb(d, qid))
        else:
            d = _get(con, uid)
            if d.get("preview_mid") != mid or d.get("wait") or _fixed_sound(d):
                return
            d["silent"] = silent
            _set(con, uid, d)
            _markup(chat, mid, _kb(con, d))
        return
    if act == "be":
        _edit_button_action(con, uid, chat, mid, parts)
        return
    if act == "preview_button":
        return
    _button_edits.pop(uid, None)
    if act in ("mode_button", "mode_rewrite", "mode_cancel", "button_pick"):
        d = _get(con, uid)
        source_id = str(d.get("source_id"))
        ref_kind = parts[3] if act == "button_pick" and len(parts) == 4 else None
        expected = [source_id, ref_kind] if act == "button_pick" else [source_id]
        if (d.get("wait") not in ("mode", "button") or parts[2:] != expected
                or (act == "button_pick" and ref_kind not in BUTTON_CHOICES)):
            B.send(chat, "Этот выбор устарел. Используй кнопки под последним сообщением бота.")
            return
        if act == "mode_button":
            d["wait"] = "mode"
            _set(con, uid, d)
            rows = [[(label, f"po:button_pick:{source_id}:{kind}")]
                    for kind, label in BUTTON_CHOICES.items()]
            B.edit(chat, mid, "Выбери одну кнопку или пару для поста.",
                   B.kb(rows + [[("❌ Отмена", f"po:mode_cancel:{source_id}")]]))
        elif act == "button_pick":
            if ref_kind == "custom":
                d["wait"] = "button"
                _set(con, uid, d)
                B.edit(chat, mid, "Пришли название кнопки и ссылку https:// на двух отдельных строках.",
                       B.kb([[("↩️ Назад", f"po:mode_button:{source_id}")]]))
                return
            _preview_original(con, uid, chat, d["source_msg"], _button_choice(ref_kind))
        elif act == "mode_rewrite":
            _markup(chat, mid, None)
            _start_rewrite(con, uid, chat, d["source_msg"])
        else:
            _set(con, uid, {})
            _markup(chat, mid, None)
            B.send(chat, "❌ Черновик удалён.")
        return
    if act == "qlist":
        _markup(chat, mid, None)
        queue_list(con, chat)
        return
    if act in ("qone", "qtime", "qnow", "qdel", "qedit", "qcov", "qcset", "qredo"):
        qid = int(parts[2])
        if act == "qredo":   # из очереди — обратно в черновик и переписать; время предложим вернуть кнопкой
            _queue_cols(con)
            r = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
            _markup(chat, mid, None)
            if not r:
                B.send(chat, "Этот пост уже вышел или удалён.")
            elif not r["draft"]:
                B.send(chat, "Этот пост поставлен в очередь до обновления — исходника у бота нет. "
                             "Перешли исходник заново, а этот убери из очереди.")
            else:
                d = json.loads(r["draft"])
                if d.get("kind") == "button":
                    return
                d["requeue_at"] = r["at"]
                con.execute("UPDATE post_queue SET status='deleted' WHERE id=?", (qid,))
                _set(con, uid, d)
                B.send(chat, f"✍️ Переписываю ещё раз… Пост был на <b>{fmt_at(r['at'])}</b> — "
                             "после проверки вернёшь его кнопкой «🕒 Вернуть на …».")
                _rewrite(con, uid, d)
                refresh_cover(con, uid, chat)
                preview(con, uid, chat)
            return
        if act == "qone":
            queue_one(con, chat, qid)
        elif act == "qedit":
            row = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
            if row and _queued_draft(row).get("kind") == "button":
                queue_one(con, chat, qid)
                return
            _qedit_set(con, uid, qid)
            B.send(chat, "Пришли исправленный пост целиком (зажми карточку → «Копировать», поправь, отправь; "
                         "строку с временем можно не убирать) или одну строку: <code>фишка …</code>, <code>адрес …</code>, "
                         "<code>ставка …</code>, <code>график …</code>, <code>отклик …</code>.")
        elif act == "qcov":
            _markup(chat, mid, queue_cover_kb(con, qid))
        elif act == "qcset":
            _markup(chat, mid, None)
            queue_set_cover(con, chat, qid, parts[3])
        elif act == "qtime":
            ask_time(con, uid, chat, mid, f"q{qid}")
        elif act == "qdel":
            cur = con.execute("UPDATE post_queue SET status='deleted' WHERE id=? AND status='wait'", (qid,))
            con.commit()
            _markup(chat, mid, None)
            B.send(chat, "🗑 Убрал из очереди." if cur.rowcount else "Этот пост уже вышел или удалён.")
        elif act == "qnow":
            r = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
            _markup(chat, mid, None)
            if not r:
                B.send(chat, "Этот пост уже вышел или удалён.")
            else:
                _publish_q(con, r)
        return
    d = _get(con, uid)
    if act in ("day", "at") and parts[2] == "d":
        if d.get("wait") in ("mode", "button") or (d.get("kind") == "button" and
                (d.get("preview_mid") != mid or d.get("wait") != "time")):
            return
    if act == "day":
        _markup(chat, mid, time_kb(con, parts[2], int(parts[3])))
        return
    if act == "at":
        _markup(chat, mid, None)
        set_time(con, uid, chat, parts[2], int(parts[3]))
        return
    if not d.get("text") and d.get("wait") not in ("mode", "button"):
        B.send(chat, "Черновик не найден — перешли пост ещё раз.")
        return
    if d.get("wait") in ("mode", "button"):
        return
    if d.get("kind") == "button" and (d.get("preview_mid") != mid or
                                     act not in ("pub", "sched", "cancel", "back", "original_cover")):
        return
    if d.get("wait") == "original_cover" and act != "back":
        return
    if act in ("pubok", "schedok"):   # подтвердили предупреждение — помним для этого текста
        crit = critical(d, con)
        d["crit_ok"] = _crit_key(d)
        _set(con, uid, d)
        _markup(chat, mid, None)
        if crit and uid not in B.ADMIN_IDS:
            for aid in B.ADMIN_IDS:
                try:
                    B.send(aid, "ℹ️ Помощник подтвердил пост с предупреждением:\n• " + "\n• ".join(crit))
                except B.TgError:
                    pass
        act = act[:-2]
        if act == "pub":
            publish(con, uid, chat, mid, d)
            return
    if act == "sched":
        if _check_len(con, chat, d) and guard(con, uid, chat, d, "sched"):
            ask_time(con, uid, chat, mid, "d")
        return
    if act == "requeue":   # вернуть переписанный пост на прежнее время
        _markup(chat, mid, None)
        if d.get("requeue_at") and _check_len(con, chat, d):
            set_time(con, uid, chat, "d", d["requeue_at"])
        return
    if act == "cancel":
        _set(con, uid, {})
        _markup(chat, mid, None)
        B.send(chat, "❌ Черновик удалён.")
    elif act == "redo":
        _markup(chat, mid, None)
        if d.get("kind") == "index":
            zp_post(con, uid, chat)
            return
        B.send(chat, "✍️ Переписываю ещё раз…")
        _rewrite(con, uid, d)
        refresh_cover(con, uid, chat)
        preview(con, uid, chat)
    elif act == "gen":
        _markup(chat, mid, None)
        if d.get("photo") and d.get("cover") != "gen":   # в исходнике было фото — сразу из него
            if make_cover(con, uid, chat, d["photo"]):
                B.send(chat, "🎨 Обложка из фото исходника. Нужна другая — «🖼 Обложка» → «🎨 Сгенерировать» и пришли фото.")
            preview(con, uid, chat)
        else:
            d["wait"] = "gen"
            _set(con, uid, d)
            B.send(chat, "🎨 Пришли фото заведения — соберу обложку в нашем оформлении. "
                         "Надписи берутся из поста (должность, ставка, адрес, фишка).")
    elif act == "edit":
        _edit_prompt(con, uid, chat, d)
    elif act == "cover":
        _markup(chat, mid, cover_kb(con, d))
    elif act == "original_cover" and d.get("kind") == "button":
        if plain_len(d["text"]) > CAPTION_MAX:
            B.send(chat, f"Для поста с фото текст должен быть до {CAPTION_MAX} знаков. "
                         "Пришли более короткий текст, чтобы добавить обложку.")
            return
        d["wait"] = "original_cover"
        _set(con, uid, d)
        _markup(chat, mid, B.kb([[("↩️ Назад", "po:back")]]))
        B.send(chat, "Пришли одну картинку как фото. Можно выбрать её из галереи или переслать из другого чата.")
    elif act == "back":
        if d.get("wait") in ("time", "original_cover"):
            d.pop("wait")
            _set(con, uid, d)
        _markup(chat, mid, _kb(con, d))
    elif act == "cset":
        v = parts[2] if len(parts) > 2 else "none"
        d["cover"] = None if v == "none" or not v.isdigit() else int(v)
        _set(con, uid, d)
        _markup(chat, mid, None)
        preview(con, uid, chat)
    elif act == "pub":
        publish(con, uid, chat, mid, d)


def _to_channel(con, text, fid, *, disable_notification=False):
    if fid:
        return send_photo(con, B.CHANNEL, fid, text, disable_notification=disable_notification)
    return B.tg("sendMessage", chat_id=B.CHANNEL, text=text, parse_mode="HTML",
                disable_web_page_preview=True, disable_notification=disable_notification)


def _after(con, uid, m, note):
    """Опубликовали: сохраняем, разбираем, рассылаем подписчикам, сообщаем обоим."""
    n = m["message_id"]
    B.event(con, uid, "post_pub", str(n))
    # свои посты бот апдейтом обычно не получает — сохраняем, разбираем и рассылаем сами
    m.setdefault("chat", {"username": B.channel_username()})
    if m.get("_editorial"):
        con.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, '1')", (f"editorial:{n}",))
    B.save_post(con, m)
    con.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, '1')", (f"own_post:{n}",))
    con.commit()
    try:
        if B.analyze_post(con, n, notify=True):
            B.notify_subscribers(con, n)
    except Exception:
        log.exception("posting: analyze %s", n)
    link = f"<a href=\"{B.post_link(n)}\">пост №{n}</a>"
    if m.get("_button_warning"):
        link += "\n⚠️ Пост опубликован. Проверь кнопки в канале. Повторно отправлять пост не нужно."
    for aid in {uid} | B.ADMIN_IDS | POST_IDS:
        try:
            B.send(aid, (f"✅ {note}: {link}" if aid == uid else f"📣 {note} через бота: {link}"))
        except B.TgError:
            pass
    return n


def _check_len(con, chat, d):
    if plain_len(d.get("text", "")) > _limit(con, d):
        B.send(chat, f"⚠️ {plain_len(d['text'])} знаков, лимит {_limit(con, d)}. Сократи через «✏️ Исправить» "
                     "или убери обложку.")
        return False
    return True


def _max_warning(text):
    for aid in B.ADMIN_IDS:
        try:
            B.send(aid, "⚠️ " + html.escape(text))
        except Exception:
            log.warning("MAX notification failed")


def _max_start(con, key, d, photo):
    if not (os.getenv("MAX_BOT_TOKEN") or os.getenv("MAX_CHANNEL_ID")):
        return
    try:
        import max_delivery
        original = d.get("kind") == "button"
        text = entities_html(d["original"], d.get("original_entities")) if original else d["text"]
        if original:
            photo = d.get("original_photo")
        import max_editions
        button=d.get("button") if original else None
        lookups={}
        edition=max_editions.kind(d,text)
        if edition:
            text,button=max_editions.adapt(con,B,edition,text,button,_max_warning,lookups)
        local = edition=="digest" and bool(photo)
        if str(photo).startswith("cover:"):
            row = con.execute("SELECT path,file_id FROM post_covers WHERE id=?", (int(photo[6:]),)).fetchone()
            local = bool(row["path"])
            photo = os.path.join(COVER_DIR, row["path"]) if local else row["file_id"]
        max_delivery.enqueue(con, key, text, photo, local, bool(_sound_params(d)),
                             button, download, _max_warning,lookups=lookups)
    except Exception:
        log.exception("MAX enqueue failed")
        _max_warning(f"MAX {key} — проверь отправку.")


def publish(con, uid, chat, mid, d):
    if not _check_len(con, chat, d) or not guard(con, uid, chat, d, "pub"):
        return
    text = d.get("text", "")
    if d.get("kind") != "button":
        d["text"] = text = _clean_location_lines(text)
    _max_start(con, f"manual-{uid}-{mid}", d, _cover_file(con, d))
    try:
        if d.get("kind") == "button":
            m = _publish_original(con, d)
        else:
            m = _to_channel(con, text, _cover_file(con, d), **_sound_params(d))
    except B.TgUncertain:
        B.send(chat,"⚠️ Подтверждение публикации не получено. Проверь канал перед повторной отправкой — пост мог уже выйти.")
        return
    except B.TgError as e:
        B.send(chat, f"❌ Не опубликовал: {html.escape(str(e))}")
        return
    if os.getenv("MAX_BOT_TOKEN") and m.get("message_id"):
        try:
            con.execute("INSERT OR IGNORE INTO state(key,value) VALUES(?,?)",
                        ("mx:post:"+str(m["message_id"]), f"manual-{uid}-{mid}"))
            con.commit()
        except Exception:
            log.exception("MAX manual post mapping failed")
    _set(con, uid, {})
    _markup(chat, mid, None)
    if d.get("kind") != "button" and is_salary_index(text):
        B.IV.attach_post_button(con, m["message_id"], B.IV.INDEX, "index")
    _after(con, uid, m, "Опубликовано")
    if d.get("kind") == "index":
        B.RC.activate(con, d)
    sample_final(con, d.get("sample_id"), text, "pub", m.get("message_id"))


def is_salary_index(text):
    plain = html.unescape(re.sub(r"<[^>]+>", "", text))
    heading = next((line.strip() for line in plain.splitlines() if line.strip()), "")
    return bool(re.match(r"^[^\w]*индексация\s+(?:зарплат\w*|ставок)\b", heading, re.IGNORECASE))


# ---------- отложенная публикация ----------
# Telegram не даёт боту ставить посты в «отложенные» канала, поэтому очередь у бота: в нужную минуту он публикует сам.

MSK = 3 * 3600
SLOT_FROM, SLOT_TO = 9, 23        # кнопки времени: с 9:00 до 22:00 по часам
SLOT_GAP = 20 * 60                # другой пост ближе 20 минут — слот помечаем занятым

QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS post_queue(
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, at INTEGER, text TEXT, file_id TEXT,
  status TEXT DEFAULT 'wait', message_id INTEGER, created INTEGER, err TEXT);
"""
SCHEMA += QUEUE_SCHEMA


_qcols = set()


def _queue_cols(con):
    """post_queue.draft — черновик целиком (исходник, контакты, обложка), чтобы из очереди можно было переписать."""
    if id(con) in _qcols:
        return
    if "draft" not in {r[1] for r in con.execute("PRAGMA table_info(post_queue)")}:
        con.execute("ALTER TABLE post_queue ADD COLUMN draft TEXT")
        con.commit()
    _qcols.add(id(con))


def msk_ts(y, mo, d, h, mi):
    """Время по Москве → unix."""
    import calendar
    return calendar.timegm((y, mo, d, h, mi, 0, 0, 0, 0)) - MSK


def fmt_at(ts):
    t, now = time.gmtime(ts + MSK), time.gmtime(time.time() + MSK)
    day = ("сегодня" if t.tm_yday == now.tm_yday and t.tm_year == now.tm_year else
           "завтра" if (ts + MSK) // 86400 - (time.time() + MSK) // 86400 == 1 else time.strftime("%d.%m", t))
    return f"{day} в {time.strftime('%H:%M', t)}"


def busy(con, ts, skip_id=None):
    return con.execute("SELECT 1 FROM post_queue WHERE status='wait' AND ABS(at-?)<? AND id IS NOT ?",
                       (ts, SLOT_GAP, skip_id)).fetchone() is not None


def time_kb(con, target, day=0):
    """target: 'd' — черновик, 'q<id>' — перенос поста из очереди. day: 0 сегодня, 1 завтра."""
    now = time.time()
    base = time.gmtime(now + MSK + day * 86400)
    btns = []
    for h in range(SLOT_FROM, SLOT_TO):
        ts = msk_ts(base.tm_year, base.tm_mon, base.tm_mday, h, 0)
        if ts < now + 120:
            continue
        btns.append((("🔸" if busy(con, ts, _qid(target)) else "") + f"{h}:00", f"po:at:{target}:{ts}"))
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([("📅 Завтра ▸", f"po:day:{target}:1") if day == 0 else ("◂ Сегодня", f"po:day:{target}:0")])
    rows.append([("↩️ Назад", "po:back" if target == "d" else "po:qlist")])
    return B.kb(rows)


def _qid(target):
    return int(target[1:]) if target.startswith("q") else None


TIME_RE = re.compile(r"^\s*(?:(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s+)?(\d{1,2})[:.](\d{2})\s*$")


def parse_time(text):
    """«15:30» (сегодня, если прошло — завтра), «28.11 15:30», «28.11.2026 9:05»; также «20:05 29.11»,
    «29.11 в 20:05», «сегодня/завтра 20:05». → unix или None."""
    t = re.sub(r"\s+", " ", (text or "").lower().replace(",", " ")).strip()
    t = re.sub(r"(^|\s)(?:в|на)(?=\s)", " ", t).strip()
    day = re.match(r"(сегодня|завтра|послезавтра)\s+(.+)$", t) or re.match(r"(.+?)\s+(сегодня|завтра|послезавтра)$", t)
    if day:
        w, rest = (day.group(1), day.group(2)) if day.group(1) in ("сегодня", "завтра", "послезавтра") \
            else (day.group(2), day.group(1))
        n = time.gmtime(time.time() + MSK + 86400 * ("сегодня", "завтра", "послезавтра").index(w))
        t = f"{n.tm_mday}.{n.tm_mon}.{n.tm_year} {rest}"
    sw = re.match(r"^(\d{1,2}[:.]\d{2})\s+(\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?)$", t)
    if sw and ":" in sw.group(1):   # «20:05 29.11» → «29.11 20:05»
        t = f"{sw.group(2)} {sw.group(1)}"
    m = TIME_RE.match(t)
    if not m:
        return None
    dd, mm, yy, hh, mi = m.groups()
    hh, mi = int(hh), int(mi)
    if hh > 23 or mi > 59:
        return None
    now = time.gmtime(time.time() + MSK)
    try:
        if dd:
            y = int(yy) + (2000 if yy and len(yy) == 2 else 0) if yy else now.tm_year
            ts = msk_ts(y, int(mm), int(dd), hh, mi)
            if not yy and ts < time.time() - 86400:
                ts = msk_ts(y + 1, int(mm), int(dd), hh, mi)   # «05.01» в декабре — следующий год
        else:
            ts = msk_ts(now.tm_year, now.tm_mon, now.tm_mday, hh, mi)
            if ts <= time.time():
                ts += 86400
    except (ValueError, OverflowError):
        return None
    return ts


def ask_time(con, uid, chat, mid, target):
    if target == "d":
        d = _get(con, uid)
        d["wait"] = "time"
        _set(con, uid, d)
    else:
        _set_wait_q(con, uid, _qid(target))
    _markup(chat, mid, time_kb(con, target))
    B.send(chat, "🕒 Выбери время кнопкой (🔸 — рядом уже есть пост) или напиши: <code>15:30</code> "
                 "или <code>28.11 15:30</code> (по Москве).")


def _set_wait_q(con, uid, qid):
    con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"postq:{uid}", str(qid)))
    con.commit()


def _pop_wait_q(con, uid):
    r = con.execute("SELECT value FROM state WHERE key=?", (f"postq:{uid}",)).fetchone()
    con.execute("DELETE FROM state WHERE key=?", (f"postq:{uid}",))
    con.commit()
    return int(r["value"]) if r else None


def set_time(con, uid, chat, target, ts):
    if ts < time.time() + 60:
        B.send(chat, "Это время уже прошло — выбери другое.")
        return
    if ts > time.time() + 30 * 86400:
        B.send(chat, "Дальше 30 дней не планирую — выбери время поближе.")
        return
    warn = "\n⚠️ Рядом (±20 мин) уже стоит пост — проверь /ochered." if busy(con, ts, _qid(target)) else ""
    if target == "d":
        d = _get(con, uid)
        if not d or d.get("wait") in ("mode", "button"):
            B.send(chat, "Черновик не найден — перешли пост ещё раз.")
            return
        if not _check_len(con, chat, d):
            return
        _queue_cols(con)
        keep = {k: v for k, v in d.items() if k not in ("wait", "requeue_at")}
        con.execute("INSERT INTO post_queue(uid, at, text, file_id, created, draft) VALUES(?,?,?,?,?,?)",
                    (uid, ts, d["text"], _cover_file(con, d), int(time.time()), json.dumps(keep, ensure_ascii=False)))
        _set(con, uid, {})
        sample_final(con, d.get("sample_id"), d["text"], "sched")
        B.event(con, uid, "post_sched", str(ts))
        B.send(chat, f"🕒 Запланировано на <b>{fmt_at(ts)}</b>.{warn}\nВся очередь: /ochered")
    else:
        qid = _qid(target)
        cur = con.execute("UPDATE post_queue SET at=? WHERE id=? AND status='wait'", (ts, qid))
        con.commit()
        B.send(chat, (f"🕒 Перенёс на <b>{fmt_at(ts)}</b>.{warn}" if cur.rowcount
                      else "Этот пост уже вышел или удалён."))
        _pop_wait_q(con, uid)


def queue_list(con, chat):
    rows = con.execute("SELECT * FROM post_queue WHERE status='wait' ORDER BY at").fetchall()
    uncertain=con.execute("SELECT id,at FROM post_queue WHERE status='uncertain' ORDER BY at DESC LIMIT 10").fetchall()
    if not rows and not uncertain:
        B.send(chat, "🕒 Очередь пуста.")
        return
    lines = [f"🕒 <b>Запланировано: {len(rows)}</b>"]
    if uncertain:
        lines.append("⚠️ Проверь в канале неподтверждённые посты: "+", ".join(f"№{r['id']} ({fmt_at(r['at'])})" for r in uncertain))
    btns = []
    for r in rows[:30]:
        plain = html.unescape(re.sub(r"<[^>]+>", "", r["text"]))
        first = next((l for l in plain.splitlines() if l.strip() and not l.startswith("#")), "")[:45]
        lines.append(f"• <b>{fmt_at(r['at'])}</b>{' 🖼' if r['file_id'] else ''} — {html.escape(first)}")
        btns.append([(f"{time.strftime('%d.%m %H:%M', time.gmtime(r['at'] + MSK))} ⚙️", f"po:qone:{r['id']}")])
    B.send(chat, "\n".join(lines), B.kb(btns))


def _queue_kb(draft, qid):
    remove = ("🗑 Убрать из очереди", f"po:qdel:{qid}")
    rows = [[("🕒 Другое время", f"po:qtime:{qid}"), ("▶️ Сейчас", f"po:qnow:{qid}")], [remove],
            [("↩️ К очереди", "po:qlist")]]
    if draft.get("kind") == "button":
        rows = _edit_rows(draft, qid) + rows
    else:
        rows.insert(0, [("✏️ Исправить текст", f"po:qedit:{qid}"), ("🖼 Обложка", f"po:qcov:{qid}")])
        rows[2].insert(0, ("🔁 Переписать ещё", f"po:qredo:{qid}"))
    if draft:
        rows[0:0] = _sound_rows(draft, qid)
    return B.kb(rows)


def queue_one(con, chat, qid):
    r = con.execute("SELECT * FROM post_queue WHERE id=?", (qid,)).fetchone()
    if not r or r["status"] != "wait":
        B.send(chat, "Этот пост уже вышел или удалён.")
        return
    draft = _queued_draft(r)
    if draft.get("kind") != "button":
        r = dict(r, text=_clean_location_lines(r["text"]))
    if draft:
        draft["text"] = r["text"]
    kbd = _queue_kb(draft, qid)
    head = f"🕒 <b>{fmt_at(r['at'])}</b>\n\n"
    if draft.get("kind") == "button":
        B.send(chat, head.rstrip(), kbd)
        _send_original(chat, draft)
        return
    if r["file_id"] and plain_len(head) + plain_len(r["text"]) <= CAPTION_MAX:
        try:
            send_photo(con, chat, r["file_id"], head + r["text"], kbd)
            return
        except B.TgError:
            pass
    B.send(chat, head + r["text"], kbd)


def queue_cover_kb(con, qid):
    """Выбор обложки для поста в очереди."""
    r = con.execute("SELECT * FROM post_queue WHERE id=?", (qid,)).fetchone()
    cur = (r["file_id"] or "") if r else ""
    btns = [(("✅ " if cur == f"cover:{c['id']}" else "") + c["name"], f"po:qcset:{qid}:{c['id']}") for c in covers(con)]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.insert(0, [("📤 Загрузить готовую", f"po:upload:{qid}")])
    rows.append([(("✅ " if not cur else "") + "🚫 Без обложки", f"po:qcset:{qid}:none")])
    rows.append([("↩️ Назад", f"po:qone:{qid}")])
    return B.kb(rows)


def queue_set_cover(con, chat, qid, v):
    r = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
    if not r:
        B.send(chat, "Этот пост уже вышел или удалён.")
        return
    ref = None if v == "none" else f"cover:{int(v)}"
    if ref and plain_len(r["text"]) > CAPTION_MAX:
        B.send(chat, f"⚠️ Текст {plain_len(r['text'])} знаков — с обложкой можно до {CAPTION_MAX}. "
                     "Сначала сократи через «✏️ Исправить текст».")
        return
    con.execute("UPDATE post_queue SET file_id=? WHERE id=?", (ref, qid))
    con.commit()
    queue_one(con, chat, qid)


def _qedit_get(con, uid):
    r = con.execute("SELECT value FROM state WHERE key=?", (f"postqe:{uid}",)).fetchone()
    return int(r["value"]) if r else None


def _qedit_set(con, uid, qid):
    if qid is None:
        con.execute("DELETE FROM state WHERE key=?", (f"postqe:{uid}",))
    else:
        con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (f"postqe:{uid}", str(qid)))
    con.commit()


def queue_edit_text(con, msg, qid):
    """Новый текст для поста в очереди (строку «🕒 …» из карточки, если скопировали, убираем)."""
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    _qedit_set(con, uid, None)
    r = con.execute("SELECT * FROM post_queue WHERE id=? AND status='wait'", (qid,)).fetchone()
    if not r:
        B.send(chat, "Этот пост уже вышел или удалён — правка не сохранена.")
        return
    if _queued_draft(r).get("kind") == "button":
        queue_one(con, chat, qid)
        return
    new, what = apply_patch(r["text"], msg.get("text"))
    if new or what:
        if new:
            con.execute("UPDATE post_queue SET text=? WHERE id=?", (new, qid))
            con.commit()
            B.send(chat, f"✏️ Поменял {what}. Так пост выйдет:")
        else:
            B.send(chat, f"⚠️ Не поменял: {what}.")
        queue_one(con, chat, qid)
        return
    if len((msg.get("text") or "").strip()) < MIN_LEN:
        B.send(chat, PATCH_HELP)
        _qedit_set(con, uid, qid)    # ждём правку дальше
        return
    raw, ents = msg.get("text") or "", msg.get("entities") or []
    first = raw.split("\n", 1)[0]
    if first.startswith("🕒"):   # убираем строку с временем и пустую строку после неё, сдвигаем форматирование
        cut = len(first) + 1
        while raw[cut:cut + 1] == "\n":
            cut += 1
        shift = len(raw[:cut].encode("utf-16-le")) // 2
        raw = raw[cut:]
        ents = [dict(e, offset=e["offset"] - shift) for e in ents if e["offset"] >= shift]
    fmt = [x for x in ents if x.get("type") not in PLAIN_ENTS]
    text, kept = keep_details(r["text"], (entities_html(raw, fmt) if fmt else auto_format(raw)).strip())
    if kept:
        B.send(chat, "ℹ️ Свёрнутый блок подробностей не скопировался — вернул его из прошлой версии.")
    limit = CAPTION_MAX if r["file_id"] else TEXT_MAX
    if plain_len(text) > limit:
        B.send(chat, f"⚠️ {plain_len(text)} знаков, лимит {limit}" + (" с обложкой" if r["file_id"] else "") +
               ". Не сохранил — сократи и пришли ещё раз (снова нажми «✏️ Исправить текст»).")
        return
    con.execute("UPDATE post_queue SET text=? WHERE id=?", (text, qid))
    con.commit()
    B.send(chat, "✏️ Сохранил. Так пост выйдет:")
    queue_one(con, chat, qid)


def recover_publications(con):
    con.execute("UPDATE post_queue SET status='uncertain',err='Перезапуск во время публикации; проверь канал' WHERE status='sending'")
    con.commit()


def _queued_draft(row):
    try:
        return json.loads(row["draft"] or "{}") if "draft" in row.keys() else {}
    except ValueError:
        return {}


def _publish_q(con, r):
    if not con.execute("UPDATE post_queue SET status='sending' WHERE id=? AND status='wait'",(r["id"],)).rowcount:
        return None
    con.commit()
    # Правка могла завершиться после чтения очереди и до захвата публикации.
    r = con.execute("SELECT * FROM post_queue WHERE id=?", (r["id"],)).fetchone()
    draft = _queued_draft(r)
    if draft.get("kind") != "button":
        r = dict(r, text=_clean_location_lines(r["text"]))
    draft["text"] = r["text"]
    _max_start(con, f"queue-{r['id']}", draft, r["file_id"])
    try:
        if draft.get("kind") == "button":
            m = _publish_original(con, draft)
        else:
            m = _to_channel(con, r["text"], r["file_id"], **_sound_params(draft))
    except B.TgError as e:
        uncertain=isinstance(e,B.TgUncertain)
        con.execute("UPDATE post_queue SET status=?, err=? WHERE id=?", ("uncertain" if uncertain else "error",str(e)[:300],r["id"]))
        con.commit()
        for aid in {r["uid"]} | B.ADMIN_IDS:
            try:
                heading=f"⚠️ Запланированный пост ({fmt_at(r['at'])}): подтверждение потеряно, проверь канал перед повтором." if uncertain else f"❌ Запланированный пост ({fmt_at(r['at'])}) не вышел: {html.escape(str(e))}"
                B.send(aid, heading+"\n"
                            f"Текст:\n{html.escape(html.unescape(re.sub(r'<[^>]+>', '', r['text']))[:1500])}")
            except B.TgError:
                pass
        return None
    con.execute("UPDATE post_queue SET status='done', message_id=? WHERE id=?", (m["message_id"], r["id"]))
    con.commit()
    n = _after(con, r["uid"], m, "Вышел запланированный")
    if draft.get("kind") == "index":
        B.RC.activate(con, draft)
    sample_final(con, draft.get("sample_id"), r["text"], "pub", m["message_id"])   # текст с правками в очереди
    return n


def tick(con):
    """Каждый проход цикла: публикуем всё, чему пришло время (по одному, чтобы не залпом)."""
    if os.getenv("MAX_BOT_TOKEN"):
        try:
            import max_delivery
            max_delivery.tick(con, download, _max_warning)
        except Exception:
            log.exception("MAX delivery tick failed")
    if not enabled():
        return
    try:
        index_tick(con)
    except Exception:
        log.exception("posting: index tick")
    rows = con.execute("SELECT * FROM post_queue WHERE status='wait' AND at<=? ORDER BY at LIMIT 3",
                       (int(time.time()),)).fetchall()
    for r in rows:
        if time.time() - r["at"] > 6 * 3600:   # бот лежал больше 6 часов — не публикуем вслепую
            con.execute("UPDATE post_queue SET status='late' WHERE id=?", (r["id"],))
            con.commit()
            for aid in {r["uid"]} | B.ADMIN_IDS:
                try:
                    B.send(aid, f"⚠️ Пост на {fmt_at(r['at'])} не вышел вовремя (бот был недоступен). "
                                f"Текст:\n{html.escape(html.unescape(re.sub(r'<[^>]+>', '', r['text']))[:1500])}")
                except B.TgError:
                    pass
            continue
        _publish_q(con, r)


def _has_wait_q(con, uid):
    return con.execute("SELECT 1 FROM state WHERE key=?", (f"postq:{uid}",)).fetchone() is not None


def is_own(con, message_id):
    """Пост опубликован ботом и уже обработан — повторно подписчикам не рассылаем."""
    return con.execute("SELECT 1 FROM state WHERE key=?", (f"own_post:{message_id}",)).fetchone() is not None


HELP = ("📝 <b>Посты через бота</b>\n\n"
        "Перешли пост или пришли текст. Бот предложит добавить кнопку к исходному тексту "
        "или переписать вакансию в формате канала, затем покажет превью. В канал уходит только по кнопке «✅ Опубликовать» "
        "или в назначенное время через «🕒 Запланировать».\n\n"
        "✏️ В посте с кнопкой можно менять текст, ссылку и фото, а также добавить «Поделиться с коллегой».\n\n"
        "🕒 <code>/ochered</code> — запланированные посты: посмотреть, перенести, выпустить сейчас, убрать.\n\n"
        "🖼 «Обложки» — выбрать одну из наших (подходящая отмечена ⭐) или без обложки.")


HELPER_HELP = ("🛠 <b>Команды</b>\n\n"
               "📝 Перешли вакансию или вставь текст — бот соберёт пост. "
               "В канал уходит только по кнопке «✅ Опубликовать» или в назначенное время.\n\n"
               "/post — как работают посты через бота\n"
               "/ochered — запланированные посты: перенести, выпустить, убрать\n"
               "/zp_post — индекс зарплат: превью, в канал по кнопке\n"
               "/help — этот список")


def on_message(con, msg):
    """Сообщения в личке от админа или помощника. True — обработали."""
    uid, chat = msg["from"]["id"], msg["chat"]["id"]
    if not (enabled() and allowed(uid)):
        return False
    text = (msg.get("text") or msg.get("caption") or "").strip()
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
    if cmd:
        _cover_uploads.pop(uid, None)
        _button_edits.pop(uid, None)
    if uid in _cover_uploads:
        _receive_cover(con, msg)
        return True
    if uid in _button_edits:
        _edit_button_message(con, msg)
        return True
    if cmd == "/help" and uid not in B.ADMIN_IDS:   # админам — полный список в bot.py
        B.send(chat, HELPER_HELP)
    elif cmd == "/post":
        d = _get(con, uid)
        d["accept_short"] = True
        _set(con, uid, d)
        B.send(chat, HELP)
    elif cmd == "/ochered":
        queue_list(con, chat)
    elif cmd == "/zp_post":
        zp_post(con, uid, chat)
    elif cmd == "/obrazcy" and uid in B.ADMIN_IDS:
        samples_export(con, chat, (text.split() + [""])[1])
    elif cmd:
        return False
    elif uid == chat and _get(con, uid).get("wait") == "details":
        _save_details(con, msg, _get(con, uid))
    elif _get(con, uid).get("wait") == "button":
        d = _get(con, uid)
        if not (msg.get("forward_origin") or msg.get("forward_from_chat") or msg.get("forward_from")):
            _button_input(con, uid, chat, d, text)
        else:
            return start(con, msg)
    elif _get(con, uid).get("wait") == "original_cover":
        photos = msg.get("photo")
        if photos:
            draft = _get(con, uid)
            draft.pop("wait")
            draft["original_photo"] = photos[-1]["file_id"]
            _save_original_preview(con, uid, chat, draft)
        else:
            B.send(chat, "Пришли картинку как фото или нажми «Назад» под превью.")
    elif msg.get("text") and _qedit_get(con, uid) and not (msg.get("forward_origin") or msg.get("forward_from_chat")):
        queue_edit_text(con, msg, _qedit_get(con, uid))
    elif msg.get("photo") and _get(con, uid).get("wait") == "gen":
        B.send(chat, "🎨 Собираю обложку…")
        make_cover(con, uid, chat, msg["photo"][-1]["file_id"])
        preview(con, uid, chat)
    elif waiting_edit(con, uid) and msg.get("text"):
        on_edit_text(con, msg)
    elif msg.get("text") and parse_time(msg["text"]) and (_get(con, uid).get("wait") == "time" or
                                                          _has_wait_q(con, uid)):
        q = _pop_wait_q(con, uid)
        set_time(con, uid, chat, f"q{q}" if q else "d", parse_time(msg["text"]))
    elif msg.get("text") and len(msg["text"]) < 40 and re.search(r"\d{1,2}[:.]\d{2}", msg["text"]) and \
            (_get(con, uid).get("wait") == "time" or _has_wait_q(con, uid)):
        B.send(chat, "🕒 Не понял время. Напиши так: <code>20:05</code>, <code>29.11 20:05</code> "
                     "или <code>завтра 20:05</code> — или выбери кнопкой.")
    else:
        return start(con, msg, force=_get(con, uid).get("accept_short", False))
    return True
