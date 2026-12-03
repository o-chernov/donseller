// Быстрые действия в строке товара («есть / нет», «скрыть / показать»)
// без перезагрузки страницы. Форма уходит в фоне, сервер отвечает так же,
// как обычной отправке: редиректом на страницу точки. fetch идёт за
// редиректом и получает свежую страницу — из неё берём новую строку товара
// и ставим вместо старой. Состояние строки всегда приходит с сервера.
//
// Успех — только если редирект привёл на страницу этой же точки
// (data-success-path). Редирект на вход (сессия истекла) или на страницу
// блокировки тоже редирект — тогда, как и при любой ошибке, форма
// отправляется обычным способом, и браузер покажет нужную страницу.
// Без JavaScript формы работают как обычно.
//
// Слушаем отправку на всём документе: у строки, вставленной вместо старой,
// формы новые, и отдельные обработчики на них вешать не нужно
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.matches("[data-toggle-form]")) {
    return;
  }
  event.preventDefault();

  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
    });
    const landedOn = new URL(response.url).pathname;
    if (!response.ok || landedOn !== form.dataset.successPath) {
      form.submit();
      return;
    }

    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const rowId = form.dataset.toggleForm;
    const currentRow = document.getElementById(rowId);
    const freshRow = page.getElementById(rowId);
    if (!currentRow) {
      return;
    }
    // Строки нет в свежей странице — товар больше не подходит под фильтр
    if (freshRow) {
      currentRow.replaceWith(document.importNode(freshRow, true));
    } else {
      currentRow.remove();
    }
  } catch {
    form.submit();
  } finally {
    button.disabled = false;
  }
});
