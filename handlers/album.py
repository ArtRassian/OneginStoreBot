"""
Хендлер альбомов — нескольких фото, отправленных одним сообщением.

Если ни у одного фото нет подписи, каждое фото просто отдаётся в handle_photo,
как если бы это были одиночные фото (обрезка штрихкода).

Если подпись есть, сообщение рассматривается как «отправная карточка»:
для каждого фото (кроме фото со штрихкодом) ищется похожий товар, код товара
добавляется в подпись, а затем отдельным альбомом отправляются карточки
найденных товаров.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router, types
from aiogram.types import BufferedInputFile, FSInputFile
from aiogram.utils.media_group import MediaGroupBuilder
from aiogram_media_group import media_group_handler

from bot_instance import bot
from handlers import barcode_utils
from handlers.embedding import ProductMatch
from handlers.photo import find_most_similar_product_by_bytes, handle_photo

router = Router()
logger = logging.getLogger(__name__)


async def _download_photo(message: types.Message) -> bytes:
    downloaded = await bot.download(message.photo[-1].file_id)
    return downloaded.read()


async def _answer_photos(
    message: types.Message,
    photos: list[BufferedInputFile | FSInputFile],
    caption: str,
) -> None:
    """
    Отправляет фото альбомом. Telegram требует от 2 до 10 элементов
    в альбоме, поэтому одно фото уходит обычным сообщением.
    """
    if not photos:
        if caption:
            await message.answer(caption)
        return

    if len(photos) == 1:
        await message.answer_photo(photos[0], caption=caption)
        return

    album_builder = MediaGroupBuilder(caption=caption)
    for photo in photos:
        album_builder.add_photo(media=photo)

    await message.answer_media_group(media=album_builder.build())


@router.message(F.media_group_id, F.content_type.in_({"photo"}))
@media_group_handler
async def album_handler(messages: list[types.Message]) -> None:
    messages = sorted(messages, key=lambda m: m.message_id)

    # Альбом без подписи — просто прогоняем каждое фото через обрезку штрихкода,
    # как одиночные (вызов напрямую, а не через диспетчер).
    if all(m.caption is None for m in messages):
        for m in messages:
            await handle_photo(m)
        return

    try:
        # Альбом с подписью — собираем «карточку отправки»: находим товар
        # по каждому фото (кроме фото со штрихкодом) и пересобираем
        # медиагруппу с новой подписью.
        original_caption = next(
            (m.caption for m in reversed(messages) if m.caption),
            None,
        )

        # Скачиваем все фото параллельно; порядок результатов сохраняется.
        photos = await asyncio.gather(*(_download_photo(m) for m in messages))

        codes_caption = ""
        product_matches: list[ProductMatch] = []

        for position, photo_bytes in enumerate(photos, start=1):
            has_barcode = await asyncio.to_thread(
                barcode_utils.image_reader,
                photo_bytes,
            )
            if has_barcode:
                continue

            product_match = await find_most_similar_product_by_bytes(photo_bytes)

            if product_match is None:
                logger.warning(
                    "Альбом: для фото %d из %d похожий товар не найден",
                    position,
                    len(photos),
                )
                continue

            codes_caption += f"{product_match.product.code}\n"
            product_matches.append(product_match)

        full_caption = (
            f"{codes_caption}{original_caption}"
            if original_caption
            else codes_caption
        )

        await _answer_photos(
            messages[0],
            [BufferedInputFile(ph, filename="photo.jpg") for ph in photos],
            full_caption,
        )

        # Отчёт о найденных вещах.
        report_caption = ""
        report_photos: list[FSInputFile] = []

        for product_match in product_matches:
            product = product_match.product
            report_caption += (
                f"{product.card_text}; "
                f"<b>Схожесть:</b> {product_match.similarity:.1%}\n"
            )
            if product.image_path is not None:
                report_photos.append(FSInputFile(product.image_path))

        if product_matches:
            await _answer_photos(messages[0], report_photos, report_caption)

        logger.info(
            "Альбом обработан: фото %d, найдено товаров %d",
            len(photos),
            len(product_matches),
        )

    except Exception:
        logger.exception("Не удалось обработать альбом")
        await messages[0].answer("Не удалось обработать альбом.")
