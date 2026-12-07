// Подключить файл стилей, когда он понадобился. Библиотеки кадрирования
// и просмотра нужны не каждому, кто открыл страницу: их скрипты и стили
// загружаются при первом открытии. Второй раз тот же файл не подключается
const loadedStylesheets = new Map();

export const loadStylesheet = (url) => {
  const address = String(url);
  if (!loadedStylesheets.has(address)) {
    loadedStylesheets.set(
      address,
      new Promise((resolve) => {
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = address;
        // Без стилей окно выглядит хуже, но работает — поэтому и после ошибки
        // продолжаем
        link.addEventListener("load", resolve);
        link.addEventListener("error", resolve);
        document.head.append(link);
      }),
    );
  }
  return loadedStylesheets.get(address);
};
