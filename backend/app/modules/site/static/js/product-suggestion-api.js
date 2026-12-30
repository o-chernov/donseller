// API задания. Браузер никогда не обращается к исполнителю ИИ напрямую.
export class SuggestionError extends Error {
  constructor(code, access = null, retryAfter = 0, photoIndex = null) {
    super(code);
    this.code = code;
    this.access = access;
    this.retryAfter = retryAfter;
    this.photoIndex = photoIndex;
  }
}

// Отмена ожидания не отменяет уже принятое сервером задание.
function pause(ms, signal) {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", cancel);
      resolve();
    }, ms);
    function cancel() {
      clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener("abort", cancel, { once: true });
  });
}

async function fetchJob(url, signal, options = {}) {
  const response = await fetch(url, {
    ...options,
    cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
  // Сервер мог принять запрос до обрыва. Уточняем его исход с исходным ключом.
  if (response.status >= 500) throw new SuggestionError("CONNECTION");
  const payload = await response.json();
  if (!response.ok) {
    throw new SuggestionError(
      payload.error?.code || "REJECTED",
      payload.error?.params?.access,
      Number(response.headers.get("Retry-After")) || 0,
      payload.error?.params?.photo_index,
    );
  }
  return payload;
}

/** При потере квитанции повторно отправить ровно ту же форму с тем же ключом. */
export async function requestSuggestion(base, submission, csrf, signal) {
  const receipt = await fetchJob(base + "/suggestions", signal, {
    method: "POST",
    headers: { "X-CSRF-Token": csrf },
    body: submission,
  });
  if (!receipt.job_id) throw new SuggestionError("CONNECTION");
  return receipt;
}

/** Опрос только на время активной попытки. Паузы растут до четырёх секунд. */
export async function waitForSuggestion(base, jobId, signal, updateAccess) {
  const polling = AbortSignal.any([signal, AbortSignal.timeout(5 * 60 * 1000)]);
  let delay = 700;
  while (true) {
    const view = await fetchJob(base + "/jobs/" + encodeURIComponent(jobId), polling);
    polling.throwIfAborted();
    updateAccess(view.access);
    const result = view.result;
    if (result.state === "ready" && result.suggestion) return result.suggestion;
    if (result.state !== "pending" && result.state !== "running") {
      throw new SuggestionError(result.error_code || "PRODUCT_BY_PHOTO_JOB_UNAVAILABLE", null, 0, result.photo_index);
    }
    await pause(delay, polling);
    delay = Math.min(4000, delay * 1.6);
  }
}

/** Получить новую подпись с той же страницы, не заменяя форму и введённые данные. */
export async function refreshAction(form, base, signal) {
  const response = await fetch(form.action, {
    cache: "no-store", signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
  if (!response.ok || response.redirected) throw new SuggestionError("PRODUCT_BY_PHOTO_UNAVAILABLE");
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  const block = page.querySelector("[data-product-by-photo]");
  if (!block || block.dataset.base !== base) throw new SuggestionError("PRODUCT_BY_PHOTO_UNAVAILABLE");
  const csrf = block.closest("form")?.elements.csrf_token?.value;
  if (!csrf) throw new SuggestionError("PRODUCT_BY_PHOTO_UNAVAILABLE");
  return {
    ...block.dataset, csrf, benefits: block.querySelector("[data-benefits]"),
    voicePanel: block.querySelector("[data-product-voice]"),
  };
}
