// Время работы в форме точки: «выходной» выключает поля времени этого дня,
// кнопка «Как в понедельник» копирует понедельник на вторник–пятницу.
// Без JavaScript поля работают как обычно, а кнопки не видно (hidden).
// Выключенные поля браузер не отправляет — у выходного дня время не нужно
document.querySelectorAll("[data-opening-hours]").forEach((grid) => {
  const days = Array.from(grid.querySelectorAll("[data-day]"));

  const setClosed = (day, closed) => {
    day.querySelector("[data-day-closed]").checked = closed;
    day.querySelectorAll("input[type=time]").forEach((input) => {
      input.disabled = closed;
    });
  };

  days.forEach((day) => {
    const closed = day.querySelector("[data-day-closed]");
    setClosed(day, closed.checked);
    closed.addEventListener("change", () => setClosed(day, closed.checked));
  });

  const copyButton = grid.parentElement.querySelector("[data-copy-monday]");
  if (!copyButton || days.length !== 7) {
    return;
  }
  copyButton.hidden = false;
  copyButton.addEventListener("click", () => {
    const monday = days[0];
    const opens = monday.querySelector("[data-day-opens]").value;
    const closes = monday.querySelector("[data-day-closes]").value;
    const closed = monday.querySelector("[data-day-closed]").checked;
    // Вторник–пятница
    days.slice(1, 5).forEach((day) => {
      day.querySelector("[data-day-opens]").value = opens;
      day.querySelector("[data-day-closes]").value = closes;
      setClosed(day, closed);
    });
  });
});
