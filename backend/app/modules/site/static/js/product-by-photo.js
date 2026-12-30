// Координатор одного задания. Очередь загрузки фото и обычная отправка
// карточки живут независимо. Повтор после обрыва не создаёт новое действие.
import { ProductSuggestionFields } from "./product-suggestion-fields.js";
import { readyPhotos } from "./photo-uploader.js";
import { bindSuggestionPhotos, samePhotoIds } from "./product-suggestion-photos.js";
import {
  SuggestionError, refreshAction, requestSuggestion, waitForSuggestion,
} from "./product-suggestion-api.js";

const messages = {
  PRODUCT_BY_PHOTO_SETTINGS_CHANGED: "Условия изменились. Проверьте выбор фото и нажмите ещё раз.",
  PRODUCT_BY_PHOTO_ACTION_EXPIRED: "Срок действия формы истёк. Обновите доступ, введённые данные останутся.",
  PRODUCT_BY_PHOTO_UNAVAILABLE: "Помощник сейчас недоступен. Заполните карточку вручную.",
  PRODUCT_BY_PHOTO_INVALID_MATERIALS: "Не удалось использовать выбранные фото. Проверьте набор снимков.",
  PRODUCT_BY_PHOTO_SUGGESTION_UNAVAILABLE: "Не удалось определить товар. Попробуйте другой ракурс.",
  PRODUCT_BY_PHOTO_SPEECH_UNCLEAR: "Не удалось разобрать речь. Запишите ещё раз.",
  PRODUCT_BY_PHOTO_VOICE_RISK: "В записи могут быть личные данные. Запишите пояснение заново или заполните карточку вручную.",
  PRODUCT_BY_PHOTO_MATERIAL_RISK: "В материалах могут быть личные данные. Замените их или заполните карточку вручную.",
  PRODUCT_BY_PHOTO_PROVIDER_UNAVAILABLE: "Сейчас не получилось заполнить карточку. Попытка не списана. Фото и введённые данные остались в форме.",
  PRODUCT_BY_PHOTO_JOB_UNAVAILABLE: "Подсказка больше недоступна. Можно заполнить карточку вручную.",
  PRODUCT_BY_PHOTO_REQUEST_KEY_CONFLICT: "Для другого снимка начните новое заполнение.",
  PRODUCT_BY_PHOTO_DAILY_LIMIT_REACHED: "Лимит на сегодня исчерпан. Можно заполнить поля вручную.",
  AUTH_LOGIN_REQUIRED: "Войдите в аккаунт, чтобы продолжить.",
  CSRF_TOKEN_INVALID: "Обновите доступ к помощнику. Введённые данные останутся в форме.",
};

const resetTime = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow",
});

function accessFromPage(data) {
  return {
    settings_version: Number(data.version),
    photo_allowed: Number(data.limit) > 0,
    voice_allowed: data.voiceRemaining !== undefined,
    max_photos_with_voice: Number(data.voiceLimit || 0),
    max_photos: Number(data.limit),
    remaining_fills: Number(data.remaining),
    remaining_voice_fills: Number(data.voiceRemaining || 0),
    resets_at: data.reset,
  };
}

