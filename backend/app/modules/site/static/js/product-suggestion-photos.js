import { readyPhotos } from "./photo-uploader.js";

// Общий вид миниатюр. Состояние выбора и предел у каждого способа свои.
export function renderChoices(choices, photos, selected, limit) {
  const focused = choices.contains(document.activeElement) ? document.activeElement.dataset.id : null;
  choices.replaceChildren();
  for (const photo of photos) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.id = photo.id;
    const pressed = selected.includes(photo.id);
    button.setAttribute("aria-label", "Фото " + photo.number);
    button.setAttribute("aria-pressed", String(pressed));
    button.disabled = (limit > 1 || selected.length > limit) && selected.length >= limit && !pressed;
    const image = document.createElement("img");
    image.src = photo.src;
    image.alt = "";
    button.append(image);
    choices.append(button);
  }
  if (focused) {
    // При снижении лимита снятая отметка может сразу стать недоступной.
    // Оставляем клавиатурный фокус в списке на доступном снимке.
    const current = Array.from(choices.children).find((item) => item.dataset.id === focused && !item.disabled);
    (current || choices.querySelector("button:enabled"))?.focus({ preventScroll: true });
  }
}

export function samePhotoIds(left, right) {
  return left.length === right.length && left.every((id, i) => right[i] === id);
}

// Пока продавец не задал набор, берём первые готовые ракурсы. После выбора
// порядок по-прежнему задаёт галерея, новые загрузки сами в набор не попадают.
export function bindSuggestionPhotos(form, block, selectionChanged, signal) {
  const field = form.querySelector("[data-photo-field]");
  const choose = block.querySelector("[data-choose-photos]");
  const choices = block.querySelector("[data-choices]");
  const summary = block.querySelector("[data-selection]");
  const hint = block.querySelector("[data-selection-hint]");
  let limit = Number(block.dataset.limit);
  let explicit = null;
  let selected = [];
  let expanded = false;

  function update() {
    const photos = readyPhotos(field);
    const previous = selected;
    const ids = photos.map((photo) => photo.id);
    if (explicit && !explicit.some((id) => ids.includes(id))) {
      // Снятые вручную отметки оставляем пустыми. Если последний выбранный
      // снимок убрали из галереи, возвращаемся к выбору по умолчанию.
      if (explicit.length || photos.length < 2) explicit = null;
    }
    selected = explicit ? ids.filter((id) => explicit.includes(id)) : ids.slice(0, limit);
    const over = selected.length > limit;
    choose.hidden = photos.length < 2 || !limit;
    if (choose.hidden) expanded = false;
    if (!limit) summary.textContent = "Заполнение по фото недоступно";
    else if (!photos.length) summary.textContent = "Добавьте фото товара";
    else if (photos.length === 1) summary.textContent = "Для ИИ выбрано 1 фото";
    else {
      const numbers = photos.filter((photo) => selected.includes(photo.id)).map((photo) => photo.number);
      summary.textContent = `Для ИИ выбрано ${selected.length} из ${photos.length}`
        + (selected.length && selected.length < photos.length ? " · №" + numbers.join(", ") : "");
    }
    choose.setAttribute("aria-expanded", String(expanded));
    choose.textContent = expanded ? "Готово" : "Выбрать фото";
    hint.hidden = choose.hidden || (!expanded && !over && selected.length > 0);
    if (limit === 1) hint.textContent = "Выберите один снимок для ИИ.";
    else if (!selected.length) hint.textContent = "Выберите хотя бы одно фото.";
    else if (over) hint.textContent = `Снимите лишние отметки. Сейчас можно выбрать до ${limit} фото.`;
    else if (selected.length === limit && photos.length > limit) {
      hint.textContent = `Лимит — ${limit} фото. Чтобы выбрать другой снимок, снимите одну отметку.`;
    } else hint.textContent = `Отметьте от 1 до ${limit} фото одного товара.`;
    choices.hidden = !expanded;
    if (expanded) renderChoices(choices, photos, selected, limit);
    else choices.replaceChildren();
    if (!samePhotoIds(selected, previous)) {
      selectionChanged(selected);
    }
  }

  choose.addEventListener("click", () => {
    expanded = !expanded;
    update();
  }, { signal });
  choices.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const id = button.dataset.id;
    if (limit === 1) {
      expanded = false;
      explicit = [id];
    } else if (selected.includes(id)) {
      explicit = selected.filter((item) => item !== id);
    } else {
      explicit = [...selected, id];
    }
    update();
    if (!expanded) choose.focus({ preventScroll: true });
  }, { signal });
  field.addEventListener("photoschange", update, { signal });
  update();

  // Изменение доступа не даёт разрешения молча обрезать или дополнить набор.
  return function setLimit(maximum) {
    if (maximum === limit) return;
    limit = maximum;
    if (selected.length) explicit = selected;
    if (selected.length > limit) expanded = true;
    update();
  };
}
