// Кадрирование картинки квадратом. Прокладка к библиотеке Cropper.js: больше
// о ней не знает ни один файл. Сменить библиотеку — переписать startCropping
import "../vendor/cropperjs-1.7.0/cropper.min.js";

import { loadStylesheet } from "./stylesheet-loading.js";

const { Cropper } = globalThis;

const STYLESHEETS = [
  new URL("../vendor/cropperjs-1.7.0/cropper.min.css", import.meta.url),
  new URL("../css/photo-libraries.css", import.meta.url),
];

// Насколько можно приблизить картинку от самого общего плана
const MAX_ZOOM = 4;
const JPEG_QUALITY = 0.92;

// Начать кадрирование. image — <img> с картинкой внутри квадратного блока:
// рамка занимает весь блок и стоит на месте, а картинку под ней двигают
// и приближают — мышью, колесом, двумя пальцами. Пустых краёв в кадре
// не бывает.
//   outputSize — сторона готового квадрата в точках;
//   onZoom — вызвать с новым приближением (от 1 до maxZoom), когда его
//   изменили колесом или пальцами.
// В ответ — управление кадром; stop() нужно вызвать, закончив
export const startCropping = async (image, { outputSize, onZoom }) => {
  await Promise.all(STYLESHEETS.map(loadStylesheet));

  // Какому увеличению картинки соответствует приближение 1
  let baseRatio = 0;
  const cropper = await new Promise((resolve, reject) => {
    new Cropper(image, {
      aspectRatio: 1,
      autoCropArea: 1,
      // Картинка всегда закрывает весь блок
      viewMode: 3,
      dragMode: "move",
      toggleDragModeOnDblclick: false,
      cropBoxMovable: false,
      cropBoxResizable: false,
      // Картинку уже повернул и пережал photo-files.js
      checkOrientation: false,
      guides: false,
      center: false,
      highlight: false,
      background: false,
      zoom(event) {
        if (!baseRatio) {
          return;
        }
        const zoom = event.detail.ratio / baseRatio;
        if (zoom > MAX_ZOOM * 1.001) {
          event.preventDefault();
          return;
        }
        onZoom(Math.max(1, zoom));
      },
      ready() {
        resolve(this.cropper);
      },
      error: reject,
    });
  });
  const canvas = cropper.getCanvasData();
  baseRatio = canvas.width / canvas.naturalWidth;

  return {
    maxZoom: MAX_ZOOM,
    setZoom(zoom) {
      cropper.zoomTo(baseRatio * zoom);
    },
    toJpeg() {
      return new Promise((resolve, reject) => {
        const square = cropper.getCroppedCanvas({
          width: outputSize,
          height: outputSize,
          fillColor: "#ffffff",
          imageSmoothingQuality: "high",
        });
        square.toBlob(
          (blob) => (blob ? resolve(blob) : reject(new Error("кадр не получился"))),
          "image/jpeg",
          JPEG_QUALITY,
        );
      });
    },
    stop() {
      cropper.destroy();
    },
  };
};