export function bindProductByPhoto(form, block) {
  const button = block.querySelector("[data-fill]");
  const discardRetry = block.querySelector("[data-discard-retry]");
  const photoNeeded = block.querySelector("[data-photo-needed]");
  let voice = block.querySelector("[data-voice-start]");
  let voiceControls = null;
  // null — подсказки по фото или их ещё нет, [] — диктовка без вложений.
  let voiceResultPhotos = null;
  const label = block.querySelector("[data-fill-label]");
  const spinner = block.querySelector(".photo-assistant__spinner");
  const count = block.querySelector("[data-remaining-label]");
  const status = block.querySelector("[data-assistant-status]");
  const undo = block.querySelector("[data-undo]");
  const warning = block.querySelector("[data-repeat-warning]");
  const pause = block.querySelector("[data-assistant-pause]");
  const check = block.querySelector("[data-check-assistant]");
  const base = block.dataset.base;
  const listeners = new AbortController();
  const options = { signal: listeners.signal };
  let access = accessFromPage(block.dataset);
  let photoPaused = "photoPaused" in block.dataset;
  let voicePaused = "voicePaused" in block.dataset;
  let recipient = block.dataset.recipient;
  let recipientVersion = access.settings_version;
  let selected = [];
  let active = null;
  let pending = null;
  const fields = new ProductSuggestionFields(form, render);
  let needsRefresh = false;
  let repeat = false;
  let cooldown = null;

  // После смены редакции не отправляем новое действие, пока не показан
  // получатель из той же редакции. Проверка уже принятого задания остаётся доступной.
  function requiresRefresh() {
    return needsRefresh || (!pending && (
      recipientVersion !== access.settings_version || !access.remaining_fills
    ));
  }

  function actionLabel(refresh) {
    if (active) return refresh ? "Обновляем доступ…" : "Готовим подсказку…";
    if (refresh) return "Обновить доступ";
    if (pending?.jobId) return "Проверить результат";
    if (pending) return pending.voice ? "Повторить отправку записи" : "Повторить запрос";
    return repeat && !voiceResultPhotos ? "Составить заново" : "Заполнить по фото";
  }

  function render() {
    const empty = access.remaining_fills === 0;
    count.textContent = !access.photo_allowed && !access.voice_allowed ? "Недоступно"
      : empty && !pending ? "Лимит исчерпан · обновление " + resetTime.format(new Date(access.resets_at)) + " МСК"
      : "Осталось сегодня — " + access.remaining_fills;
    if (access.voice_allowed && access.remaining_voice_fills < access.remaining_fills) {
      count.textContent += ", из них голосом — " + access.remaining_voice_fills;
    }
    const refresh = requiresRefresh();
    label.textContent = actionLabel(refresh);
    const invalidSelection = !selected.length || selected.length > access.max_photos;
    const needsPhoto = voiceResultPhotos !== null && !form.querySelector("[data-photo-id]:enabled");
    const hidePhotos = !access.photo_allowed || needsPhoto || photoPaused;
    pause.hidden = !(photoPaused || voicePaused) || Boolean(pending);
    check.disabled = Boolean(active || cooldown);
    pause.querySelector("[data-pause-message]").textContent = photoPaused
      ? "Заполнение временно недоступно. Можно заполнить карточку вручную."
      : "Запись временно недоступна. Можно заполнить карточку по фото или вручную.";
    block.querySelector("[data-recipient-label]").textContent =
      recipient + " получит выбранные материалы для проверки на личные данные и заполнения карточки.";
    button.hidden = hidePhotos && !pending && !refresh;
    block.toggleAttribute("data-voice-pending", Boolean(pending?.voice));
    block.querySelector(".photo-assistant__selection").hidden = hidePhotos || Boolean(pending?.voice);
    discardRetry.hidden = !pending?.voice || Boolean(active || pending.jobId);
    photoNeeded.hidden = !needsPhoto;
    button.disabled = Boolean(active || cooldown || (!refresh && !pending && invalidSelection));
    if (voice) {
      voice.disabled = Boolean(active || cooldown || pending || refresh || voicePaused || !access.remaining_voice_fills
        || voiceControls?.photos.overLimit);
    }
    spinner.hidden = !active;
    button.setAttribute("aria-busy", String(Boolean(active)));
    warning.hidden = !repeat || Boolean(active || pending || refresh || (invalidSelection && !access.remaining_voice_fills));
    undo.hidden = !fields.canUndo;
  }

  // Микрофон подключается только при доступном режиме. После остановки
  // отправкой, повтором и опросом владеет тот же координатор, что и для фото.
  async function mountVoice(panel) {
    if (!panel) return;
    try {
      const { bindProductVoice } = await import("./product-voice-controls.js");
      if (listeners.signal.aborted || !block.contains(panel) || !access.voice_allowed) return;
      voiceControls = bindProductVoice(panel, (wav, signal, ids) => {
        if (!signal.aborted) run(wav, ids);
      }, { photoLimit: access.max_photos_with_voice, selectionChanged: render, beforeRecording });
      render();
    } catch {
      status.textContent = "Запись недоступна. Заполните карточку вручную.";
    }
  }

  // Одно чтение формы с сайта до запроса микрофона. Материалы не отправляются.
  async function beforeRecording(signal) {
    const data = await refreshAction(form, base, AbortSignal.any([signal, AbortSignal.timeout(4000)]));
    signal.throwIfAborted();
    const fresh = accessFromPage(data);
    block.dataset.actionToken = data.actionToken;
    form.elements.csrf_token.value = data.csrf;
    if (fresh.settings_version !== access.settings_version || data.recipient !== recipient) {
      updateAccess(fresh, data);
      status.textContent = "Условия изменились. Проверьте доступные способы заполнения.";
      return "Условия изменились. Проверьте выбор фото.";
    }
    if (!fresh.voice_allowed || !fresh.remaining_voice_fills || "voicePaused" in data) {
      updateAccess(fresh, data);
      return "Запись сейчас недоступна. Можно заполнить карточку вручную.";
    }
    return "";
  }

  function applyExtras(page) {
    photoPaused = "photoPaused" in page;
    voicePaused = "voicePaused" in page;
    recipient = page.recipient;
    recipientVersion = Number(page.version);
    if (page.benefits && !block.querySelector("[data-benefits]")) block.append(page.benefits);
    if (access.voice_allowed && !voice && page.voicePanel) {
      photoNeeded.after(page.voicePanel);
      voice = page.voicePanel.querySelector("[data-voice-start]");
      render();
      mountVoice(page.voicePanel);
    }
  }

  // Ответ задания содержит права продавца. Сравнение тарифов строит только
  // сервер формы. Его обновление не меняет подпись уже начатой операции.
  async function refreshBenefits() {
    try {
      const page = await refreshAction(form, base, listeners.signal);
      if (Number(page.version) === access.settings_version && Number(page.limit) === access.max_photos
          && Number(page.voiceLimit || 0) === access.max_photos_with_voice
          && !listeners.signal.aborted) {
        applyExtras(page);
        render();
      }
    } catch {
      // При обрыве связи старое обещание Pro остаётся скрытым.
    }
  }

  function updateAccess(fresh, page = null) {
    const changed = fresh.settings_version !== access.settings_version || fresh.max_photos !== access.max_photos
      || fresh.voice_allowed !== access.voice_allowed || fresh.max_photos_with_voice !== access.max_photos_with_voice;
    access = fresh;
    if (changed || page) {
      block.querySelector("[data-benefits]")?.remove();
      if (!fresh.voice_allowed && voice) {
        voiceControls?.dispose();
        voice.closest("[data-product-voice]").remove();
        voice = null;
        voiceControls = null;
      }
      if (page) applyExtras(page);
      else if (fresh.photo_allowed || fresh.voice_allowed) refreshBenefits();
    }
    setPhotoLimit(access.max_photos);
    voiceControls?.photos.setLimit(access.max_photos_with_voice);
    render();
  }

  function stopWaiting() {
    active?.abort();
    active = null;
    pending = null;
    render();
  }

  function cancelChangedSelection() {
    stopWaiting();
    repeat = true;
    status.textContent = "Выбор фото изменился. Предыдущую подсказку не подставим.";
  }

  function changePhotos(ids) {
    const changed = selected.length > 0;
    selected = ids;
    if (changed && !pending?.voice && (pending || !voiceResultPhotos)) {
      fields.discardOffers();
      if (pending) {
        cancelChangedSelection();
      } else if (!needsRefresh && !cooldown) {
        status.textContent = "";
      }
    }
    render();
  }

  function newAction(recording, photoIds) {
    const body = new FormData();
    body.set("action_token", block.dataset.actionToken);
    body.set("request_key", crypto.randomUUID());
    body.set("settings_version", String(access.settings_version));
    if (recording) body.set("recording", recording, "speech.wav");
    for (const id of photoIds) body.append("photo_ids", id);
    return { body, jobId: null, voice: Boolean(recording), photoIds, empty: fields.emptyFields() };
  }

  function handleError(error) {
    if (error.access) updateAccess(error.access);
    if (error.code === "PRODUCT_BY_PHOTO_REQUEST_LIMIT_REACHED") {
      const seconds = error.retryAfter || 60;
      status.textContent = `Слишком много запросов. Повторите через ${seconds} сек.`;
      cooldown = setTimeout(() => {
        cooldown = null;
        status.textContent = "";
        render();
      }, seconds * 1000);
      return;
    }
    if (!(error instanceof SuggestionError) || error.code === "CONNECTION") {
      status.textContent = error.name === "TimeoutError"
        ? "Ответ задерживается. Проверьте результат позже или продолжите вручную."
        : "Связь прервалась. Повторите действие, когда интернет восстановится.";
      return;
    }
    const wasVoice = pending?.voice;
    const withPhotos = wasVoice && pending.photoIds.length > 0;
    const photoCount = pending?.photoIds.length || 0;
    pending = null;
    needsRefresh = ["PRODUCT_BY_PHOTO_ACTION_EXPIRED", "CSRF_TOKEN_INVALID",
      "PRODUCT_BY_PHOTO_PROVIDER_UNAVAILABLE", "PRODUCT_BY_PHOTO_UNAVAILABLE"].includes(error.code);
    if (error.code === "PRODUCT_BY_PHOTO_PHOTO_RISK") {
      const index = error.photoIndex;
      const photo = Number.isInteger(index) && index > 0 && index <= photoCount
        ? "На фото №" + index + " из выбранных" : "На выбранных фото";
      status.textContent = photo + " могут быть личные данные. Замените снимок или заполните карточку вручную.";
    } else if (wasVoice && error.code === "PRODUCT_BY_PHOTO_DAILY_LIMIT_REACHED") {
      status.textContent = "Лимит голосовых заполнений исчерпан до " + resetTime.format(new Date(access.resets_at)) + " МСК.";
    } else if (wasVoice && error.code === "PRODUCT_BY_PHOTO_PROVIDER_UNAVAILABLE") {
      status.textContent = messages[error.code] + " Для новой попытки запишите пояснение заново.";
    } else if (wasVoice && error.code === "PRODUCT_BY_PHOTO_SETTINGS_CHANGED") {
      status.textContent = "Условия изменились. Проверьте доступные способы заполнения.";
    } else if (withPhotos && error.code === "PRODUCT_BY_PHOTO_SUGGESTION_UNAVAILABLE") {
      status.textContent = "Не удалось определить товар. Проверьте, что фото и пояснение относятся к одному товару.";
    } else if (withPhotos && error.code === "PRODUCT_BY_PHOTO_INVALID_MATERIALS") {
      status.textContent = "Проверьте выбранные фото и запишите пояснение ещё раз.";
    } else if (wasVoice && ["PRODUCT_BY_PHOTO_INVALID_MATERIALS", "PRODUCT_BY_PHOTO_SUGGESTION_UNAVAILABLE"].includes(error.code)) {
      status.textContent = "Не удалось использовать запись. Опишите товар ещё раз.";
    } else if (error.code === "PRODUCT_BY_PHOTO_SETTINGS_CHANGED" && selected.length > access.max_photos) {
      status.textContent = "Условия изменились. Попытка не списана.";
    } else {
      status.textContent = messages[error.code] || "Заполнение недоступно. Продолжите вручную.";
    }
  }

  async function run(recording = null, attachments = [], checkOnly = false) {
    if (active) return;
    if (checkOnly && (pending || block.hasAttribute("data-voice-active"))) return;
    if (!checkOnly && (recording ? (!voice || voice.disabled) : (button.disabled || block.hasAttribute("data-voice-active")))) return;
    const refresh = checkOnly || requiresRefresh();
    if (!refresh && !pending) pending = newAction(recording, recording ? attachments : selected);
    active = new AbortController();
    const { signal } = active;
    render();
    status.textContent = pending?.voice && pending.photoIds.length
      ? "Обрабатываем запись и " + pending.photoIds.length + " фото. Можно продолжать ввод."
      : "Можно продолжать заполнять карточку вручную.";
    try {
      if (refresh) {
        const data = await refreshAction(form, base, signal);
        signal.throwIfAborted();
        block.dataset.actionToken = data.actionToken;
        form.elements.csrf_token.value = data.csrf;
        updateAccess(accessFromPage(data), data);
        needsRefresh = false;
        status.textContent = photoPaused || voicePaused ? "" : access.remaining_fills
          ? "Доступ обновлён. Проверьте выбор фото."
          : messages.PRODUCT_BY_PHOTO_DAILY_LIMIT_REACHED;
        return;
      }
      const action = pending;
      if (!action.jobId) {
        const receipt = await requestSuggestion(base, action.body, form.elements.csrf_token.value, signal);
        signal.throwIfAborted();
        action.jobId = receipt.job_id;
        action.body = null;
        updateAccess(receipt.access);
      }
      const suggestion = await waitForSuggestion(base, action.jobId, signal, updateAccess);
      signal.throwIfAborted();
      voiceResultPhotos = action.voice ? action.photoIds : null;
      if (action.voice) voiceControls?.photos.clear();
      repeat = true;
      pending = null;
      status.textContent = fields.apply(suggestion, action.empty);
    } catch (error) {
      if (!signal.aborted) handleError(error);
    } finally {
      if (!signal.aborted) {
        active = null;
        render();
      }
    }
  }

  button.addEventListener("click", () => run(), options);
  check.addEventListener("click", () => run(null, [], true), options);
  discardRetry.addEventListener("click", () => {
    if (!pending?.voice || pending.jobId || active) return;
    pending = null;
    repeat = true;
    status.textContent = "Локальная запись удалена. Если сервер принял запрос, он может завершиться.";
    render();
  }, options);
  undo.addEventListener("click", () => {
    fields.undo();
    voiceResultPhotos = null;
    status.textContent = "Заполнение отменено. Ваши правки сохранены.";
    render();
    const target = button.disabled || button.hidden ? voice : button;
    target?.focus({ preventScroll: true });
  }, options);

  // Уход и ручная отправка никогда не ждут задания. При возврате из истории
  // уже вставленные значения остаются в полях.
  function cancel() {
    if (pending) {
      repeat = true;
      status.textContent = "Ожидание остановлено. Введённые данные сохранены.";
    }
    stopWaiting();
  }
  // Загрузчик может отменить submit из-за отсутствия фото или отложить его
  // до окончания загрузки. У формы, оставшейся на экране, сохраняем id и опрос.
  form.addEventListener("submit", (event) => {
    if (!event.defaultPrevented) cancel();
  }, options);
  window.addEventListener("pagehide", cancel, options);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && pending?.voice && !pending.jobId) cancel();
  }, options);
  const setPhotoLimit = bindSuggestionPhotos(form, block, changePhotos, listeners.signal);
  const gallery = form.querySelector("[data-photo-field]");
  gallery.addEventListener("photoschange", () => {
    // У диктовки собственный снимок выбора. Незадействованные фото и
    // переключение ракурсов режима «по фото» не отменяют голосовое задание.
    if ((pending?.voice && pending.photoIds.length) || voiceResultPhotos?.length) {
      const current = readyPhotos(gallery).map(photo => photo.id);
      const unchanged = ids => samePhotoIds(ids, current.filter(id => ids.includes(id)));
      if (pending?.voice && !unchanged(pending.photoIds)) cancelChangedSelection();
      if (voiceResultPhotos && !unchanged(voiceResultPhotos)) {
        fields.discardOffers();
        voiceResultPhotos = [];
      }
    }
    render();
  }, options);
  mountVoice(block.querySelector("[data-product-voice]"));
  render();
  block.hidden = false;
  return () => {
    stopWaiting();
    clearTimeout(cooldown);
    listeners.abort();
    voiceControls?.dispose();
    fields.dispose();
    block.hidden = true;
  };
}

// При неподдерживаемом API браузера или без загрузчика остаётся ручная форма.
if (globalThis.crypto?.randomUUID && globalThis.AbortSignal?.any && AbortSignal.timeout) {
  document.querySelectorAll("[data-product-by-photo]").forEach((block) => {
    const form = block.closest("form");
    if (form?.querySelector("[data-photo-field][data-ready]")) bindProductByPhoto(form, block);
  });
}
