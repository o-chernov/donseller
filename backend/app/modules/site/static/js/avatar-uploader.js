// Аватарка точки: выбрать картинку, поставить в круглую рамку, загрузить.
// Разметка и тексты — seller_app/templates/avatar_field.html. Кадрирование —
// image-cropping.js: он загружается, только когда картинку выбрали
import { uploadsOf } from "./form-uploads.js";
import { PhotoError, compressPhoto, uploadErrorText, uploadPhoto } from "./photo-files.js";

// Окно кадрирования: получает картинку, отдаёт вырезанный квадрат или null,
// если передумали. onShow — вызвать, когда окно появилось
const cropInDialog = async (dialog, picture, { side, onShow }) => {
  const { startCropping } = await import("./image-cropping.js");
  const area = dialog.querySelector("[data-crop-area]");
  const zoom = dialog.querySelector("[data-crop-zoom]");
  const image = new Image();
  image.alt = "Выбранная картинка";
  image.src = URL.createObjectURL(picture);
  area.replaceChildren(image);
  zoom.value = 1;
  // Сначала показать: рамка считается по размеру окна на экране
  dialog.showModal();
  onShow();

  let cropping;
  const handlers = new AbortController();
  const on = (target, type, handler) =>
    target.addEventListener(type, handler, { signal: handlers.signal });
  try {
    return await new Promise((resolve, reject) => {
      on(dialog, "cancel", () => resolve(null));
      on(dialog.querySelector("[data-crop-cancel]"), "click", () => resolve(null));
      on(dialog.querySelector("[data-crop-done]"), "click", () => {
        cropping?.toJpeg().then(resolve, reject);
      });
      on(zoom, "input", () => cropping?.setZoom(Number(zoom.value)));
      startCropping(image, {
        outputSize: side,
        onZoom: (value) => {
          zoom.value = value;
        },
      }).then((started) => {
        cropping = started;
        zoom.max = started.maxZoom;
      }, reject);
    });
  } finally {
    handlers.abort();
    cropping?.stop();
    dialog.close();
    area.replaceChildren();
    URL.revokeObjectURL(image.src);
  }
};

const setUpAvatarField = (field) => {
  const form = field.closest("form");
  const dialog = document.querySelector("[data-crop-dialog]");
  const image = field.querySelector("[data-avatar-image]");
  const idInput = field.querySelector("[data-avatar-id]");
  const status = field.querySelector("[data-avatar-status]");
  const error = field.querySelector("[data-avatar-error]");
  const errorText = field.querySelector("[data-avatar-error-text]");
  const retry = field.querySelector("[data-avatar-retry]");
  const side = Number(field.dataset.side);
  const compression = {
    maxSide: Number(field.dataset.maxSide),
    minShortSide: Number(field.dataset.minShortSide),
  };
  const formUploads = uploadsOf(form);

  // Идущая загрузка и квадрат, который не удалось отправить
  let cancel = null;
  let unsentSquare = null;

  const showImage = (url) => {
    if (image.src.startsWith("blob:")) {
      URL.revokeObjectURL(image.src);
    }
    if (url) {
      image.src = url;
    } else {
      image.removeAttribute("src");
    }
    image.hidden = !url;
    field.toggleAttribute("data-chosen", Boolean(url));
  };

  const showError = (caught) => {
    errorText.textContent = uploadErrorText(
      field,
      caught instanceof PhotoError ? caught.code : "",
    );
    retry.hidden = !unsentSquare;
    error.hidden = false;
  };

  // Прежний id убираем сразу: отправится форма раньше времени — уйдёт
  // без аватарки, а не со старой
  const upload = async (square) => {
    const currentCancel = new AbortController();
    cancel = currentCancel;
    unsentSquare = square;
    idInput.value = "";
    error.hidden = true;
    showImage(URL.createObjectURL(square));
    const finish = formUploads.start();
    try {
      const photo = await uploadPhoto(square, {
        csrfToken: form.elements.csrf_token.value,
        onProgress: (fraction) => {
          status.textContent = `Загрузка ${Math.round(fraction * 100)}%`;
        },
        signal: currentCancel.signal,
      });
      idInput.value = photo.id;
      unsentSquare = null;
    } catch (caught) {
      if (!currentCancel.signal.aborted) {
        showError(caught);
      }
    } finally {
      if (cancel === currentCancel) {
        status.textContent = "";
        cancel = null;
      }
      finish();
    }
  };

  const choose = async (file) => {
    error.hidden = true;
    const clearStatus = () => {
      status.textContent = "";
    };
    try {
      status.textContent = "Открываем картинку…";
      const picture = await compressPhoto(file, compression);
      const square = await cropInDialog(dialog, picture, { side, onShow: clearStatus });
      if (square) {
        cancel?.abort();
        await upload(square);
      }
    } catch (caught) {
      clearStatus();
      unsentSquare = null;
      showError(caught);
    }
  };

  field.querySelector("[data-avatar-input]").addEventListener("change", (event) => {
    const [file] = event.target.files;
    event.target.value = "";
    if (file) {
      choose(file);
    }
  });

  field.querySelector("[data-avatar-remove]").addEventListener("click", () => {
    cancel?.abort();
    unsentSquare = null;
    idInput.value = "";
    error.hidden = true;
    showImage("");
  });

  retry.addEventListener("click", () => upload(unsentSquare));

  // Неотправленная аватарка не теряется молча
  form.addEventListener("submit", (event) => {
    if (unsentSquare && !cancel) {
      event.preventDefault();
      field.scrollIntoView({ block: "center" });
    }
  });

  field.setAttribute("data-ready", "");
};

document.querySelectorAll("[data-avatar-field]").forEach(setUpAvatarField);
