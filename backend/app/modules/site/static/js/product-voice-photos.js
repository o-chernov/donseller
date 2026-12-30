import { readyPhotos } from "./photo-uploader.js";
import { renderChoices, samePhotoIds } from "./product-suggestion-photos.js";

export function attachmentCount(ids) {
  return ids.length ? ids.length + " фото" : "Без фото";
}

/**
 * Вложения диктовки выбирают явно. Перестановка галереи определяет порядок,
 * появление новых снимков никогда не дополняет выбор. Уменьшение ненулевого
 * предела требует решения продавца, пока лишние отметки не сняты.
 */
export function bindVoicePhotos(panel, limit, changed, signal) {
  const field = panel.closest("form").querySelector("[data-photo-field]");
  const group = panel.querySelector("[data-voice-attachments]");
  const choices = group.querySelector("[data-voice-choices]");
  const clear = group.querySelector("[data-voice-clear]");
  const summary = group.querySelector("[data-voice-selection]");
  const hint = group.querySelector("[data-voice-selection-hint]");
  const count = panel.querySelector("[data-voice-count]");
  let selected = [];

  function update(ids = selected) {
    const photos = limit ? readyPhotos(field) : [];
    const previous = selected;
    selected = photos.map(photo => photo.id).filter(id => ids.includes(id));
    group.hidden = !photos.length;
    clear.setAttribute("aria-pressed", String(!selected.length));
    count.textContent = attachmentCount(selected);
    summary.textContent = "К записи · до " + limit + " фото";
    hint.hidden = selected.length <= limit;
    hint.textContent = hint.hidden ? "" : "Снимите лишние отметки или выберите «Без фото».";
    renderChoices(choices, photos, selected, limit);
    if (!samePhotoIds(selected, previous)) changed();
  }

  choices.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const id = button.dataset.id;
    if (selected.includes(id)) update(selected.filter(item => item !== id));
    else if (limit === 1) update([id]);
    else if (selected.length < limit) update([...selected, id]);
  }, { signal });
  clear.addEventListener("click", () => update([]), { signal });
  field.addEventListener("photoschange", () => update(), { signal });
  update();

  return {
    get ids() { return selected; },
    get overLimit() { return selected.length > limit; },
    clear() { update([]); },
    setLimit(maximum) {
      if (maximum === limit) return;
      limit = maximum;
      update();
    },
  };
}
