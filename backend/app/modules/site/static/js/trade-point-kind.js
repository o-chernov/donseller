// Адрес в форме точки обязателен, кроме типа «Без точки, из дома».
// Скрипт заранее подсказывает: делает поле обязательным для магазина
// и рынка и показывает пометку «необязательно» только для «из дома».
// Без JavaScript пометка видна всегда, а правило проверяет сервер
document.querySelectorAll("[data-address-field]").forEach((field) => {
  const form = field.closest("form");
  const input = field.querySelector("input");
  const optionalMark = field.querySelector("[data-address-optional]");
  const optionalKinds = (field.dataset.optionalForKinds || "").split(" ");

  const update = () => {
    const kind = form.querySelector("input[name=kind]:checked");
    // Тип ещё не выбран — поле пока необязательно
    const optional = !kind || optionalKinds.includes(kind.value);
    input.required = !optional;
    optionalMark.hidden = !optional;
  };

  form.querySelectorAll("input[name=kind]").forEach((radio) => {
    radio.addEventListener("change", update);
  });
  update();
});
