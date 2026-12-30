import { ProductVoiceRecorder, VoiceCompletionPolicy } from "./product-voice.js";
import { attachmentCount, bindVoicePhotos } from "./product-voice-photos.js";

function clock(seconds) {
  return [Math.floor(seconds / 60), seconds % 60].map((value) => String(value).padStart(2, "0")).join(":");
}

function microphoneMessage(error) {
  if (error.name === "NotAllowedError") return "Нет доступа к микрофону. Разрешите запись в настройках браузера.";
  if (error.name === "NotSupportedError") return "В этом браузере запись недоступна. Заполните карточку вручную.";
  return "Микрофон недоступен. Проверьте подключение и повторите запись.";
}

/**
 * Локальная часть диктовки. Координатор передаёт действие submit(wav, signal, photoIds).
 * После передачи записи повтором запроса и опросом управляет координатор формы.
 */
export function bindProductVoice(panel, submit, {
  recorder = new ProductVoiceRecorder(), policy = new VoiceCompletionPolicy(),
  photoLimit = 0, selectionChanged = () => {}, beforeRecording = null,
} = {}) {
  const block = panel.closest("[data-product-by-photo]");
  const form = panel.closest("form");
  const limit = Number(panel.dataset.seconds);
  const start = panel.querySelector("[data-voice-start]");
  const stop = panel.querySelector("[data-voice-stop]");
  const confirm = panel.querySelector("[data-voice-confirm]");
  const cancel = panel.querySelector("[data-voice-cancel]");
  const actions = panel.querySelector("[data-voice-actions]");
  const status = panel.querySelector("[data-voice-status]");
  const timer = panel.querySelector("[data-voice-timer]");
  const progress = panel.querySelector("progress");
  const listeners = new AbortController();
  const options = { signal: listeners.signal };
  let session = null;
  let state = "idle";
  const photos = bindVoicePhotos(panel, photoLimit, () => {
    // Включая ожидание разрешения, декодирование и подтверждение после таймера.
    if (session) reset("Выбранные фото изменились. Запись отменена.");
    selectionChanged();
  }, listeners.signal);

  function tick(seconds) {
    timer.textContent = clock(seconds) + " из " + clock(limit) + " · " + attachmentCount(session.photoIds);
    progress.value = seconds;
  }

  function show(next, message) {
    const focusInside = panel.contains(document.activeElement);
    state = next;
    block.toggleAttribute("data-voice-active", next !== "idle");
    status.textContent = message;
    start.hidden = next !== "idle";
    stop.hidden = next !== "recording";
    confirm.hidden = next !== "ready";
    cancel.hidden = next === "idle" || next === "sending";
    actions.hidden = cancel.hidden;
    timer.hidden = progress.hidden = next !== "recording" && next !== "ready";
    if (focusInside) {
      const target = next === "idle" ? start : actions.querySelector("button:not([hidden]):enabled");
      target?.focus({ preventScroll: true });
    }
  }

  function reset(message = "", completed = false) {
    const previous = session;
    session = null;
    if (!completed) previous?.controller.abort();
    recorder.discard();
    show("idle", message);
  }

  async function begin() {
    if (session || start.disabled || photos.overLimit) return;
    const current = { controller: new AbortController(), wav: null, photoIds: [...photos.ids] };
    session = current;
    if (beforeRecording) {
      show("checking", "Проверяем доступ к записи…");
      try {
        const message = await beforeRecording(current.controller.signal);
        if (current !== session) return;
        if (message) return reset(message);
      } catch {
        if (current === session) reset("Не удалось проверить доступ. Проверьте связь и попробуйте снова.");
        return;
      }
    }
    show("requesting", "Разрешите доступ к микрофону.");
    try {
      await recorder.start(limit, tick,
        (result) => complete("limit", result),
        () => complete("error"),
      );
      if (current === session && state === "requesting") show("recording", "Идёт запись");
    } catch (error) {
      if (current === session) reset(microphoneMessage(error));
    }
  }

  async function complete(reason, result) {
    const current = session;
    if (!current) return;
    const action = policy.decide(reason);
    if (action === "discard") {
      reset(reason === "error" ? "Запись прервалась. Попробуйте ещё раз." : "");
      // Правило может отклонить запись, которую уже остановил таймер.
      if (result) await result.catch(() => {});
      return;
    }
    try {
      if (!current.wav) {
        show("finishing", "Подготавливаем запись…");
        const wav = await (result || recorder.stop());
        // При отмене во время декодирования может уже начаться другая запись.
        if (current !== session) return;
        recorder.discard();
        current.wav = wav;
      }
      if (action === "wait") {
        if (reason === "limit") tick(limit);
        show("ready", "Запись завершена. Нажмите «Заполнить», чтобы отправить.");
        return;
      }
      show("sending", "Готовим подсказку…");
      await submit(current.wav, current.controller.signal, current.photoIds);
      if (current === session) reset("", true);
    } catch {
      if (current === session) reset("Не удалось обработать запись. Попробуйте ещё раз.");
    }
  }

  function leave() {
    if (session) complete("leave");
  }

  start.addEventListener("click", begin, options);
  stop.addEventListener("click", () => {
    if (state === "recording") complete(recorder.limitReached ? "limit" : "stop");
  }, options);
  confirm.addEventListener("click", () => {
    if (state === "ready") complete("confirm");
  }, options);
  cancel.addEventListener("click", () => complete("cancel"), options);
  form.addEventListener("submit", leave, options);
  window.addEventListener("pagehide", leave, options);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) leave();
  }, options);
  panel.hidden = false;
  return {
    photos,
    dispose() {
      leave();
      listeners.abort();
      panel.hidden = true;
    },
  };
}
