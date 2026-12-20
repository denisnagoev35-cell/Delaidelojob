"""Graduate-only interview guide. No channel calls, salary writes or AI requests."""
import json
import random
import secrets

import guide_bar
import guide_barista
import guide_waiter

BOOKS = {"barista": guide_barista, "bar": guide_bar, "waiter": guide_waiter}
INTRO = {
    "barista": "Разберись, как настроить помол, взбить молоко и принять заказ, когда у стойки очередь.",
    "bar": "Повтори рецепты по техкартам и узнай, как справиться с очередью заказов и закрыть смену.",
    "waiter": "Разбери, как встретить гостей, принять сложный заказ и объяснить, почему задерживается горячее.",
}
SECTIONS = (
    "🙋 Что спросить у работодателя?",
    "🚩 Что должно насторожить?",
    "💰 Как договориться о зарплате?",
    "📝 Как рассказать о себе?",
    "🎯 Как пройти пробную смену?",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS graduate_practice(
    pass_id INTEGER PRIMARY KEY, attempt TEXT NOT NULL, plan TEXT NOT NULL,
    answers TEXT NOT NULL DEFAULT ''
);
"""
SIZE = 10
LETTERS = "АБВ"
# Optional reading is shown after the answer, never before a quiz choice.
ALLERGENS = ("Проверка аллергенов · FSA", "https://www.gov.uk/government/publications/allergen-checklist-for-food-businesses")
READING = {
    ("barista", 0): ("Подготовка таблетки · La Marzocco", "https://home.lamarzoccousa.com/what-should-my-espresso-puck-look-like/"),
    ("barista", 1): ("Помол и время · Barista Hustle", "https://www.baristahustle.com/espresso-recipes-time/"),
    ("barista", 3): ("Микропена · Barista Hustle", "https://www.baristahustle.com/lesson/la-1-01-making-microfoam/"),
    ("barista", 9): ALLERGENS,
    ("bar", 0): ("Негрони · IBA", "https://iba-world.com/iba-cocktail/negroni/"),
    ("bar", 1): ("Дайкири · IBA", "https://iba-world.com/iba-cocktail/daiquiri/"),
    ("bar", 11): ALLERGENS,
    ("waiter", 6): ALLERGENS,
}


def new_plan():
    # Two independent cases per topic, no repeats in the same round.
    pool = [i for start in range(0, 15, 3) for i in random.sample(range(start, start+3), 2)]
    random.shuffle(pool)
    return [[i, random.sample(range(3), 3)] for i in pool]


def render(g, db, args, btn, show, heading):
    book = BOOKS[g["prof"]]
    pid = g["pid"]
    back = btn("← К справочнику", "tips")
    def link(label, route):
        return btn(label, "tips:"+route)
    def screen(text, rows):
        return show(heading+"\n\n"+text, rows)
    def menu():
        rows = [link("💬 Вопросы на собеседовании", "topics"),
                link("🧠 Проверить свои знания", "quiz")]
        rows.extend(link(label, f"page:{2*i}") for i,label in enumerate(SECTIONS))
        text = ("📚 <b>Подготовка к собеседованию</b>\n"+INTRO[g["prof"]]+
                "\n\n<b>Есть пять минут?</b> Выбери вопрос и попробуй ответить вслух. Затем сравни свой ответ с примером."
                "\n\n<b>Хочешь проверить себя?</b> Пройди тест из 10 вопросов. После каждого ответа ты увидишь пояснение.")
        return screen(text, rows+[btn("← В кабинет выпускника", "home")])
    def topics():
        return screen("💬 <b>Что могут спросить</b>\n\nВыбери одну из пяти тем. В каждой — три вопроса с примерами ответов.",
                      [link(t, f"topic:{i}") for i,t in enumerate(book.TOPICS)]+[back])
    def topic(i):
        start = i*3
        lines = [f"<b>{book.TOPICS[i]}</b>"]
        rows = []
        for n in range(start,start+3):
            lines.append(f"{n-start+1}. {book.CARDS[n][0]}")
            rows.extend(link(f"Вопрос {n-start+1}", f"ask:{n}"))
        return screen("\n\n".join(lines), [rows,link("← Все темы","topics")])
    def interview(n, reveal):
        q, example, note = book.CARDS[n][:3]
        text = f"💬 <b>{book.TOPICS[n//3]}</b> · {n%3+1}/3\n\n<b>{q}</b>"
        if not reveal:
            return screen(text+"\n\nПопробуй уложиться в 30 секунд. Если есть подходящий пример из практики, расскажи о нём.",
                          [link("💡 Показать пример ответа",f"answer:{n}"),
                           link("← К вопросам темы", f"topic:{n//3}")])
        text += f"\n\n<b>Пример ответа</b>\n{example}\n\n💡 {note}"
        if (g["prof"],n) in READING:
            label,url = READING[g["prof"],n]
            text += f'\n\n📖 <a href="{url}">{label}</a> (англ.)'
        rows = []
        if n%3 < 2:
            rows.append(link("Следующий вопрос →", f"ask:{n+1}"))
        elif n < 14:
            rows.append(link("Следующая тема →",f"topic:{n//3+1}"))
        rows += [link("← К вопросу",f"ask:{n}"), link("Все темы","topics")]
        return screen(text, rows)
    def page(i):
        title,body,tip = book.PAGES[i]
        text = f"<b>{SECTIONS[i//2]}</b> · {i%2+1}/2\n\n<b>{title}</b>\n\n{body}\n\n💡 {tip}"
        if i==8:
            text += ('\n\nЕсли тебе поручают обычную работу в смене, заранее согласуй оформление и оплату. '
                     'На работников в период испытания распространяется '
                     '<a href="https://www.consultant.ru/document/cons_doc_LAW_34683/cc065f088bd92d312b5fae714377b25f557ac44a/">трудовое законодательство</a>.')
        if i%2:
            return screen(text,[link("← Назад",f"page:{i-1}"),back])
        return screen(text,[link(book.PAGES[i+1][0]+" →",f"page:{i+1}"),back])

    if not args:
        return menu()
    op,*rest = args
    if op=="topics":
        return topics()
    if op in ("topic","ask","answer","page"):
        limit = {"topic":5,"ask":15,"answer":15,"page":10}[op]
        if len(rest)!=1 or rest[0] not in {str(n) for n in range(limit)}:
            return menu()
        n = int(rest[0])
        if op=="page":
            return page(n)
        if op=="topic":
            return topic(n)
        return interview(n,op=="answer")
    if op not in ("quiz","begin","play","pick","why","score","review","study"):
        return menu()

    def read():
        return db.execute("SELECT attempt,plan,answers FROM graduate_practice WHERE pass_id=?",(pid,)).fetchone()
    state = read()
    if state:
        try:
            saved=json.loads(state[1])
            valid=(isinstance(saved,list) and len(saved)==SIZE and
                   all(type(n) is int and 0<=n<len(book.CARDS) and isinstance(order,list)
                       and all(type(x) is int for x in order) and sorted(order)==[0,1,2]
                       for n,order in saved) and len({n for n,_ in saved})==SIZE
                   and isinstance(state[2],str) and len(state[2])<=SIZE
                   and all(x in "012" for x in state[2]))
        except (ValueError,TypeError,RecursionError):
            valid=False
        if not valid:
            with db:
                db.execute("DELETE FROM graduate_practice WHERE pass_id=? AND attempt=?",(pid,state[0]))
            return screen("Не удалось восстановить эту попытку. Можно начать тест заново.",
                          [link("Начать заново","begin:first"),back])
    if op=="begin" and rest==[state[0] if state else "first"] and (not state or len(state[2])==SIZE):
        with db:
            db.execute("""INSERT INTO graduate_practice(pass_id,attempt,plan) VALUES(?,?,?)
                ON CONFLICT(pass_id) DO UPDATE SET attempt=excluded.attempt,plan=excluded.plan,answers=''
                WHERE graduate_practice.attempt=? AND length(graduate_practice.answers)=?""",
                       (pid,secrets.token_hex(4),json.dumps(new_plan()),rest[0],SIZE))
        state = read()
        op,rest = "play",[state[0]]
    if op=="quiz" or not state or not rest or rest[0]!=state[0]:
        rows = []
        text = ("🧠 <b>Проверка знаний</b>\n\n10 рабочих ситуаций, по две на каждую тему. "
                "Выбери один ответ на каждый вопрос. Если прервёшься, сможешь продолжить с того же места.\n\n"
                "Школа и работодатели не увидят твои ответы.")
        if state and len(state[2])<SIZE:
            rows.append(link(f"Продолжить · {len(state[2])}/10",f"play:{state[0]}"))
            if state[2]:
                rows.append(link("Разбор последнего ответа",f"why:{state[0]}:{len(state[2])-1}"))
        else:
            if state:
                rows.append(link("Мой результат",f"score:{state[0]}"))
                text += "\nНовая попытка заменит предыдущий результат."
            rows.append(link("Пройти заново" if state else "Начать тест","begin:"+(state[0] if state else "first")))
        return screen(text,rows+[back])

    token,raw,answers = state
    plan = json.loads(raw)
    def item(pos):
        index,order = plan[pos]
        return index,order,book.CARDS[index]
    def explain(pos, review=False):
        index,order,card = item(pos)
        chosen = order[int(answers[pos])]
        title = "✅ Верно" if chosen==0 else "💡 Разберём ответ"
        text = (f"<b>{title}</b> · {pos+1}/10\n\n{card[3]}\n\n"
                f"<b>Твой ответ</b>\n{card[4+chosen]}\n")
        if chosen:
            text += f"\n<b>Лучший вариант</b>\n{card[4]}\n"
        text += "\n"+card[7]
        if review:
            rows=[link("💬 Как ответить на собеседовании",f"study:{token}:{pos}"),
                  link("← К результату",f"score:{token}")]
        else:
            rows=[link("Мой результат" if len(answers)==SIZE else "Дальше →",f"play:{token}"),
                  link("← К вопросу",f"review:{token}:{pos}")]
        return screen(text,rows+[back])

    if (op=="pick" and len(rest)==3 and answers and rest[1]==str(len(answers)-1)
            and rest[2] in ("0","1","2")):
        return explain(len(answers)-1)
    if op=="pick" and len(rest)==3 and rest[1]==str(len(answers)) and len(answers)<SIZE and rest[2] in ("0","1","2"):
        # A double tap, including one from another message, can only score once.
        with db:
            db.execute("UPDATE graduate_practice SET answers=answers||? WHERE pass_id=? AND attempt=? AND answers=?",
                       (rest[2],pid,token,answers))
        latest = read()
        if not latest or latest[0]!=token or len(latest[2])<=len(answers):
            return menu()
        pos = len(answers)
        answers = latest[2]
        return explain(pos)
    if op in ("why","review","study") and len(rest)==2 and rest[1] in {str(i) for i in range(len(answers))}:
        pos = int(rest[1])
        if op=="why":
            return explain(pos,len(answers)==SIZE)
        index,order,card = item(pos)
        if op=="study":
            text = f"💬 <b>{card[0]}</b>\n\n{card[1]}\n\n💡 {card[2]}"
            return screen(text,[link("← К разбору",f"why:{token}:{pos}"),back])
        text = f"🧠 <b>{book.TOPICS[index//3]}</b> · {pos+1}/10\n\n{card[3]}\n"
        for j,k in enumerate(order):
            text += f"\n{LETTERS[j]}. {card[4+k]}"
        return screen(text+"\n\nОтвет уже учтён.",[link("К объяснению →",f"why:{token}:{pos}"),back])
    if len(answers)==SIZE:
        wrong = [i for i,a in enumerate(answers) if plan[i][1][int(a)]!=0]
        text = f"🎯 <b>Результат — {SIZE-len(wrong)} из 10</b>\n"
        rows = []
        for t,title in enumerate(book.TOPICS):
            errors = [i for i in wrong if plan[i][0]//3==t]
            text += f"\n{title} — {2-len(errors)}/2"
        if wrong:
            text += "\n\n<b>Что повторить</b>\nНажми на номер вопроса, чтобы разобрать ошибку и посмотреть пример ответа на собеседовании."
            for i in wrong:
                rows.append(link(f"{i+1} · {book.TOPICS[plan[i][0]//3]}",f"why:{token}:{i}"))
        else:
            text += "\n\nВсе ответы верны! Теперь попробуй объяснить свой выбор вслух, как на собеседовании."
        rows += [link("💬 Вопросы на собеседовании","topics"),link("← К тесту","quiz"),back]
        return screen(text,rows)

    pos = len(answers)
    index,order,card = item(pos)
    text = f"🧠 <b>{book.TOPICS[index//3]}</b> · {pos+1}/10\n\n<b>{card[3]}</b>\n"
    buttons = []
    for j,k in enumerate(order):
        text += f"\n{LETTERS[j]}. {card[4+k]}"
        buttons.extend(link(LETTERS[j],f"pick:{token}:{pos}:{j}"))
    rows = [buttons]
    if pos:
        rows.append(link("← К разбору",f"why:{token}:{pos-1}"))
    rows.append(link("← К тесту","quiz"))
    return screen(text,rows)
