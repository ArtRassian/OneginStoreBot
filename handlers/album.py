"""
Хендлер альбомов — нескольких фото, отправленных одним сообщением.

Если у альбома нет подписи, каждое фото просто отдаётся в handle_photo,
как если бы это были одиночные фото (обрезка штрихкода).
Если подпись есть,

Сообщение рассматривается как "Отправная карточка", т.е. в текст добавляется
номера вещей, отправленных в этой карточке. Информационные коды игнорируются

===Legacy-блок. Вырезан за ненадобностью. Следует устранить так же все зависимости===
она разбирается на слова в поисках разметки размеров и складывается
в очередь карточек (storage.queue), которую дальше собирает и отправляет
команда /print (handlers/commands.py).
"""
import logging
import time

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

    await messages[0].answer_media_group(media=album_builder.build())


    # tex, t = None, None
    # for m in messages:
    #     if m.caption is not None:
    #         tex = m.caption
    #         t = str(m.caption).lower().split()
    #         break
    #
    # # Формат подписи (по словам через пробел), если есть разметка размеров:
    # #   [размеры с бирок вещи №1] напис [заявленный размер №1] [размеры с бирок вещи №2] напис [заявленный размер №2] ...
    # # Слово "напис" — разделитель: всё, что шло перед ним и совпало со словом
    # # из size_grid, — это размеры, найденные на бирках; слово сразу после него —
    # # заявленный (реальный) размер вещи.
    # if "напис" in t:
    #     size = []   # list[list[str]] — размеры с бирок, один список на вещь
    #     napis = []  # list[str] — заявленный размер каждой вещи
    #     ns = []
    #     for i in range(len(t)):
    #         if t[i] in size_grid:
    #             ns.append(t[i])
    #             continue
    #         if t[i] == "напис":
    #             size.append(ns)
    #             ns = []
    #             napis.append(t[i + 1])
    #
    #     photo = [m.photo[-1].file_id for m in messages]
    #     queue.add((size, napis, tex, photo))
    # else:
    #     # Подпись есть, но без разметки размеров — сохраняем как есть
    #     photo = [m.photo[-1].file_id for m in messages]
    #     queue.add([tex, photo])


async def send_product_album(
    message: types.message,
    matchs: list[ProductMatch]
) -> None:
    """
    Отправляет альбом найденных товаров.
    """
    pass