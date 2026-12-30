"""Ручная проба из backend через python -m tests.probe_product_description.

Без --send только проверяет WAV и готовит WebP из JPEG на устройстве.
Не использует базу, тарифные лимиты и очередь. Используй демонстрационные
материалы без персональных данных. С --send возможны расходы на одно
описание и, если указан WAV, одно распознавание.
"""

import argparse
import asyncio
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from dotenv import dotenv_values

from app.core.errors import AppError
from app.modules.catalog.domain.product_category import CategoryOption
from app.modules.photos.domain.photo import PhotoSize
from app.modules.photos.domain.photo_intake import MAX_FILE_BYTES, prepare_photo
from app.modules.product_by_photo.domain.inputs import MAX_RECORDING_BYTES, prepare_recording
from app.modules.product_by_photo.domain.product_describer import DescriptionRequest
from app.modules.product_by_photo.domain.settings import (
    MAX_JOB_PHOTOS,
    DescriptionModelKey,
    DescriptionSettings,
    DescriptionStyle,
    QualityProfile,
)
from app.modules.product_by_photo.features.process_job.compatible_description import (
    OpenAICompatibleProductDescriber,
)
from app.modules.product_by_photo.features.process_job.deepseek_speech import DeepSeekSpeechTranscriber
from app.modules.product_by_photo.features.process_job.service import suggest_product

# Пробный справочник из начальных категорий каталога. Рабочие id не нужны.
_CATEGORIES = (
    "Одежда", "Обувь", "Сумки и аксессуары", "Детские товары", "Мебель",
    "Сантехника", "Строительство и ремонт", "Бытовая техника", "Электроника",
    "Дом и быт", "Сад и огород", "Автотовары", "Спорт и отдых", "Косметика и гигиена",
    "Зоотовары", "Канцелярия и книги", "Цветы и подарки", "Продукты питания", "Другое",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("photos", type=Path, nargs="*", help="Ракурсы одного товара в JPEG")
    parser.add_argument("--voice", type=Path, help="Один WAV, PCM 16 бит, 16 кГц, моно, до 30 секунд")
    parser.add_argument("--send", action="store_true", help="Разрешить платную отправку материалов в DeepSeek")
    args = parser.parse_args()
    if not args.photos and not args.voice:
        parser.error("Нужен снимок или запись")
    if len(args.photos) > MAX_JOB_PHOTOS:
        parser.error(f"Допустимо до {MAX_JOB_PHOTOS} снимков одного товара")
    images = []
    recording = None
    try:
        if len({path.resolve() for path in args.photos}) != len(args.photos):
            parser.error("Один файл указан несколько раз")
        for number, path in enumerate(args.photos, start=1):
            with path.open("rb") as file:
                prepared = asyncio.run(prepare_photo(file.read(MAX_FILE_BYTES + 1)))
            image = prepared.copies[PhotoSize.MEDIUM]
            images.append(image.content)
            print(f"Фото {number} — WebP {image.width} x {image.height}, {len(image.content)} байт.")
        if args.voice:
            with args.voice.open("rb") as file:
                recording = prepare_recording(file.read(MAX_RECORDING_BYTES + 1))
            print(f"Запись — {recording.duration_ms} мс, {len(recording.content)} байт.")
    except OSError:
        parser.error("Не удалось прочитать файл")
    except AppError as error:
        parser.error(f"Материалы не прошли проверку ({error.code})")

    print(f"Снимков в одном запросе — {len(images)}. Всего WebP — {sum(map(len, images))} байт.")
    if not args.send:
        print("Локальная проверка завершена. Данные не отправлены.")
        return

    key = os.environ.get("DEEPSEEK_API_KEY") or dotenv_values(".env").get("DEEPSEEK_API_KEY")
    if not key or not key.strip():
        parser.error("Заполни DEEPSEEK_API_KEY в backend/.env")
    if not OpenAICompatibleProductDescriber.is_installed() or (recording and not DeepSeekSpeechTranscriber.is_installed()):
        parser.error("Для пробы установи зависимости из requirements-description.txt")
    started = perf_counter()
    details = None
    if recording:
        try:
            details = DeepSeekSpeechTranscriber(api_key=key, timeout_seconds=30).transcribe(recording)
        except AppError as error:
            parser.error(f"Распознавание завершилось ошибкой ({error.code}). Описание не запущено.")
        print(f"Распознавание — {perf_counter() - started:.2f} с")
    request = DescriptionRequest(
        photos=tuple(images),
        details=details,
        categories=tuple(CategoryOption(uuid4(), name) for name in _CATEGORIES),
        settings=DescriptionSettings(
            model=DescriptionModelKey.PRIMARY,
            quality=QualityProfile.STANDARD,
            style=DescriptionStyle.NEUTRAL,
            target_length=180,
            additional_instruction="",
        ),
    )
    describer = OpenAICompatibleProductDescriber(
        api_key=key, timeout_seconds=30, base_url="https://api.deepseek.com", model="deepseek-flash",
    )
    description_started = perf_counter()
    try:
        suggestion = suggest_product(describer, request)
    except AppError as error:
        parser.error(f"Не удалось получить подсказку ({error.code})")
    category = next((c.name for c in request.categories if c.id == suggestion.category_id), None)
    finished = perf_counter()
    print(f"Описание — {finished - description_started:.2f} с. Всего — {finished - started:.2f} с.")
    print("Название —", suggestion.name or "пропущено")
    print("Категория —", category or "пропущено")
    print("Описание —", suggestion.description or "пропущено")


if __name__ == "__main__":
    main()
