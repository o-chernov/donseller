// Кнопка «Показать пароль» у полей пароля. В разметке кнопка скрыта (hidden):
// без JavaScript поле работает как обычно, просто без кнопки
document.querySelectorAll("[data-password-toggle]").forEach((toggle) => {
  const input = document.getElementById(toggle.getAttribute("aria-controls"));
  if (!input) {
    return;
  }

  const setPasswordVisible = (visible) => {
    input.type = visible ? "text" : "password";
    toggle.textContent = visible ? "Скрыть" : "Показать";
    toggle.setAttribute("aria-label", visible ? "Скрыть пароль" : "Показать пароль");
  };

  toggle.hidden = false;
  toggle.addEventListener("click", () => setPasswordVisible(input.type === "password"));

  // Перед отправкой поле снова становится паролем: браузер не запомнит
  // пароль как обычный текст
  if (input.form) {
    input.form.addEventListener("submit", () => setPasswordVisible(false));
  }
});
