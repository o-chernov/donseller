// Поля формы точки, обязательные не для каждого типа (data-optional-for-kinds):
// адрес и фото не нужны типу «Без точки, из дома». Скрипт заранее подсказывает:
// - текстовое поле (data-required-for-other-kinds) делает обязательным
//   для остальных типов;
// - полю с фото ставит отметку data-optional — её читает photo-uploader.js;
// - пометку «необязательно» показывает только там, где это так.
// Без JavaScript пометка видна всегда, а правило проверяет сервер
document.querySelectorAll("[data-optional-for-kinds]").forEach((field) => {
  const form = field.closest("form");
  const input = field.querySelector("[data-required-for-other-kinds]");
  const optionalMark = field.querySelector("[data-optional-mark]");
  const optionalKinds = field.dataset.optionalForKinds.split(" ");

  const update = () => {
    const kind = form.querySelector("input[name=kind]:checked");
    // Тип ещё не выбран — поле пока необязательно
    const isOptional = !kind || optionalKinds.includes(kind.value);
    field.toggleAttribute("data-optional", isOptional);
    optionalMark.hidden = !isOptional;
    if (input) {
      input.required = !isOptional;
    }
  };

  form.querySelectorAll("input[name=kind]").forEach((radio) => {
    radio.addEventListener("change", update);
  });
  update();
});
