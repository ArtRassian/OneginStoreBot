"""
Точка входа приложения.

Создаёт Bot и Dispatcher, обновляет локальную базу,
перестраивает поисковый индекс, подключает роутеры
и запускает polling.
"""

import asyncio
import logging

import colorlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from config import BOT_TOKEN
from handlers import excel_reader
from handlers.album import router as album_router
from handlers.commands import router as commands_router
from handlers.photo import (
    rebuild_search_index,
    router as photo_router,
)


def configure_logging() -> None:
    """
    Настраивает цветной вывод логов.
    """

    handler = colorlog.StreamHandler()

    handler.setFormatter(
        colorlog.ColoredFormatter(
            "%(log_color)s%(levelname)s: %(message)s",
            log_colors={
                "DEBUG": "cyan",
                "INFO": "green",
                "WARNING": "yellow",
                "ERROR": "red",
                "CRITICAL": "bold_red",
            },
        )
    )

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)

    # Скрываем технические сообщения сторонних библиотек.
    logging.getLogger("PIL").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("huggingface_hub").setLevel(logging.WARNING)
    logging.getLogger("transformers").setLevel(logging.WARNING)
    logging.getLogger("open_clip").setLevel(logging.WARNING)

    # Для собственных обработчиков можно оставить DEBUG.
    logging.getLogger("handlers").setLevel(logging.DEBUG)


configure_logging()
logger = logging.getLogger(__name__)


def create_dispatcher() -> Dispatcher:
    """
    Создаёт Dispatcher и подключает роутеры.
    Порядок важен: обработчик альбомов должен находиться
    раньше обработчика одиночных фотографий.
    """

    dispatcher = Dispatcher()

    dispatcher.include_router(album_router)
    dispatcher.include_router(commands_router)
    dispatcher.include_router(photo_router)

    return dispatcher


async def prepare_database() -> None:
    """
    Обновляет SQLite и перестраивает FAISS.
    Синхронная тяжёлая работа запускается в отдельных потоках,
    чтобы не блокировать event loop.
    """

    logger.info("Начинается обновление базы товаров")

    try:
        await asyncio.to_thread(
            excel_reader.update_database
        )

    except Exception:
        logger.exception(
            "Не удалось полностью обновить базу. "
            "Будут использованы ранее сохранённые данные."
        )

    try:
        indexed_products = await asyncio.to_thread(
            rebuild_search_index
        )

        logger.info(
            "Поисковый индекс готов: %d товаров",
            indexed_products,
        )

    except Exception:
        logger.exception(
            "Не удалось построить поисковый индекс"
        )


async def main() -> None:
    """
    Подготавливает приложение и запускает polling.
    """

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
        ),
    )

    dispatcher = create_dispatcher()

    try:
        await prepare_database()

        logger.info(
            "Бот запущен и готов к работе"
        )

        await dispatcher.start_polling(
            bot,
            allowed_updates=(
                dispatcher.resolve_used_update_types()
            ),
        )

    finally:
        await bot.session.close()
        logger.info("Сессия Telegram закрыта")


if __name__ == "__main__":
    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")