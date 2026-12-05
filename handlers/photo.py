"""
Обработчики одиночных фотографий.

Фото без подписи — это штрихкод/QR: бот обрезает его и отправляет обратно.
Фото с подписью — товар: бот ищет самый похожий товар в базе.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router, types
from aiogram.types import BufferedInputFile

from bot_instance import bot
from handlers.barcode_utils import barcode_processing
from handlers.database import rebuild_search_index, search_index
from handlers.embedding import (
    ProductMatch,
    image_from_bytes,
    resend_photo_with_product_code,
    search_product_by_telegram_photo,
    send_product_card,
)

logger = logging.getLogger(__name__)
router = Router()


async def find_most_similar_product(
    message: types.Message,
) -> ProductMatch | None:
    """
    Находит один наиболее похожий товар по фотографии Telegram.
    """
    return await search_product_by_telegram_photo(
        message,
        search_index,
    )


def _search_by_bytes(photo_bytes: bytes) -> ProductMatch | None:
    image = image_from_bytes(photo_bytes)
    matches = search_index.search_by_image(image, 1, None)
    return matches[0] if matches else None


async def find_most_similar_product_by_bytes(
    photo_bytes: bytes,
) -> ProductMatch | None:
    """
    То же, что find_most_similar_product, но по уже скачанной фотографии
    (чтобы не скачивать её из Telegram второй раз).
    """
    return await asyncio.to_thread(_search_by_bytes, photo_bytes)


@router.message(F.photo)
async def handle_photo(message: types.Message) -> None:
    """
    Выбирает сценарий по наличию подписи к изображению.
    """
    if not message.caption:
        await handle_barcode(message)
    else:
        await handle_product(message)


async def handle_barcode(message: types.Message) -> None:
    """
    Обработчик различных barcode'ов и QR-code'ов
    """
    try:
        image_bytes = await bot.download(message.photo[-1].file_id)

        cropped_image = await asyncio.to_thread(
            barcode_processing,
            image_bytes.read(),
        )

        await message.answer_photo(
            BufferedInputFile(cropped_image, filename="barcode_cropped.jpg")
        )

    except Exception:
        logger.exception("Не удалось обработать штрихкод на фотографии")
        await message.answer("⚠️ Произошла ошибка при обработке.")


async def handle_product(message: types.Message) -> None:
    """
    Обработчик изображений товара
    1. Получает эмбеддинг фотографии.
    2. Находит наиболее похожий товар через FAISS.
    3. Отправляет карточку найденного товара.
    4. Повторяет сообщение пользователя с кодом товара.
    """
    try:
        if len(search_index) == 0:
            logger.warning("Поисковый индекс пуст, перестраиваю")
            await asyncio.to_thread(rebuild_search_index)

        match = await find_most_similar_product(message)

        if match is None:
            await message.answer("Похожий товар не найден.")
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

    except Exception:
        logger.exception("Не удалось найти товар по фотографии")
        await message.answer("Не удалось обработать фотографию.")
