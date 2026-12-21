"use strict";
const form = document.querySelector("form[data-course]");
form.addEventListener("submit", (event) => {
  event.preventDefault();
  const school = form.querySelector("#name").value.trim();
  const date = form.querySelector("#date").value.trim();
  if (!school) return;
  const message = [
    "Здравствуйте! Хочу обсудить сотрудничество с «Делай Дело JOB».",
    "Наша школа — " + school + ". Мы обучаем " + form.dataset.course + ".",
    date && "Ближайший выпуск — " + date + ".",
    "Как получить ссылку и QR-код для выпускников?"
  ].filter(Boolean).join("\n");
  const url = new URL("https://t.me/de1aide1o");
  // Telegram may display form-encoded spaces as literal plus signs.
  url.search = "?text=" + encodeURIComponent(message);
  window.location.assign(url.href);
});
