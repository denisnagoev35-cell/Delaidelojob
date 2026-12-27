"""Channel-specific versions of the three editorial formats, independent of previews."""
import html
import re

import max_dialogs as mx


def kind(d,text):
    if d.get("kind") in ("index","digest"):
        return d["kind"]
    plain=html.unescape(re.sub(r"<[^>]*>","",text))
    head=" ".join(x.strip() for x in plain.splitlines() if x.strip())[:180]
    if re.match(r"^(?:#индекс\b|[^\w]*индекс(?:ация)?\s+(?:зарплат\w*|ставок)\b)",head,re.I):
        return "index"
    if re.search(r"\bобщепит\s+в\s+цифрах\b|#общепит_?в_?цифрах\b",head,re.I):
        return "friday"


def _vacancy_links(c,text,username,deferred):
    if not username:
        return text
    pattern=r'<a href="https://t\.me/'+re.escape(username)+r'/(\d+)">([^<]+)</a>'
    def link(m):
        try:
            url=mx.post_url(c,int(m[1]),deferred=deferred)
        except Exception:
            url=None
        if url:
            return f'<a href="{html.escape(url,quote=True)}">{m[2]}</a>'
        return m[0].replace("</a>"," · Telegram</a>")
    return re.sub(pattern,link,text,flags=re.I)


def adapt(c,b,kind,text,button,warn,lookups=None):
    root=mx.get(c,"bot_url")
    if mx.get(c,"mode")!="live" or not re.fullmatch(r"https://max\.ru/[a-zA-Z0-9_]+\?start=",root):
        warn("MAX — ссылка на бота недоступна. Проверь /maxlinks. Сохраняю ссылки Telegram.")
        root=""
    if kind=="digest":
        pending={}
        username=b.channel_username()
        text=_vacancy_links(c,text,username,pending)
        if lookups is not None:
            for n,mid in pending.items():
                lookups[f"https://t.me/{username}/{n}"]=mid
        text=text.split("\n👉 Отклик и новые вакансии каждый день — ")[0].rstrip()
        text+="\n\nНажми на название профессии, чтобы открыть вакансию."
    if not root:
        return text,button
    tag={"digest":"jobs_digest","index":"salary_index","friday":"salary_friday"}[kind]
    label={"digest":"🔎 Подобрать вакансии","index":"💰 Рассчитать зарплату","friday":"🤖 Перейти в бот"}[kind]
    username=b.BOT_USERNAME.lstrip("@")
    bot_url=r"(?:https?://)?t\.me/(?:"+re.escape(username)+r"|delaidelo24bot)/?(?:\?start=[\w-]+)?"
    def target(url):
        return root+("anketa_post" if "?start=anketa" in url else tag)
    if not button or re.fullmatch(bot_url,button[1],re.I):
        button=(label,root+tag) if not button else (button[0],target(button[1]))
    text=re.sub(r'(?<![\w./])'+bot_url+r'(?=$|[\s"<>.,!)])',lambda m:target(m[0]),text,flags=re.I)
    if kind=="index":
        text=text.replace("Посчитать свою вилку по опыту и району → @delaidelo24bot",
                          "Сравни свою ставку с вакансиями по профессии и опыту в боте 👇")
        text=text.replace("📝 Ищешь работу? Оставь анкету: t.me/delaijobchat",
                          f'📝 <a href="{root}anketa_post">Оставить анкету</a>')
    mention=r"(?<![\w@])@(?:"+re.escape(username)+r"|delaidelo24bot)\b"
    text=re.sub(r'<a\b[^>]*>.*?</a>|'+mention,
                lambda m:m[0] if m[0].startswith("<") else f'<a href="{root}{tag}">Делай Дело JOB</a>',
                text,flags=re.I|re.S)
    return text,button
