"""
Хендлер альбомов — нескольких фото, отправленных одним сообщением.

Если у альбома нет подписи, каждое фото просто отдаётся в handle_photo,
как если бы это были одиночные фото (обрезка штрихкода).
Если подпись есть,

Сообщение рассматривается как "Отправная карточка", т.е. в текст добавляется
номера вещей, отправленных в этой карточке. Информационные коды игнорируются
"""

import logging

from aiogram import Router, F, types
from aiogram.types import BufferedInputFile, FSInputFile
from aiogram.utils.media_group import MediaGroupBuilder
from aiogram_media_group import media_group_handler

from handlers import barcode_utils
from handlers.embedding import ProductMatch
from handlers.photo import handle_photo, find_most_similar_product

from bot_instance import bot
router = Router()

logger = logging.getLogger(__name__)

@router.message(F.media_group_id, F.content_type.in_({'photo'}))
@media_group_handler
async def album_handler(messages: list[types.Message]) -> None:
    # Альбом без подписи — просто прогоняем каждое фото через обрезку штрихкода,
    # как одиночные (вызов напрямую, а не через диспетчер)
    messages = sorted(messages, key=lambda m: m.message_id)
    if all(m.caption is None for m in messages):
        for m in messages:
            await handle_photo(m)
        return

    # Альбом с подписью — собираем "карточку отправки":
    # находим товар по каждому фото (кроме фото со штрихкодом)
    # и пересобираем медиагруппу с новой подписью.
    caption = ""
    original_caption: str | None = None
    product_matches: list[ProductMatch] = []
    photos: list[bytes] = []

    for message in messages:
        if message.caption:
            original_caption = message.caption

        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_bytes_io = await bot.download(file)
        photo_bytes = file_bytes_io.read()
        photos.append(photo_bytes)

        if not barcode_utils.image_reader(photo_bytes):
            product_match = await find_most_similar_product(message)

            if product_match is None:
                logger.warning(
                    "Товар не найден для фото message_id=%d в альбоме",
                    message.message_id,
                )
                continue

            caption += f"{product_match.product.code}\n"
            product_matches.append(product_match)

    full_caption = f"{caption}{original_caption}" if original_caption else caption

    album_builder = MediaGroupBuilder(caption=full_caption)
    for ph in photos:
        album_builder.add_photo(
            media=BufferedInputFile(ph, filename="photo.jpg")
        )

    await messages[0].answer_media_group(media=album_builder.build())

    # отправка отчёта о найденных вещах
    if product_matches:
        await send_product_album(message=messages[0], product_matches=product_matches)


async def send_product_album(
    message: types.message,
    product_matches: list[ProductMatch]
) -> None:
    """
    Отправляет альбом найденных товаров.
    """
    caption = ""
    photos: list[FSInputFile] = []

    for product_match in product_matches:
        caption += (
            f"{product_match.product.card_text}; "
            f"<b>Схожесть:</b> {product_match.similarity:.1%}\n"
        )
        photos.append(FSInputFile(product_match.product.image_path))

    album_builder = MediaGroupBuilder(caption=caption)
    for photo in photos:
        album_builder.add_photo(media=photo)

    await message.answer_media_group(media=album_builder.build())
