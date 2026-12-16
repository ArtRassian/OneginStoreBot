"""
Обработчики одиночных фотографий.

Если на фото найден штрихкод или QR-код, бот только обрезает его и отправляет
обратно, независимо от подписи. Фото без кода и без подписи тоже обрезается
(как раньше). Фото с подписью и без кода — товар: бот ищет самый похожий
товар в базе.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router, types
from aiogram.types import BufferedInputFile

from handlers.barcode_utils import DetectedCode, barcode_processing, detect_code
from handlers.database import rebuild_search_index, search_index
from handlers.embedding import (
    ProductMatch,
    image_from_bytes,
    resend_photo_with_product_code,
    send_product_card,
)
from handlers.telegram_io import (
    FAILED_REACTION,
    PROCESSED_REACTION,
    answer_with_retry,
    call_with_retry,
    download_photo,
    react,
)

logger = logging.getLogger(__name__)
router = Router()


def _search_by_bytes(photo_bytes: bytes) -> ProductMatch | None:
    image = image_from_bytes(photo_bytes)
    matches = search_index.search_by_image(image, 1, None)
    return matches[0] if matches else None


async def find_most_similar_product_by_bytes(
    photo_bytes: bytes,
) -> ProductMatch | None:
    """
    Находит один наиболее похожий товар по фотографии.
    """
    return await asyncio.to_thread(_search_by_bytes, photo_bytes)


async def detect_code_safe(photo_bytes: bytes) -> DetectedCode | None:
    """
    Ищет штрихкод/QR на фото. Ошибка распознавания не должна ломать
    обработку, поэтому в этом случае считаем, что кода нет.
    """
    try:
        return await asyncio.to_thread(detect_code, photo_bytes)
    except Exception:
        logger.warning("Не удалось проверить фото на штрихкод", exc_info=True)
        return None


async def crop_barcode(
    photo_bytes: bytes,
    code: DetectedCode | None,
) -> bytes:
    """
    Обрезает фото со штрихкодом/QR (код уже найден или его нет вовсе).
    """
    return await asyncio.to_thread(
        barcode_processing,
        photo_bytes,
        code.is_qr if code else False,
    )


@router.message(F.photo)
async def handle_photo(message: types.Message) -> None:
    """
    Выбирает сценарий по содержимому фото: штрихкод/QR всегда только
    обрезается; поиск товара включается, лишь если кода нет, но есть подпись.

    По итогам ставится реакция: 👍 — фото обработано, 👎 — не удалось.
    """
    try:
        photo_bytes = await download_photo(message)

        code = await detect_code_safe(photo_bytes)

        if code is not None or not message.caption:
            if code is not None:
                logger.info(
                    "На фото %s: только обрезка, поиск по базе не выполняется",
                    code.type,
                )
            await send_cropped_barcode(message, photo_bytes, code)
        else:
            await handle_product(message, photo_bytes)

    except Exception:
        logger.exception("Не удалось обработать фотографию")
        await react(message, FAILED_REACTION)
        try:
            await answer_with_retry(
                message,
                "⚠️ Произошла ошибка при обработке.",
            )
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке")
    else:
        await react(message, PROCESSED_REACTION)


async def send_cropped_barcode(
    message: types.Message,
    photo_bytes: bytes,
    code: DetectedCode | None,
) -> None:
    """
    Обрезает штрихкод/QR-код и отправляет результат.
    """
    cropped_image = await crop_barcode(photo_bytes, code)

    await call_with_retry(
        lambda: message.answer_photo(
            BufferedInputFile(cropped_image, filename="barcode_cropped.jpg")
        ),
        description="отправка обрезанного фото",
    )


async def handle_product(message: types.Message, photo_bytes: bytes) -> None:
    """
    Обработчик изображений товара
    1. Получает эмбеддинг фотографии.
    2. Находит наиболее похожий товар через FAISS.
    3. Отправляет карточку найденного товара.
    4. Повторяет сообщение пользователя с кодом товара.
    """
    if len(search_index) == 0:
        logger.warning("Поисковый индекс пуст, перестраиваю")
        await asyncio.to_thread(rebuild_search_index)

    match = await find_most_similar_product_by_bytes(photo_bytes)

    if match is None:
        await answer_with_retry(message, "Похожий товар не найден.")
        return

    logger.info(
        "По фотографии найден товар %s, схожесть %.4f",
        match.product.code,
        match.similarity,
    )

    await send_product_card(message=message, match=match)

    await resend_photo_with_product_code(
        message=message,
        product_code=match.product.code,
    )
