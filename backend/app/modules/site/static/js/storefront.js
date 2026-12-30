// Обычные ссылки и формы работают без скриптов.
for (const link of document.querySelectorAll("[data-share-url]")) {
  link.addEventListener("click", async (event) => {
    event.preventDefault();
    const url = link.dataset.shareUrl;
    try {
      if (navigator.share && !link.hasAttribute("data-copy-only")) {
        await navigator.share({ url });
        return;
      }
      await navigator.clipboard.writeText(url);
      link.textContent = "Скопировано";
    } catch (error) {
      if (error.name !== "AbortError") window.prompt("Скопируйте ссылку", url);
    }
  });
}

for (const form of document.querySelectorAll("[data-reveal-phone]")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      // Подписанное поле name="action" перекрывает свойство form.action.
      const response = await fetch(form.getAttribute("action"), {
        method: "POST",
        body: new FormData(form),
      });
      const html = new DOMParser().parseFromString(await response.text(), "text/html");
      const number = html.querySelector('a[href^="tel:"]');
      if (response.ok && number) {
        const link = document.createElement("a");
        link.href = number.getAttribute("href");
        link.className = "button button--primary";
        link.textContent = number.textContent;
        form.replaceChildren(link);
        link.focus();
      } else {
        button.textContent = response.status === 429 ? "Попробуйте через минуту" : "Обновите страницу";
      }
    } catch {
      button.textContent = "Повторить";
    } finally {
      button.disabled = false;
    }
  });
}
