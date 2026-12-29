(() => {
  const cells = [...document.querySelectorAll("[data-salary]")];
  if (!cells.length) return;

  const updatedLabel = document.querySelector("[data-salary-updated]");
  const day = 86400;
  const unavailable = "Пока недостаточно данных для оценки";
  const formatDate = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "long", year: "numeric", timeZone: "Europe/Moscow",
  });

  const panel = document.querySelector("[data-jobs]");
  const role = panel?.dataset.role;
  const titles = {barista:"Бариста", cook:"Повар", waiter:"Официант", bar:"Бармен",
                  hostess:"Хостес", staff:"Хозперсонал", kalyan:"Кальянщик"};
  function add(parent, tag, text) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  function showJobs(data) {
    if (!panel || !Array.isArray(data.jobs)) return;
    const place = panel.dataset.place;
    const ids = new Set();
    for (const job of data.jobs) {
      if (!Number.isSafeInteger(job?.id) || job.id <= 0 || ids.has(job.id) ||
          !Object.hasOwn(titles, job.prof) || (role && role !== job.prof) ||
          !Array.isArray(job.cities) || typeof job.pay !== "string" ||
          !Number.isInteger(job.date) || job.date > data.updated ||
          Date.now()/1000 - job.date > 14 * day) continue;
      const cities = job.cities.filter(city => typeof city === "string" &&
        (role || (place === "МО" ? city !== "Москва" : place === city)));
      if (!cities.length) continue;
      if (!ids.size) {
        add(panel, "h2", "Свежие вакансии");
        add(panel, "p", "Обновлено " + formatDate.format(data.updated * 1000) +
            " Открой объявление, чтобы проверить условия и связаться с работодателем.");
      }
      const line = add(panel, "p");
      const link = add(line, "a", titles[job.prof] + " · " + cities.join(", ") + " · " + job.pay);
      link.href = "https://t.me/delaidelojob/" + job.id;
      add(line, "small", " · " + formatDate.format(job.date * 1000));
      ids.add(job.id);
      if (ids.size === 5) break;
    }
    panel.hidden = !ids.size;
  }

  function showTrend(data) {
    const trend = data.trends?.[role];
    if (!role || !trend) return;
    const {current, previous, unit} = trend;
    if (![current, previous].every(v => Number.isInteger(v?.median) && v.median > 0 &&
        Number.isInteger(v.n) && v.n > 0)) return;
    const amount = v => v.median.toLocaleString("ru-RU") + " ₽ " + unit + " (ставок: " + v.n + ")";
    add(updatedLabel.parentElement.parentElement, "p", "Медиана по всем уровням опыта за последние " +
      data.days + " дней — " + amount(current) + ", за предыдущие " + data.days +
      " дней — " + amount(previous) + ". Для диапазона берём середину.");
  }

  fetch("https://denisnagoev35-cell.github.io/delaidelojob-data/zp.json")
    .then(response => {
      if (!response.ok) throw new Error("Salary data unavailable");
      return response.json();
    })
    .then(data => {
      const age = Date.now() / 1000 - data.updated;
      if (!Number.isFinite(age) || age < -3600 || age > 7 * day ||
          !Number.isInteger(data.days) || data.days <= 0 || !data.profs) return;

      const reference = data.overall?.[role];
      if (reference && updatedLabel) {
        if (!data.profs[role] && !data.examples?.[role]) {
          const heading = updatedLabel.closest("section")?.querySelector("h2");
          if (heading) heading.textContent = "Ставки по профессии";
        }
        const value = reference.examples?.join(" · ") || (reference.sum + " " + reference.unit);
        add(updatedLabel.parentElement.parentElement, "p",
          (reference.examples ? "Примеры по профессии" : "Диапазон по профессии") +
          " без разбивки по опыту за " + reference.days + " дней — " + value + ".");
      }
      for (const cell of cells) {
        const [profession, experience] = cell.dataset.salary.split(":");
        const entry = data.profs[profession]?.[experience];
        if (typeof entry?.sum !== "string" || typeof entry.unit !== "string") {
          const sample = data.examples?.[profession]?.[experience];
          const general = data.overall?.[profession];
          if (sample?.examples?.length) {
            cell.textContent = "Отдельные ставки · " + sample.examples.join(" · ") + " за " + sample.days + " дн.";
          } else if (role && reference) {
            cell.closest("li").hidden = true;
            cell.closest("li").style.display = "none";
          } else if (general) {
            cell.textContent = "Все уровни опыта · " + (general.examples ?
              "примеры: " + general.examples.join(" · ") : general.sum + " " + general.unit) +
              " · за " + general.days + " дн.";
          } else {
            cell.textContent = unavailable;
          }
          continue;
        }
        cell.textContent = `${entry.sum} ${entry.unit}` +
          (role && Number.isInteger(entry.n) ? " · ставок: " + entry.n : "") +
          (entry.days ? " · за " + entry.days + " дн." : "");
      }
      if (updatedLabel) {
        const date = formatDate.format(new Date(data.updated * 1000));
        updatedLabel.textContent = `Обновлено ${date}`;
        const count = data.counts?.[role];
        if (role && Number.isInteger(count)) {
          updatedLabel.textContent += " Вакансий с указанной ставкой за последние 30 дней по всем уровням опыта без повторов: " + count + ".";
        }
      }
      if (age <= 36 * 3600) showJobs(data);
      if (updatedLabel) showTrend(data);
    })
    .catch(() => { /* Keep the fallback text if the data source is unavailable. */ });
})();
