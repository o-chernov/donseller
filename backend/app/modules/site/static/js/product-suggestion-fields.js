// Единственные поля, которые меняет помощник. У категории показываем название
// из списка формы, а в поле записываем id существующего варианта.
const fields = {
  name: "Название",
  category_id: "Категория",
  description: "Описание",
};

function proposedValue(input, value) {
  if (typeof value !== "string" || !value.trim()) return null;
  if (input instanceof HTMLSelectElement) {
    const option = Array.from(input.options).find((item) => item.value === value && !item.disabled);
    return option ? { value, text: option.textContent } : null;
  }
  return { value, text: value };
}

/** Одна форма. Непринятые варианты и история вставок хранятся отдельно. */
export class ProductSuggestionFields {
  constructor(form, onChange = () => {}) {
    this.onChange = onChange;
    this.listeners = new AbortController();
    this.entries = new Map();
    this.fill = 0;
    for (const key of Object.keys(fields)) {
      const input = form.elements.namedItem(key);
      const entry = {
        input, revision: 0, applied: null, label: null, offer: null,
        description: input.getAttribute("aria-describedby"),
      };
      this.entries.set(key, entry);
      // У текстового поля отложенное change при потере фокуса не должно снимать метку ИИ.
      const event = input instanceof HTMLSelectElement ? "change" : "input";
      input.addEventListener(event, () => {
        entry.revision++;
        if (entry.applied) {
          entry.applied = null;
          this.updateLabel(entry);
          this.onChange();
        }
      }, { signal: this.listeners.signal });
    }
  }

  get canUndo() {
    return Array.from(this.entries.values()).some((entry) => entry.applied);
  }

  /** Версии пустых полей при запуске. Ввод с последующим стиранием тоже считается правкой. */
  emptyFields() {
    const empty = new Map();
    for (const [key, entry] of this.entries) {
      if (!entry.input.value) empty.set(key, entry.revision);
    }
    return empty;
  }

  apply(suggestion, empty) {
    this.discardOffers();
    this.fill++;
    const missing = [];
    let alternatives = false;
    let inserted = false;
    for (const [key, entry] of this.entries) {
      const input = entry.input;
      const proposal = proposedValue(input, suggestion[key]);
      if (!proposal) {
        if (!input.value.trim()) missing.push(fields[key].toLowerCase());
      } else if (input.value !== proposal.value) {
        if (empty.get(key) === entry.revision && !input.value) {
          this.replace(entry, proposal);
          inserted = true;
        } else {
          this.offer(key, entry, proposal);
          alternatives = true;
        }
      }
    }
    const message = [inserted || alternatives
      ? "Проверьте подсказки ИИ."
      : "Подсказки совпадают с заполненными полями. Проверьте карточку."];
    if (alternatives) message.push("Варианты замены показаны под полями.");
    if (missing.length) message.push("Заполните вручную — " + missing.join(", ") + ".");
    return message.join(" ");
  }

  /** Показ варианта ещё не меняет ни значение поля, ни предыдущую вставку. */
  offer(key, entry, proposal) {
    const note = document.createElement("div");
    note.className = "suggested-field__option";
    note.id = entry.input.id + "-alternative";
    const text = document.createElement("p");
    text.textContent = "Вариант ИИ — " + proposal.text;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button-link";
    button.textContent = "Заменить";
    button.setAttribute("aria-label", "Заменить поле «" + fields[key] + "»");
    button.addEventListener("click", () => {
      this.replace(entry, proposal);
      entry.input.focus({ preventScroll: true });
    });
    note.append(text, button);
    entry.offer = note;
    (entry.label || entry.input).after(note);
    this.describe(entry);
  }

  /** Запоминаем правку продавца на момент замены, даже если она сделана после ответа. */
  replace(entry, proposal) {
    const before = entry.input.value;
    entry.applied = {
      fill: this.fill, before, value: proposal.value,
      previous: entry.applied?.value === before ? entry.applied : null,
    };
    entry.revision++;
    entry.input.value = proposal.value;
    entry.offer?.remove();
    entry.offer = null;
    this.updateLabel(entry);
    this.onChange();
  }

  /** Сохраняем ссылки на подсказки и ошибки обычной формы для экранного диктора. */
  describe(entry) {
    const ids = [entry.description, entry.label?.id, entry.offer?.id].filter(Boolean);
    if (ids.length) entry.input.setAttribute("aria-describedby", ids.join(" "));
    else entry.input.removeAttribute("aria-describedby");
  }

  updateLabel(entry) {
    entry.input.classList.toggle("suggested-field", Boolean(entry.applied));
    if (!entry.applied) {
      entry.label?.remove();
      entry.label = null;
    } else if (!entry.label) {
      const label = document.createElement("span");
      label.id = entry.input.id + "-suggestion";
      label.className = "suggested-field__label";
      label.textContent = "Предложено ИИ";
      entry.input.after(label);
      entry.label = label;
    }
    this.describe(entry);
  }

  discardOffers() {
    for (const entry of this.entries.values()) {
      if (!entry.offer) continue;
      entry.offer.remove();
      entry.offer = null;
      this.describe(entry);
    }
  }

  /** Отменить только последнее фактически применённое заполнение, сохранив ручные правки. */
  undo() {
    this.discardOffers();
    const last = Math.max(...Array.from(this.entries.values(), entry => entry.applied?.fill || 0));
    for (const entry of this.entries.values()) {
      const { input, applied } = entry;
      if (!applied || applied.fill !== last) continue;
      entry.applied = null;
      if (input.value === applied.value) {
        input.value = applied.before;
        entry.applied = applied.previous;
      }
      entry.revision++;
      this.updateLabel(entry);
    }
  }

  dispose() {
    this.listeners.abort();
    this.discardOffers();
    for (const entry of this.entries.values()) {
      entry.applied = null;
      this.updateLabel(entry);
    }
  }
}
