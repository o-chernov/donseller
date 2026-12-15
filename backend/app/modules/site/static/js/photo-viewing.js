// Просмотр фото на весь экран с увеличением. Прокладка к библиотеке
// PhotoSwipe: больше о ней не знает ни один файл. Сменить библиотеку —
// переписать openPhotoViewer
import PhotoSwipe from "../vendor/photoswipe-5.4.4/photoswipe.esm.min.js";

import { loadStylesheet } from "./stylesheet-loading.js";

const STYLESHEETS = [
  new URL("../vendor/photoswipe-5.4.4/photoswipe.css", import.meta.url),
  new URL("../css/photo-libraries.css", import.meta.url),
];

// Открыть фото, начиная с startIndex. Фото — {url, width, height, alt}.
//   onClose — вызвать, когда просмотр закрыли.
// В ответ — функция, которая закрывает просмотр
export const openPhotoViewer = async (photos, startIndex, { onClose }) => {
  await Promise.all(STYLESHEETS.map(loadStylesheet));
  const viewer = new PhotoSwipe({
    dataSource: photos.map(({ url, width, height, alt }) => ({ src: url, width, height, alt })),
    index: startIndex,
    loop: false,
    bgOpacity: 0.92,
    showHideAnimationType: "fade",
    wheelToZoom: true,
    // Разглядеть мелкое: до трёх исходных размеров
    maxZoomLevel: 3,
    closeTitle: "Закрыть",
    zoomTitle: "Увеличить",
    arrowPrevTitle: "Предыдущее фото",
    arrowNextTitle: "Следующее фото",
    indexIndicatorSep: " из ",
    errorMsg: "Фото не открылось",
  });
  viewer.on("close", onClose);
  viewer.init();
  const close = () => viewer.close();
  return () => {
    // Во время открытия библиотека игнорирует close(). Сохраняем нажатие
    // «Назад» и закрываем просмотр сразу после завершения анимации.
    if (viewer.opener.isOpening) {
      viewer.on("openingAnimationEnd", () => queueMicrotask(close));
    } else {
      close();
    }
  };
};
