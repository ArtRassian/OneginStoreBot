"""
Точка входа приложения.

Создаёт Bot и Dispatcher, обновляет локальную базу,
перестраивает поисковый индекс, подключает роутеры
и запускает polling.
"""

import os

from handlers.embedding import preload_model

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"


import asyncio
import logging

import colorlog
from aiogram import Dispatcher
from handlers import excel_reader
from handlers.album import router as album_router
from handlers.commands import router as commands_router
from handlers.database import prepare_database
from handlers.photo import (
    rebuild_search_index,
    router as photo_router,
)
from bot_instance import bot


def configure_logging() -> None:
    """
    Настраивает цветной вывод логов.
    """

    handler = colorlog.StreamHandler()
    handler.setFormatter(
        colorlog.ColoredFormatter(
            "%(asctime)s | %(log_color)s%(levelname)-8s%(reset)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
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
    logging.getLogger("open_clip").setLevel(logging.WARNING)
    logging.getLogger("root").setLevel(logging.WARNING)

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


async def main() -> None:
    dispatcher = create_dispatcher()
    try:
        # Обновление базы и загрузка модели независимы друг от друга —
        # выполняем параллельно, чтобы не ждать их по очереди.
        await asyncio.gather(
            prepare_database(),
            asyncio.to_thread(preload_model),
        )

        logger.info("Бот запущен и готов к работе")
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        await bot.session.close()
        logger.info("Сессия Telegram закрыта")


if __name__ == "__main__":
    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")