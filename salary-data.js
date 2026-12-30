(() => {
  const cells = [...document.querySelectorAll("[data-salary]")];
  const city = document.querySelector("[data-city-board]");
  if (!cells.length && !city) return;

  const updatedLabel = document.querySelector("[data-salary-updated]");
  const day = 86400;
  const formatDate = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "long", year: "numeric", timeZone: "Europe/Moscow",
  });

  const panel = document.querySelector("[data-jobs]");
  const role = panel?.dataset.role;
  const titles = {barista:"Бариста", cook:"Повар", waiter:"Официант", bar:"Бармен",
                  hostess:"Хостес", staff:"Хозперсонал", kalyan:"Кальянщик"};
  const labels = {admin_cashier:"Администратор-кассир",admin:"Администратор",bar_waiter:"Бармен-официант",
                  room_attendant:"Горничная",hot_cook:"Повар горячего цеха",runner:"Раннер",senior_barista:"Старший бариста"};
  const labelFor = job => typeof job.label==="string" && Object.hasOwn(labels,job.label) ? labels[job.label] : titles[job.prof];
  function add(parent, tag, text) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  function showJobs(data) {
    if (!panel || !Array.isArray(data.jobs)) return;
    const place = panel.dataset.place;
    const ids = new Map();
    for (const job of data.jobs) {
      if (!Number.isSafeInteger(job?.id) || job.id <= 0 || typeof job.prof !== "string" ||
          !Object.hasOwn(titles, job.prof) || (role && role !== job.prof) ||
          !Array.isArray(job.cities) || typeof job.pay !== "string" ||
          !Number.isInteger(job.date) || job.date > data.updated ||
          Date.now()/1000 - job.date >= 14 * day) continue;
      const cities = job.cities.filter(city => typeof city === "string" &&
        (role || (place === "МО" ? city !== "Москва" : place === city)));
      if (!cities.length) continue;
      if (!ids.size) {
        add(panel, "h2", "Свежие вакансии");
        add(panel, "p", "Обновлено " + formatDate.format(data.updated * 1000) +
            " Открой объявление, чтобы проверить условия и связаться с работодателем.");
      }
      if (!ids.has(job.id)) {
        if (ids.size >= 5) continue;
        const line = add(panel, "p");
        const link = add(line, "a");
        link.href = "https://t.me/delaidelojob/" + job.id;
        add(line, "small", " · " + formatDate.format(job.date * 1000));
        ids.set(job.id, {link, rows: new Set()});
      }
      const {link, rows} = ids.get(job.id);
      rows.add(labelFor(job) + " · " + cities.join(", ") + " · " + job.pay);
      link.textContent = [...rows].join(" / ");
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

  const source = "https://denisnagoev35-cell.github.io/delaidelojob-data/zp.json";
  function refresh(){
    const url = city ? source + "?minute=" + Math.floor(Date.now()/60000) : source;
    return fetch(url)
    .then(response => {
      if (!response.ok) throw new Error("Salary data unavailable");
      return response.json();
    })
    .then(data => {
      const age = Date.now() / 1000 - data.updated;
      if (!Number.isFinite(age) || age < -3600 || age > 7 * day ||
          !Number.isInteger(data.days) || data.days <= 0 || !data.profs) return;

      if (city) document.dispatchEvent(new CustomEvent("job:feed", {detail:data}));
      if (!data.rates_updated) {
        if (age <= 36 * 3600) showJobs(data);
        return;
      }
      for (const cell of cells) {
        const [profession, experience] = cell.dataset.salary.split(":");
        const entry = data.profs[profession]?.[experience];
        if (entry?.sum && entry.unit) cell.textContent = entry.sum + " " + entry.unit;
      }
      if (updatedLabel) {
        const date = formatDate.format(new Date(data.rates_updated * 1000));
        updatedLabel.textContent = `Ставки на ${date}`;
        const count = data.counts?.[role];
        if (role && Number.isInteger(count)) {
          updatedLabel.textContent += " Вакансий с указанной ставкой за последние 30 дней по всем уровням опыта без повторов: " + count + ".";
        }
      }
      if (age <= 36 * 3600) showJobs(data);
      if (updatedLabel) showTrend(data);
    })
    .catch(() => { /* Keep the fallback text if the data source is unavailable. */ });
  }
  refresh();
  if(city){
    const refreshVisible = () => { if(!document.hidden) refresh(); };
    setInterval(refreshVisible, 60000);
    document.addEventListener("visibilitychange", refreshVisible);
  }
})();
