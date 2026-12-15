// Нажатие на миниатюру открывает фото на весь экран вместе с соседними
// из того же набора (разметка — photos/templates/photo_gallery.html). Сам
// просмотр — photo-viewing.js: он загружается при первом открытии.
// Без JavaScript ссылка просто открывает фото.
//
// Слушаем весь документ: toggle-form.js заменяет строки товаров новыми,
// и обработчики на самих ссылках пропали бы вместе со старыми

// Кнопка «Назад» телефона закрывает просмотр, а не уводит со страницы:
// на время просмотра добавляем в историю браузера запись
const openWithHistory = async (photos, startIndex) => {
  const { openPhotoViewer } = await import("./photo-viewing.js");
  let isOpen = true;
  const closeViewer = await openPhotoViewer(photos, startIndex, {
    onClose: () => {
      if (isOpen) {
        // Закрыли крестиком или жестом — убираем свою запись
        isOpen = false;
        window.removeEventListener("popstate", closeByBackButton);
        history.back();
      }
    },
  });
  const closeByBackButton = () => {
    isOpen = false;
    closeViewer();
  };
  history.pushState({ photoViewer: true }, "");
  window.addEventListener("popstate", closeByBackButton, { once: true });
};

document.addEventListener("click", (event) => {
  const link = event.target.closest?.("[data-photo-link]");
  // Открыть в новой вкладке (Ctrl, Shift, средняя кнопка) — как обычно
  if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) {
    return;
  }
  event.preventDefault();
  // Встроенное окно браузера остаётся поверх полноэкранного просмотра.
  link.closest("[popover]")?.hidePopover?.();
  const gallery = link.closest("[data-photo-gallery]") ?? link.parentElement;
  const links = Array.from(gallery.querySelectorAll("[data-photo-link]"));
  const photos = links.map((item) => ({
    url: item.href,
    width: Number(item.dataset.photoWidth),
    height: Number(item.dataset.photoHeight),
    alt: item.dataset.photoAlt,
  }));
  openWithHistory(photos, links.indexOf(link)).catch(() => {
    // Просмотр не загрузился — открываем фото обычной страницей
    location.assign(link.href);
  });
});
