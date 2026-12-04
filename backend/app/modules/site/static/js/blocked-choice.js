// Вариант, с которым форму не сохранить (data-blocked-choice), — например,
// «Б/у», пока Donseller принимает только новые товары. Объяснение показывает
// и кнопку прячет CSS; скрипт ещё и выключает кнопку, чтобы форму не отправил
// Enter в текстовом поле. Решает всё равно сервер
document.querySelectorAll("form").forEach((form) => {
  const blockedInputs = Array.from(form.querySelectorAll("[data-blocked-choice]"));
  if (blockedInputs.length === 0) {
    return;
  }
  const submitButtons = form.querySelectorAll("[type=submit]");
  const update = () => {
    const isBlocked = blockedInputs.some((input) => input.checked);
    submitButtons.forEach((button) => {
      button.disabled = isBlocked;
    });
  };
  form.addEventListener("change", update);
  update();
});
