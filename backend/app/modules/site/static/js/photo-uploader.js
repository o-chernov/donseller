// Поле «Фото» в формах товара и точки: выбрать, снять или перетащить фото,
// загрузить их, переставить, сменить главное, убрать. Разметка и тексты —
// seller_app/templates/photo_field.html, числа — в data-атрибутах поля.
// Порядок плиток в списке и есть порядок фото: id каждого лежит в скрытом
// поле внутри плитки. Правила проверяет сервер
import { uploadsOf } from "./form-uploads.js";
import { PhotoError, compressPhoto, uploadErrorText, uploadPhoto } from "./photo-files.js";
import { enableSorting } from "./photo-sorting.js";

// Снимок для потребителей поля. Источник порядка и готовности — те же плитки,
// чьи id отправятся с формой. Фото с ошибкой и незавершённые загрузки не входят.
export function readyPhotos(field) {
  return Array.from(field.querySelectorAll("[data-photo-list] [data-photo-tile]"))
    .map((tile, index) => {
      const input = tile.querySelector("[data-photo-id]");
      if (input.disabled || !input.value) return null;
      return { id: input.value, number: index + 1, src: tile.querySelector("[data-photo-image]").src };
    })
    .filter(Boolean);
}

const setUpPhotoField = (field) => {
  const form = field.closest("form");
  const list = field.querySelector("[data-photo-list]");
  const addCell = field.querySelector("[data-photo-add]");
  const counter = field.querySelector("[data-photo-count]");
  const errorList = field.querySelector("[data-photo-errors]");
  const tileTemplate = field.querySelector("[data-photo-tile-template]");
  const maxCount = Number(field.dataset.maxCount);
  const minCount = Number(field.dataset.minCount);
  const compression = {
    maxSide: Number(field.dataset.maxSide),
    minShortSide: Number(field.dataset.minShortSide),
  };
  const formUploads = uploadsOf(form);

  // Новые плитки: выбранный файл, сжатое фото и отмена загрузки
  const uploads = new Map();
  // Фото сжимаются и уходят по одному: телефону не хватило бы памяти
  // на несколько сразу, а слабому интернету всё равно
  let queue = Promise.resolve();

  const tiles = () => Array.from(list.querySelectorAll("[data-photo-tile]"));

  const showError = (code, fileName) => {
    const item = document.createElement("li");
    item.className = "form-field__error";
    const text = uploadErrorText(field, code);
    item.textContent = fileName ? `${fileName}: ${text}` : text;
    errorList.append(item);
  };

  const clearErrors = () => errorList.replaceChildren();

  const update = () => {
    const currentTiles = tiles();
    counter.textContent = currentTiles.length;
    field.toggleAttribute("data-full", currentTiles.length >= maxCount);
    currentTiles.forEach((tile, index) => {
      tile.setAttribute("aria-label", `Фото ${index + 1}`);
    });
    field.dispatchEvent(new Event("photoschange"));
  };

  const showProgress = (tile, fraction) => {
    const percent = Math.round(fraction * 100);
    tile.querySelector("[data-photo-progress]").style.setProperty("--progress", `${percent}%`);
    // Отправлено всё — сервер ещё обрабатывает фото
    tile.querySelector("[data-photo-status]").textContent =
      percent < 100 ? `Загрузка ${percent}%` : "Обработка…";
  };

  const removeTile = (tile) => {
    const upload = uploads.get(tile);
    uploads.delete(tile);
    upload?.cancel.abort();
    const image = tile.querySelector("[data-photo-image]");
    if (image.src.startsWith("blob:")) {
      URL.revokeObjectURL(image.src);
    }
    tile.remove();
    update();
  };

  const createTile = (file) => {
    const tile = tileTemplate.content.firstElementChild.cloneNode(true);
    tile.dataset.state = "loading";
    uploads.set(tile, { file, blob: null, cancel: new AbortController() });
    addCell.before(tile);
    return tile;
  };

  // Сжать и отправить фото плитки. Файл не подошёл — плитки не будет, под
  // полем останется объяснение. Не загрузилось — плитка предложит повторить
  const processTile = async (tile) => {
    const upload = uploads.get(tile);
    if (!upload) {
      return;
    }
    try {
      if (!upload.blob) {
        upload.blob = await compressPhoto(upload.file, compression);
        const image = tile.querySelector("[data-photo-image]");
        image.src = URL.createObjectURL(upload.blob);
        image.hidden = false;
      }
      const photo = await uploadPhoto(upload.blob, {
        csrfToken: form.elements.csrf_token.value,
        onProgress: (fraction) => showProgress(tile, fraction),
        signal: upload.cancel.signal,
      });
      const idInput = tile.querySelector("[data-photo-id]");
      idInput.value = photo.id;
      idInput.disabled = false;
      delete tile.dataset.state;
      uploads.delete(tile);
      update();
    } catch (error) {
      // Плитку убрали посреди загрузки — так и задумано
      if (upload.cancel.signal.aborted) {
        return;
      }
      const code = error instanceof PhotoError ? error.code : "";
      showError(code, upload.file.name);
      if (upload.blob) {
        tile.dataset.state = "failed";
      } else {
        removeTile(tile);
      }
    }
  };

  const enqueue = (tile) => {
    tile.dataset.state = "loading";
    showProgress(tile, 0);
    const finish = formUploads.start();
    queue = queue.then(() => processTile(tile)).finally(finish);
  };

  const addFiles = (files) => {
    clearErrors();
    const freeCount = maxCount - tiles().length;
    const accepted = Array.from(files).slice(0, Math.max(0, freeCount));
    if (files.length > accepted.length) {
      showError("CATALOG_TOO_MANY_PHOTOS");
    }
    // Сначала все плитки, потом загрузка: сразу видно, что выбрано
    const newTiles = accepted.map(createTile);
    update();
    newTiles.forEach(enqueue);
  };

  field.addEventListener("change", (event) => {
    if (event.target.matches("[data-photo-input]")) {
      addFiles(event.target.files);
      // Чтобы тот же файл можно было выбрать ещё раз
      event.target.value = "";
    }
  });

  field.addEventListener("click", (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (!tile) {
      return;
    }
    if (event.target.closest("[data-photo-remove]")) {
      clearErrors();
      removeTile(tile);
    } else if (event.target.closest("[data-photo-make-main]")) {
      list.prepend(tile);
      update();
      // Кнопка исчезла — фокус остаётся на плитке, а не теряется
      tile.tabIndex = -1;
      tile.focus({ preventScroll: true });
    } else if (event.target.closest("[data-photo-retry]")) {
      clearErrors();
      enqueue(tile);
    }
  });

  enableSorting(list, { itemSelector: "[data-photo-tile]", onReorder: update });

  // Файлы с компьютера можно бросить в любое место формы: промахнуться мимо
  // плитки легко, и браузер тогда открыл бы файл вместо страницы
  const hasFiles = (event) => event.dataTransfer?.types.includes("Files");
  form.addEventListener("dragover", (event) => {
    if (hasFiles(event)) {
      event.preventDefault();
      field.setAttribute("data-drop-target", "");
    }
  });
  form.addEventListener("dragleave", (event) => {
    if (!form.contains(event.relatedTarget)) {
      field.removeAttribute("data-drop-target");
    }
  });
  form.addEventListener("drop", (event) => {
    if (hasFiles(event)) {
      event.preventDefault();
      field.removeAttribute("data-drop-target");
      addFiles(event.dataTransfer.files);
    }
  });

  // Перед отправкой: незагруженное фото не теряется молча, а про
  // обязательное фото говорим сразу, без запроса к серверу. Необязательны
  // фото у точки «из дома» — отмечает trade-point-kind.js
  form.addEventListener("submit", (event) => {
    const hasFailed = tiles().some((tile) => tile.dataset.state === "failed");
    const isTooFew = tiles().length < minCount && !("optional" in field.dataset);
    if (!hasFailed && !isTooFew) {
      return;
    }
    event.preventDefault();
    clearErrors();
    showError(hasFailed ? "PHOTO_NOT_UPLOADED" : "CATALOG_PHOTOS_REQUIRED");
    field.scrollIntoView({ block: "center" });
  });

  // Кнопки видны только с этого момента: без скрипта они ничего не делают
  field.setAttribute("data-ready", "");
};

document.querySelectorAll("[data-photo-field]").forEach(setUpPhotoField);
