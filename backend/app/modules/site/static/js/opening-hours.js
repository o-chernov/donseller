// Время работы в форме точки: «выходной» выключает поля времени этого дня.
// Без JavaScript поля работают как обычно. Выключенные поля браузер
// не отправляет — у выходного дня время не нужно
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
});
