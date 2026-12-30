// Без JavaScript обе группы доступны, совместимость всегда проверяет сервер.
const form = document.querySelector("[data-opinion-settings]");
if (form) {
  const { provider, model } = form.elements;
  function showModels() {
    const current = model.value;
    for (const option of model.options) {
      option.hidden = option.disabled = option.dataset.provider !== provider.value;
    }
    const available = Array.from(model.options).filter(option => !option.disabled);
    model.value = available.find(option => option.value === current)?.value || available[0].value;
  }
  provider.addEventListener("change", showModels);
  showModels();
}
