// Ссылка на точку при создании: пока продавец сам не менял поле, оно
// повторяет название латиницей («Сантехника у Сергея» → santehnika-u-sergeya).
// Без JavaScript поле заполняют вручную; правила ссылки проверяет сервер.
// Схема та же, что у зарезервированных городов (catalog/domain/reserved_slugs.py)
const LATIN_LETTERS = {
  а: "a", б: "b", в: "v", г: "g", д: "d", е: "e", ё: "e", ж: "zh", з: "z",
  и: "i", й: "y", к: "k", л: "l", м: "m", н: "n", о: "o", п: "p", р: "r",
  с: "s", т: "t", у: "u", ф: "f", х: "h", ц: "ts", ч: "ch", ш: "sh",
  щ: "sch", ъ: "", ы: "y", ь: "", э: "e", ю: "yu", я: "ya",
  // Украинские буквы встречаются в названиях Донбасса
  і: "i", ї: "yi", є: "ye", ґ: "g",
};
const SLUG_MAX_LENGTH = 40;

const slugFrom = (text) =>
  Array.from(text.toLowerCase(), (letter) => LATIN_LETTERS[letter] ?? letter)
    .join("")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, SLUG_MAX_LENGTH)
    .replace(/-+$/, "");

document.querySelectorAll("[data-slug-source]").forEach((source) => {
  const slugInput = document.getElementById(source.dataset.slugSource);
  if (!slugInput) {
    return;
  }
  // Ссылка своя, если продавец её уже менял: после ошибки формы поле
  // приходит заполненным, и тогда оно своё, только если не совпадает
  // с подсказкой из названия
  let isOwnSlug = slugInput.value !== "" && slugInput.value !== slugFrom(source.value);
  slugInput.addEventListener("input", () => {
    isOwnSlug = true;
  });
  source.addEventListener("input", () => {
    if (!isOwnSlug) {
      slugInput.value = slugFrom(source.value);
    }
  });
});
