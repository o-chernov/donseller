import { voiceWav } from "./product-voice-wav.js";

function release(session) {
  clearTimeout(session.timer);
  for (const track of session.stream?.getTracks() || []) {
    track.onended = null;
    track.stop();
  }
  session.stream = null;
}

/** Микрофон и таймер не знают тариф, адрес API и способ распознавания. */
export class ProductVoiceRecorder {
  #session = null;

  /** Если клик обработан уже после срока, применяется правило истечения таймера. */
  get limitReached() {
    return performance.now() >= this.#session?.deadline;
  }

  /**
   * Запросить доступ по явному действию. Отсчёт начинается после разрешения.
   * Отменить системный запрос нельзя. Если ответ придёт после отмены,
   * сразу закрываем полученные дорожки, не затрагивая следующую запись.
   * @param {number} limitSeconds Предел из условий формы.
   * @param {(elapsedSeconds: number) => void} onTick
   * @param {(recording: Promise<Blob>) => void} onLimit Получает результат остановки.
   * @param {() => void} onError Потеря микрофона после начала захвата.
   */
  async start(limitSeconds, onTick, onLimit, onError) {
    if (this.#session) throw new Error("Запись уже начата");
    if (!Number.isInteger(limitSeconds) || limitSeconds <= 0) throw new Error("Нет времени на запись");
    if (!navigator.mediaDevices?.getUserMedia || !globalThis.MediaRecorder || !globalThis.OfflineAudioContext) {
      throw new DOMException("Запись недоступна", "NotSupportedError");
    }
    const session = { limitSeconds, chunks: [] };
    this.#session = session;
    try {
      session.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (session !== this.#session) {
        release(session);
        throw new DOMException("Запись отменена", "AbortError");
      }
      const tracks = session.stream.getAudioTracks();
      if (!tracks.length || tracks.some((track) => track.readyState !== "live")) {
        throw new DOMException("Микрофон отключён", "NotReadableError");
      }
      const recorder = new MediaRecorder(session.stream);
      session.recorder = recorder;
      const interrupted = () => {
        if (session !== this.#session || session.result) return;
        this.discard();
        onError?.();
      };
      for (const track of tracks) track.onended = interrupted;
      recorder.onerror = interrupted;
      recorder.onstop = interrupted;
      recorder.ondataavailable = (event) => {
        if (event.data.size && this.#session === session) session.chunks.push(event.data);
      };
      recorder.start();
      session.deadline = performance.now() + limitSeconds * 1000;
      const tick = () => {
        if (session !== this.#session || session.result) return;
        const remaining = Math.max(0, session.deadline - performance.now());
        onTick(limitSeconds - Math.ceil(remaining / 1000));
        if (!remaining) {
          // Закрываем микрофон сразу. Решение об отправке остаётся у формы.
          onLimit(this.stop());
          return;
        }
        session.timer = setTimeout(tick, remaining % 1000 || 1000);
      };
      tick();
    } catch (error) {
      if (session === this.#session) this.discard();
      throw error;
    }
  }

  /** Гонка кнопки и таймера даёт одну остановку и один результат. */
  stop() {
    const session = this.#session;
    if (!session?.recorder) return Promise.reject(new Error("Запись не начата"));
    if (!session.result) {
      session.result = this.#finish(session);
    }
    return session.result;
  }

  async #finish(session) {
    const recorder = session.recorder;
    // Последняя порция приходит до события stop. Дорожки не нужны уже
    // после команды stop, до обработки контейнера или ожидания подтверждения.
    await new Promise((resolve, reject) => {
      session.reject = reject;
      recorder.onerror = () => reject(new Error("Не удалось завершить запись"));
      recorder.onstop = resolve;
      try {
        recorder.stop();
      } finally {
        release(session);
      }
    });
    const blob = new Blob(session.chunks, { type: recorder.mimeType });
    session.chunks.length = 0;
    return voiceWav(blob, session.limitSeconds);
  }

  /** Освободить ресурсы без обработки и передачи. Повтор безопасен. */
  discard() {
    const session = this.#session;
    if (!session) return;
    this.#session = null;
    session.chunks.length = 0;
    session.reject?.(new DOMException("Запись отменена", "AbortError"));
    const recorder = session.recorder;
    release(session);
    if (recorder) {
      recorder.ondataavailable = recorder.onstop = recorder.onerror = null;
      if (recorder.state === "recording") recorder.stop();
    }
  }
}

/** Единственное правило завершения. Остановка дорожек сама ничего не отправляет. */
export class VoiceCompletionPolicy {
  /**
   * @param {"stop"|"limit"|"confirm"|"cancel"|"leave"|"error"} reason
   * @returns {"submit"|"wait"|"discard"}
   */
  decide(reason) {
    if (reason === "stop" || reason === "confirm") return "submit";
    if (reason === "limit") return "wait";
    return "discard";
  }
}
