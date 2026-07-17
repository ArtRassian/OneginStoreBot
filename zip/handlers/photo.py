"""
Хендлер одиночных фото: обрезает штрихкод/QR-код на фото и отправляет
результат обратно тем же сообщением.
"""

import asyncio
import logging

from aiogram import Router, F, types
from aiogram.types import BufferedInputFile

from handlers.barcode_utils import barcode_processing

logger = logging.getLogger(__name__)

router = Router()


@router.message(F.photo)
async def handle_photo(message: types.Message) -> None:
    """
    Срабатывает на одиночное фото (не альбом — см. предупреждение о порядке
    роутеров в main.py). Также вызывается напрямую, в обход роутера,
    из album_handler для фото из альбома без подписи (handlers/album.py).
    """
    try:
        file_id = message.photo[-1].file_id  # берём самое большое доступное разрешение фото

        # Скачиваем файл. message.bot — это тот же Bot, что создан в main.py:
        # aiogram прокидывает его в каждое сообщение, поэтому импортировать
        # глобальный bot сюда не нужно.
        file = await message.bot.get_file(file_id)
        image_bytes = await message.bot.download(file)

        # Обрезка — синхронная CPU-операция (PIL), уводим в отдельный поток,
        # чтобы не блокировать event loop на время обработки картинки.
        cropped_image = await asyncio.to_thread(barcode_processing, image_bytes.read())

        # Отправляем результат
        result_file = BufferedInputFile(cropped_image, filename="barcode_cropped.jpg")
        await message.answer_photo(result_file)

    except Exception as e:
        logger.error(f"Ошибка обработки изображения: {str(e)}", exc_info=True)
        await message.answer("⚠️ Произошла ошибка при обработке.")
