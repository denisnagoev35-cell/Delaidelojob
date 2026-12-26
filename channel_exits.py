"""Read-only channel activity for the private retention report."""
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timezone

DAY = 86400
MSK = 10800
WINDOW = 3600
KINDS = ("Вакансии", "Дайджесты", "Индекс зарплат", "Аналитика", "Другие")


def publications(con, start, now):
    rows = con.execute("""
        SELECT p.date,p.message_id,p.text,v.prof,e.value,i.value
        FROM posts p LEFT JOIN vac v USING(message_id)
        LEFT JOIN state e ON e.key='editorial:'||p.message_id
        LEFT JOIN state i ON i.key='iv:post:'||p.message_id
        WHERE p.date BETWEEN ? AND ? AND trim(p.text)!=''
    """, (start-60, now))
    posts = []
    digests = set()
    for ts, mid, body, prof, editorial, tag in rows:
        title = body.strip().splitlines()[0].casefold()
        if tag == "digest" or "вакансий недели в horeca" in title or "вакансии недели в horeca" in title:
            kind = "Дайджесты"
            digests.add(ts)
        elif tag == "index" or title == "#индекс" or "индекс зарплат horeca" in title:
            kind = "Индекс зарплат"
        elif editorial == "1" or "общепит в цифрах" in title:
            kind = "Аналитика"
        else:
            kind = "Вакансии" if prof else "Другие"
        if ts >= start:
            posts.append((ts, mid, kind))
    # digest_pub stores the vacancy count, not the Telegram message ID.
    for ts, in con.execute("""SELECT DISTINCT ts FROM events WHERE type='digest_pub'
                              AND ts BETWEEN ? AND ?""", (start, now)):
        if not any(abs(ts-t) <= 60 for t in digests):
            posts.append((ts, 0, "Дайджесты"))
    return sorted(posts)


def day(ts):
    return (ts+MSK)//DAY


def stamp(ts):
    return datetime.fromtimestamp(ts+MSK, timezone.utc).strftime("%d.%m.%y %H:%M")


def channel_report(con, excluded, since, now):
    row = con.execute("SELECT value FROM state WHERE key='channel_stats_since'").fetchone()
    start = max(since, int(row[0]) if row else since)
    lines = ["📢 <b>Выходы из канала · МСК</b>",
             "Включая тех, кто не запускал бота. Без админов и тестировщиков."]
    if start >= now:
        return lines + ["Пока нет периода наблюдения."]
    events = con.execute("""
        SELECT user_id,ts FROM membership_events WHERE member=0 AND ts BETWEEN ? AND ?
        UNION SELECT user_id,ts FROM channel_only_events WHERE member=0 AND ts BETWEEN ? AND ?
    """, (start, now, start, now))
    exits = [(uid,t) for uid,t in events if uid not in excluded]
    posts = publications(con, start, now)
    times = [p[0] for p in posts]
    hits, hours, daily = Counter(), Counter(), Counter()
    ambiguous = 0
    for _, ts in exits:
        hours[((ts+MSK)%DAY)//21600] += 1
        daily[day(ts)] += 1
        i = bisect_left(times, ts)-1
        if i+1 < len(times) and times[i+1] == ts:
            ambiguous += 1
        elif i >= 0 and ts-times[i] <= WINDOW:
            if i and times[i-1] == times[i]:
                ambiguous += 1
            else:
                hits[i] += 1
    lines += [f"С {stamp(start)} · выходов {len(exits)} · человек {len(set(u for u,_ in exits))}",
              " · ".join(f"{h*6:02}–{h*6+6:02} ч — {hours[h]}" for h in range(4)),
              "", "<b>В течение часа после публикации</b>",
              "Только последний пост в периоде до выхода. Просмотры и причины неизвестны.",
              "Тип · постов · выходов · в среднем на пост"]
    counts = Counter(k for _,_,k in posts)
    totals = Counter()
    for i,n in hits.items():
        totals[posts[i][2]] += n
    for kind in KINDS:
        n = counts[kind]
        avg = f"{totals[kind]/n:.2f}".replace(".", ",") if n else "—"
        lines.append(f"{kind} · {n} · {totals[kind]} · {avg}")
    lines += [f"Вне окна — {len(exits)-sum(hits.values())-ambiguous} · неоднозначно — {ambiguous}",
              "Учтены известные публикации, включая поднятия. У свежих и соседних постов окно короче."]
    if hits:
        lines.append("<b>Больше всего выходов за это время</b>")
        for i in sorted(hits, key=lambda x: (-hits[x], -times[x]))[:3]:
            ts, mid, kind = posts[i]
            name = f"№{mid} · " if mid else ""
            lines.append(f"{name}{stamp(ts)} · {kind} — {hits[i]}")
    volumes = Counter(day(t) for t in times)
    groups = Counter()
    sums = Counter()
    for d in range(day(start+DAY-1), day(now)):
        bucket = min(volumes[d]//5, 2)
        groups[bucket] += 1
        sums[bucket] += daily[d]
    lines += ["", "<b>Частота публикаций · полные дни</b>",
              "Постов в день · дней · выходов · в среднем за день"]
    for i,label in enumerate(("0–4", "5–9", "10+")):
        if groups[i]:
            avg = f"{sums[i]/groups[i]:.2f}".replace(".", ",")
            lines.append(f"{label} · {groups[i]} · {sums[i]} · {avg}")
    if not groups:
        lines.append("Пока нет полных дней.")
    return lines
