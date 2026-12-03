// Фильтр товаров: выбор в списке сразу применяет фильтр.
// Поиск по названию — по Enter или кнопкой «Найти».
// Без JavaScript фильтр применяет кнопка «Найти»
document.querySelectorAll("form[data-auto-submit]").forEach((form) => {
  form.querySelectorAll("select").forEach((select) => {
    select.addEventListener("change", () => form.requestSubmit());
  });
});
