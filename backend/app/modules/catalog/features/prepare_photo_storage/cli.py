"""Проверка и подготовка старых фото. Вход — только id из инвентаризации БД."""

import argparse
import asyncio
import uuid

from app.core.file_storage import get_file_storage
from app.modules.catalog.features.prepare_photo_storage.service import (
    TransferAction,
    TransferResult,
    prepare_photo_storage,
)


async def run(action: TransferAction, ids: list[uuid.UUID]) -> int:
    storage = get_file_storage()
    failed = False
    for photo_id in dict.fromkeys(ids):
        result = await prepare_photo_storage(storage, photo_id, action)
        print(photo_id, result.value, flush=True)
        if result not in (TransferResult.PRIVATE, TransferResult.APPROVED, TransferResult.VERIFIED):
            failed = True
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, fromfile_prefix_chars="@")
    parser.add_argument("action", choices=list(TransferAction), type=TransferAction)
    parser.add_argument("ids", nargs="+", type=uuid.UUID, help="UUID или @файл с одним UUID в строке")
    args = parser.parse_args()
    return asyncio.run(run(args.action, args.ids))


if __name__ == "__main__":
    raise SystemExit(main())
