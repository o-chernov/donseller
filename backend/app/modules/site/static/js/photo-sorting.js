// Перетаскивание плиток. Прокладка к библиотеке SortableJS: больше о ней
// не знает ни один файл. Сменить библиотеку — переписать enableSorting
import "../vendor/sortablejs-1.15.7/Sortable.min.js";

const { Sortable } = globalThis;

// Включить перетаскивание в списке: мышью и пальцем.
//   itemSelector — что можно тянуть; остальное в списке стоит на месте;
//   onReorder — вызвать, когда порядок изменился. Порядок — порядок
//   элементов в списке.
// На время перетаскивания у плитки класс is-grabbed, у места, куда она
// встанет, — is-drop-place
export const enableSorting = (list, { itemSelector, onReorder }) => {
  const isMotionReduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  Sortable.create(list, {
    draggable: itemSelector,
    animation: isMotionReduced ? 0 : 150,
    // Пальцем — после короткого удержания: иначе страницу было бы
    // не прокрутить, коснувшись плитки
    delay: 200,
    delayOnTouchOnly: true,
    touchStartThreshold: 5,
    // Кнопки на плитке нажимаются как обычно
    filter: "button",
    preventOnFilter: false,
    chosenClass: "is-grabbed",
    ghostClass: "is-drop-place",
    onUpdate: onReorder,
  });
};
