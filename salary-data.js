(() => {
  const cells = [...document.querySelectorAll("[data-salary]")];
  if (!cells.length) return;

  const updatedLabel = document.querySelector("[data-salary-updated]");
  const day = 86400;
  const unavailable = "Пока недостаточно данных для оценки";
  const formatDate = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "long", year: "numeric", timeZone: "Europe/Moscow",
  });

  fetch("https://denisnagoev35-cell.github.io/delaidelojob-data/zp.json")
    .then(response => {
      if (!response.ok) throw new Error("Salary data unavailable");
      return response.json();
    })
    .then(data => {
      const age = Date.now() / 1000 - data.updated;
      if (!Number.isFinite(age) || age < -3600 || age > 7 * day ||
          !Number.isInteger(data.days) || data.days <= 0 || !data.profs) return;

      let rendered = 0;
      for (const cell of cells) {
        const [profession, experience] = cell.dataset.salary.split(":");
        const entry = data.profs[profession]?.[experience];
        if (typeof entry?.sum !== "string" || typeof entry.unit !== "string") {
          cell.textContent = unavailable;
          continue;
        }
        cell.textContent = `${entry.sum} ${entry.unit}`;
        rendered++;
      }
      if (rendered && updatedLabel) {
        const date = formatDate.format(new Date(data.updated * 1000));
        updatedLabel.textContent = `Период выборки: ${data.days} дн. Обновлено ${date}.`;
      }
    })
    .catch(() => { /* Keep the fallback text if the data source is unavailable. */ });
})();
