// Обмен с сервером — один канал PCM16. Формат MediaRecorder выбирает браузер.
const sampleRate = 16000;
const headerBytes = 44;

function writeHeader(view, frames) {
  function text(offset, value) {
    for (let i = 0; i < value.length; i++) view.setUint8(offset + i, value.charCodeAt(i));
  }
  text(0, "RIFF");
  view.setUint32(4, view.byteLength - 8, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // моно
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, frames * 2, true);
}

/**
 * Декодер Web Audio приводит частоту к частоте контекста. Усредняем каналы
 * и ограничиваем длину по числу отсчётов, даже если таймер сработал поздно.
 * Контейнер браузера и его метаданные не попадают в новый файл.
 */
export async function voiceWav(recording, limitSeconds) {
  if (!recording.size) throw new Error("Пустая запись");
  const decoder = new OfflineAudioContext(1, 1, sampleRate);
  const audio = await decoder.decodeAudioData(await recording.arrayBuffer());
  const frames = Math.min(audio.length, limitSeconds * sampleRate);
  if (!frames || !audio.numberOfChannels) throw new Error("Нет звука");
  const channels = Array.from({ length: audio.numberOfChannels }, (_, i) => audio.getChannelData(i));
  const wav = new DataView(new ArrayBuffer(headerBytes + 2 * frames));
  writeHeader(wav, frames);
  for (let i = 0; i < frames; i++) {
    let total = 0;
    for (const channel of channels) total += channel[i];
    const sample = Math.max(-1, Math.min(1, total / channels.length));
    wav.setInt16(headerBytes + i * 2, Math.round(sample * (sample < 0 ? 32768 : 32767)), true);
  }
  return new Blob([wav], { type: "audio/wav" });
}
