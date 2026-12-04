// Не больше N отметок в группе галочек (data-max-checked): когда отмечено N,
// остальные выключаются, пока одну не снимут. Без JavaScript лишнюю отметку
// отклонит сервер. Выключенные галочки не отмечены, поэтому форма ничего
// не теряет
document.querySelectorAll("[data-max-checked]").forEach((group) => {
  const maxChecked = Number(group.dataset.maxChecked);
  const checkboxes = Array.from(group.querySelectorAll("input[type=checkbox]"));
  const update = () => {
    const checkedCount = checkboxes.filter((checkbox) => checkbox.checked).length;
    checkboxes.forEach((checkbox) => {
      checkbox.disabled = !checkbox.checked && checkedCount >= maxChecked;
    });
  };
  group.addEventListener("change", update);
  update();
});
