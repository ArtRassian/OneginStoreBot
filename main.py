"""
Точка входа приложения.

Создаёт Bot и Dispatcher, обновляет локальную базу, перестраивает
поисковый индекс, подключает роутеры и запускает polling.
"""

import asyncio
import logging
import sys

from logging_setup import setup_logging, timed

# Логирование настраиваем до тяжёлых импортов (torch, open_clip и т.д.),
# чтобы всё, что происходит при загрузке, уже выводилось в едином формате.
setup_logging()
logger = logging.getLogger("main")

try:
    import config
except RuntimeError as error:  # ConfigError
    logger.critical("Ошибка конфигурации: %s", error)
    sys.exit(1)

with timed(logger, "Импорт библиотек и модулей"):
    from aiogram import Dispatcher
    from aiogram.exceptions import TelegramUnauthorizedError

    from bot_instance import bot
    from handlers.album import router as album_router
    from handlers.commands import router as commands_router
    from handlers.database import prepare_database, repository
    from handlers.embedding import preload_model
    from handlers.photo import router as photo_router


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


def log_preflight() -> None:
    """
    Коротко сообщает о состоянии данных перед обновлением базы.
    (Об отсутствии XLSX и ключа Google сообщит само обновление базы.)
    """
    if not config.SHEETS_SET_PATH.is_file():
        logger.warning(
            "Нет списка листов (%s): добавьте их командой /add_sheet",
            config.SHEETS_SET_PATH.name,
        )
    logger.info("В базе товаров: %d", repository.count())


async def main() -> None:
    dispatcher = create_dispatcher()
    try:
        # Заодно проверяем, что токен рабочий, и показываем, какой это бот.
        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError:
            logger.critical("Telegram отклонил токен бота: проверьте BOT_TOKEN")
            return
        logger.info("Бот @%s, версия %s", me.username, config.BOT_VERSION)

        log_preflight()

        with timed(logger, "Обновление базы товаров"):
            await prepare_database()

        # Прогреваем модель заранее — синхронная тяжёлая операция
        # выполняется в отдельном потоке, не блокируя event loop.
        with timed(logger, "Загрузка модели эмбеддингов"):
            await asyncio.to_thread(preload_model)

        logger.info("Бот запущен и готов к работе")
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            drop_pending_updates=config.DROP_PENDING_UPDATES,
        )
    finally:
        await bot.session.close()
        logger.info("Сессия Telegram закрыта")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен")
