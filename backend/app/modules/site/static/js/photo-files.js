// Фото до отправки и отправка на сервер: открыть выбранный файл, сжать его
// до JPEG и передать в POST /api/photos. О плитках и формах модуль не знает:
// им пользуются и поле «Фото», и аватарка

const UPLOAD_PATH = "/api/photos";
const JPEG_QUALITY = 0.9;
// Связь оборвалась или сервер занят — пробуем ещё через секунду и через три
const RETRY_DELAYS_MS = [1000, 3000];
const UPLOAD_TIMEOUT_MS = 2 * 60 * 1000;

export const TEMPORARILY_UNAVAILABLE = "PHOTOS_TEMPORARILY_UNAVAILABLE";

// Ошибка с кодом, как у API. Текст по коду берёт страница
export class PhotoError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

// Открыть файл как картинку. Формат — любой, который понимает браузер;
// снятое боком он поворачивает сам
const openImage = async (file) => {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image;
  } catch {
    throw new PhotoError("PHOTOS_FILE_UNREADABLE");
  } finally {
    URL.revokeObjectURL(url);
  }
};

// Сжать фото: вписать в maxSide и сохранить в JPEG. Было 5–10 МБ, станет около
// 0,5 МБ. Заодно из файла пропадают координаты съёмки. Прозрачный фон
// становится белым: в JPEG прозрачности нет, без этого он стал бы чёрным.
// minShortSide — сколько точек нужно по короткой стороне после сжатия
export const compressPhoto = async (file, { maxSide, minShortSide }) => {
  const image = await openImage(file);
  const scale = Math.min(1, maxSide / Math.max(image.naturalWidth, image.naturalHeight));
  const width = Math.round(image.naturalWidth * scale);
  const height = Math.round(image.naturalHeight * scale);
  if (Math.min(width, height) < minShortSide) {
    throw new PhotoError("PHOTOS_TOO_SMALL");
  }

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  context.fillStyle = "#ffffff";
  context.fillRect(0, 0, width, height);
  context.imageSmoothingQuality = "high";
  context.drawImage(image, 0, 0, width, height);

  const blob = await new Promise((resolve) => {
    canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY);
  });
  // Сразу отдать память холста: айфон держит его, пока не соберёт мусор,
  // и на пятом фото памяти может не хватить
  canvas.width = 0;
  canvas.height = 0;
  // Если браузер не умеет JPEG, он молча отдаёт PNG, а сервер его не примет
  if (!blob || blob.type !== "image/jpeg") {
    throw new PhotoError("PHOTOS_FILE_UNREADABLE");
  }
  return blob;
};

// Один запрос. XMLHttpRequest, а не fetch: у fetch нет прогресса отправки
const sendPhoto = (blob, { csrfToken, onProgress, signal }) =>
  new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const fail = (code) => reject(new PhotoError(code));
    request.open("POST", UPLOAD_PATH);
    request.setRequestHeader("X-CSRF-Token", csrfToken);
    request.responseType = "json";
    request.timeout = UPLOAD_TIMEOUT_MS;
    request.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        onProgress(event.loaded / event.total);
      }
    });
    request.addEventListener("load", () => {
      // Успех — только 201 с id. Ответ без нашего кода — не от приложения,
      // а от сервера перед ним: значит, приложение недоступно
      if (request.status === 201 && request.response?.id) {
        resolve(request.response);
      } else if (request.response?.error?.code) {
        fail(request.response.error.code);
      } else {
        fail(request.status >= 500 ? TEMPORARILY_UNAVAILABLE : "");
      }
    });
    request.addEventListener("error", () => fail(TEMPORARILY_UNAVAILABLE));
    request.addEventListener("timeout", () => fail(TEMPORARILY_UNAVAILABLE));
    request.addEventListener("abort", () => reject(signal.reason));
    signal.addEventListener("abort", () => request.abort(), { once: true });

    const form = new FormData();
    form.append("file", blob, "photo.jpg");
    request.send(form);
  });

const wait = (milliseconds, signal) =>
  new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, milliseconds);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason);
      },
      { once: true },
    );
  });

// Отправить фото. onProgress получает долю от 0 до 1, signal отменяет
// отправку. В ответ — фото с сервера: id и адреса копий
export const uploadPhoto = async (blob, { csrfToken, onProgress, signal }) => {
  for (const delay of [...RETRY_DELAYS_MS, null]) {
    signal.throwIfAborted();
    try {
      return await sendPhoto(blob, { csrfToken, onProgress, signal });
    } catch (error) {
      if (error.code !== TEMPORARILY_UNAVAILABLE || delay === null) {
        throw error;
      }
      onProgress(0);
      await wait(delay, signal);
    }
  }
  throw new PhotoError(TEMPORARILY_UNAVAILABLE);
};

// Текст ошибки по коду: тексты лежат на странице рядом с полем
export const uploadErrorText = (field, code) => {
  const texts = field.querySelector("[data-upload-error-texts]").content;
  const find = (key) => texts.querySelector(`[data-code="${CSS.escape(key)}"]`);
  return (find(code) ?? find("")).textContent;
};
