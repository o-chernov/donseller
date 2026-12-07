// Форма, в которой ещё загружаются фото. Отправлять её рано: у фото нет id,
// и они потерялись бы. Нажали «Сохранить» — форма показывает, что ждёт,
// и отправляется сама, как только загрузка закончится. Кнопку не выключаем:
// её состоянием управляет blocked-choice.js

const uploadsByForm = new WeakMap();

const watchForm = (form) => {
  const note = form.querySelector("[data-upload-waiting]");
  let activeCount = 0;
  // Кнопка, которой отправили форму; undefined — форму ещё не отправляли
  let submitter;

  const stopWaiting = () => {
    submitter = undefined;
    note.hidden = true;
  };

  form.addEventListener("submit", (event) => {
    if (activeCount > 0 && !event.defaultPrevented) {
      event.preventDefault();
      submitter = event.submitter;
      note.hidden = false;
    }
  });

  return {
    // Загрузка началась. В ответ — функция, которую нужно вызвать в конце,
    // чем бы загрузка ни кончилась
    start() {
      activeCount += 1;
      return () => {
        activeCount -= 1;
        if (activeCount === 0 && submitter !== undefined) {
          const button = submitter;
          stopWaiting();
          form.requestSubmit(button);
        }
      };
    },
  };
};

// Загрузки этой формы. Поле «Фото» и аватарка одной формы получают одно и то же
export const uploadsOf = (form) => {
  if (!uploadsByForm.has(form)) {
    uploadsByForm.set(form, watchForm(form));
  }
  return uploadsByForm.get(form);
};
