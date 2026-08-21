from __future__ import annotations

import asyncio
import html
import logging

from aiogram import F, Router, types
from aiogram.types import FSInputFile, BufferedInputFile

from bot_instance import bot

import config
from handlers.barcode_utils import barcode_processing
from handlers.database import ProductRepository
from handlers.embedding import (
    ProductMatch,
    ProductSearchIndex,
    telegram_photo_to_pil,
)


logger = logging.getLogger(__name__)
router = Router()

# SQLite является постоянным хранилищем товаров.
repository = ProductRepository(
    config.PRODUCTS_DATABASE_PATH
)


# FAISS загружает эмбеддинги из SQLite
# для быстрого поиска в оперативной памяти.
search_index = ProductSearchIndex(
    repository=repository
)


def rebuild_search_index() -> int:
    """
    Перестраивает FAISS-индекс из текущего состояния SQLite.

    Функцию необходимо вызывать после обновления базы товаров.
    """
    product_count = search_index.rebuild()

    logger.info(
        "Поисковый индекс обновлён: %d товаров",
        product_count,
    )

    return product_count


async def find_most_similar_product(
    message: types.Message,
) -> ProductMatch | None:
    """
    Находит один наиболее похожий товар по фотографии Telegram.
    """
    image = await telegram_photo_to_pil(message)

    matches = await asyncio.to_thread(
        search_index.search_by_image,
        image,
        1,
        None,
    )

    if not matches:
        return None

    return matches[0]


async def resend_original_photo(
    message: types.Message,
    product_code: str,
) -> None:
    """
    Повторно отправляет исходную фотографию пользователя.

    В первую строку подписи добавляется код найденного товара.
    Исходная подпись сохраняется ниже.
    """
    original_caption = (
        message.caption or ""
    ).strip()

    caption = (
        f"<code>{html.escape(product_code)}</code>"
    )

    if original_caption:
        caption += (
            "\n"
            + html.escape(original_caption)
        )

    # Используется существующий Telegram file_id.
    # Повторно скачивать и загружать фотографию не требуется.
    await message.answer_photo(
        photo=message.photo[-1].file_id,
        caption=caption,
    )


async def send_product_card(
    message: types.Message,
    match: ProductMatch,
) -> None:
    """
    Отправляет карточку найденного товара.
    """
    product = match.product

    caption = (
        f"{product.card_text}\n\n"
        f"<b>Схожесть:</b> "
        f"{match.similarity:.1%}"
    )

    if (
        product.image_path is None
        or not product.image_path.is_file()
    ):
        await message.answer(caption)
        return

    await message.answer_photo(
        photo=FSInputFile(
            product.image_path
        ),
        caption=caption,
    )


@router.message(F.photo)
async def handle_photo(message: types.Message) -> None:
    """
    Выбирает сценарий, который следует применить к изображению по наличию caption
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
        file_id = message.photo[-1].file_id

        # Скачиваем файл
        file = await bot.get_file(file_id)
        image_bytes = await bot.download(file)

        # Обрабатываем изображение
        cropped_image = await asyncio.to_thread(barcode_processing, image_bytes.read())

        # Отправляем результат
        result_file = BufferedInputFile(cropped_image, filename="barcode_cropped.jpg")
        await message.answer_photo(result_file)
        return

    except Exception as e:
        logger.error(f"Ошибка обработки изображения: {str(e)}", exc_info=True)
        await message.answer("⚠️ Произошла ошибка при обработке.")


async def handle_product(message: types.Message) -> None:
    """
    Обработчик изображений товара
    1. Получает эмбеддинг фотографии.
    2. Находит наиболее похожий товар через FAISS.
    3. Повторяет сообщение пользователя с кодом товара.
    4. Отправляет карточку найденного товара.
    """
    try:
        if len(search_index) == 0:
            rebuild_search_index()

        match = await find_most_similar_product(
            message
        )

        if match is None:
            await message.answer(
                "Похожий товар не найден."
            )
            return

        logger.info(
            "По фотографии найден товар %s, схожесть %.4f",
            match.product.code,
            match.similarity,
        )

        await send_product_card(
            message=message,
            match=match,
        )

        await resend_original_photo(
            message=message,
            product_code=match.product.code,
        )

    except Exception:
        logger.exception(
            "Не удалось найти товар по фотографии"
        )

        await message.answer(
            "Не удалось обработать фотографию."
        )