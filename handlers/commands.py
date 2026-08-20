"""
Обработчики команд бота: /start, /count, /version, /clear,
/delete_last_message, и главная — /print, которая собирает и отправляет
карточки товаров из очереди (storage.queue).
"""
import html
import logging
import asyncio

from aiogram import Router, types, F
from aiogram.filters import Command, CommandObject
from aiogram.utils.media_group import MediaGroupBuilder
from aiogram.types import FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

from handlers.Sheets import add_sheet, delete_sheet, check_sheets
from handlers.database import ProductRepository
from handlers.barcode_utils import image_reader
from handlers.photo import rebuild_search_index
from handlers.sizes import normis_size, malomerat
from handlers.storage import queue
from handlers.excel_reader import Sheet, get_unused_xlsx_sheets, update_database
from handlers.states import SheetStates

import config

router = Router()

logger = logging.getLogger(__name__)

product_repository = ProductRepository(
    config.PRODUCTS_DATABASE_PATH
)

@router.message(Command("start"))
async def start_cmd(message: types.Message):
    await message.answer("Бот успешно работает на данный момент!",  reply_markup=main_keyboard)


@router.message(Command("count"))
async def count_cmd(message: types.Message) -> None:
    await message.answer(
        f"С последней осечки введено <b>{queue.inp}</b> карточек,\n"
        f"Выведено <b>{queue.outp}</b> карточек, \n"
        f"В базе данных сейчас введено <b>{len(queue)}</b> карточек"
    )
    queue.reset_counters()


@router.message(Command("version"))
async def version_cmd(message: types.Message) -> None:
    await message.answer(config.BOT_VERSION)


@router.message(SheetStates.waiting_for_sheet_name)
async def process_sheet_name_cmd(message: types.Message, state: FSMContext):

    d = message.text.split("\n")
    sheet_name = d[0].strip()
    columns = d[1].split(" ")
    photo_column = int(columns[0])
    size_column = int(columns[1])

    add_sheet(Sheet(
        sheet_name,
        photo_column,
        size_column))

    await state.clear()
    await message.answer(f"Лист «{sheet_name}» добавлен")


@router.message(Command("delete_last_message"))
async def delete_last_message_cmd(message: types.Message) -> None:
    """Показывает пользователю фото первой карточки в очереди и удаляет её."""
    card = queue.peek_next()


@router.message(Command("delete_last_message"))
async def delete_last_message_cmd(message: types.Message) -> None:
    """Показывает пользователю фото первой карточки в очереди и удаляет её."""
    card = queue.peek_next()

    album_builder = MediaGroupBuilder(
        caption="Сообщение с данными фотографиями успешно удаленно "
                "из базы данных, при возможности перешлите данный оригинал разработчикам"
    )
    for ph in card[-1]:
        album_builder.add_photo(media=ph)

    await message.answer_media_group(media=album_builder.build())
    queue.pop_next()


@router.message(Command("clear"))
async def clear_data_cmd(message: types.Message) -> None:
    queue.clear()
    await message.answer("База данных успешно очищена")


@router.message(Command("print"))
async def output_cmd(message: types.Message) -> None:
    """
    Обрабатывает очередь карточек одну за другой:
      1. ищет штрихкод, перебирая фото карточки, пока не найдёт (или не кончатся фото);
      2. если карточка с разметкой размеров — строит текст с предупреждениями
         о несоответствии бирки заявленному размеру;
      3. если найден штрихкод — дописывает его код в подпись и убирает то фото
         с бирки из альбома;
      4. отправляет карточку пользователю альбомом и убирает её из очереди.
    Если где-то в процессе исключение — сообщаем и не трогаем оставшуюся очередь,
    чтобы можно было повторить /print или удалить сломанную карточку через
    /delete_last_message.
    """
    if len(queue) == 0:
        return

    try:
        for card in queue.all():

            print(card)

            # Ищем штрихкод, перебирая фото карточки по одному
            num_photo = 0
            barcode_data = None
            while barcode_data is None:
                barcode = await message.bot.get_file(card[-1][num_photo])
                barcode_bytes = await message.bot.download(barcode)
                barcode_data = image_reader(barcode_bytes)
                num_photo += 1
                if num_photo == len(card[-1]):
                    break

            if barcode_data is not None:
                # Фото со штрихкодом в сам альбом не идёт — код уже будет текстом в подписи
                card[-1].pop(num_photo - 1)

            if len(card) == 2:
                # Карточка без разметки размеров — подпись это просто исходный текст
                cap = " ".join(card[0])

            else:
                # Карточка с разметкой размеров — сверяем бирки с заявленным размером
                cap = ""
                cap += "\n\n<code>Здравствуйте! Там если что, не пугайтесь"

                sizes_on_tags, declared_sizes = card[0], card[1]
                for i in range(len(declared_sizes)):
                    seen = [normis_size(declared_sizes[i])]
                    for tag_size in sizes_on_tags[i]:
                        tag_size = normis_size(tag_size)
                        if tag_size not in seen:
                            cap += (f", у  по биркам размер {tag_size} написан, "
                                    f"но это {normis_size(declared_sizes[i])} "
                                    f"{malomerat(tag_size, normis_size(declared_sizes[i]))}")
                            seen.append(tag_size)

                if cap.count(" у ") == 1:
                    # Если предупреждение всего одно — убираем ведущую ", у ",
                    # чтобы фраза не начиналась с запятой
                    cap = cap[:50] + cap[53:]

                cap += "</code>"
                cap = card[2] + cap

            if barcode_data is not None:
                # bytes -> str: срезаем обёртку b'...' и ведущий не-цифровой символ, если он есть
                barcode_data = str(barcode_data)[2:-1]
                if str(barcode_data[0]) not in "0123456789":
                    barcode_data = barcode_data[1:]
                cap += f"\n\n<code>{barcode_data}</code>"

            album_builder = MediaGroupBuilder(caption=cap)
            for ph in card[-1]:
                album_builder.add_photo(media=ph)

            await message.answer_media_group(media=album_builder.build())

            queue.pop_next()
            queue.outp += 1

    except Exception:
        print("Исполнение прервано по неизвестной причине")
        await message.answer(
            "Исполнение прервано по неизвестной причине\n"
            "Попробуйте /print ещё раз; в случае если ошибка не проходит удалите первое в очереди"
            "сообщение с помощью /delete_last_message"
        )
    finally:
        await count_cmd(message)


@router.message(F.text.startswith("#"))
async def product_code_handler(message: types.Message):

    logger.info(f"Получен запрос на вывод товара под кодом \"{message.text}\"")
    product = product_repository.get(str(message.text))

    if product is None:
        await message.answer(
            "Товар с таким кодом не найден."
        )
        return

    if (
        product.image_path is None
        or not product.image_path.exists()
    ):
        await message.answer(
            product.card_text
        )
        return

    logger.info("Текст карточки: %r", product.card_text)
    await message.answer_photo(
        photo=FSInputFile(
            product.image_path
        ),
        caption=product.card_text,
    )


@router.message(Command("unused_sheets"))
async def unused_sheets_cmd(
    message: types.Message,
) -> None:
    try:
        unused_sheets = await asyncio.to_thread(
            get_unused_xlsx_sheets
        )
    except FileNotFoundError as error:
        await message.answer(str(error))
        return
    except Exception:
        logger.exception(
            "Не удалось получить список необрабатываемых листов"
        )
        await message.answer(
            "Не удалось прочитать список листов из XLSX."
        )
        return

    if not unused_sheets:
        await message.answer(
            "Все листы локального XLSX уже обрабатываются."
        )
        return

    sheet_list = "\n".join(
        f"• {sheet_name}"
        for sheet_name in unused_sheets
    )

    await message.answer(
        "<b>Необрабатываемые листы локального XLSX:</b>\n\n"
        f"{sheet_list}\n\n"
        f"Всего: <b>{len(unused_sheets)}</b>"
    )


def format_sheet_list(
    sheet_names: list[str],
) -> str:
    if not sheet_names:
        return "Нет"

    return "\n".join(
        f"• {html.escape(name)}"
        for name in sheet_names
    )


@router.message(Command("check_sheets"))
async def check_sheets_cmd(
    message: types.Message,
) -> None:
    await message.answer(
        "Проверяю локальный XLSX и Google Sheets..."
    )

    try:
        result = await asyncio.to_thread(
            check_sheets
        )
    except FileNotFoundError as error:
        await message.answer(
            html.escape(str(error))
        )
        return
    except Exception:
        logger.exception(
            "Не удалось проверить листы"
        )

        await message.answer(
            "Не удалось проверить листы."
        )
        return

    await message.answer(
        "<b>Сейчас обрабатываются:</b>\n"
        f"<code>{format_sheet_list(result.configured)}</code>\n\n"

        "<b>Есть в XLSX, но не обрабатываются:</b>\n"
        f"<code>{format_sheet_list(result.unused_in_xlsx)}</code>\n\n"

        "<b>Есть в Google Sheets, но не обрабатываются:</b>\n"
        f"<code>{format_sheet_list(result.unused_in_google)}</code>\n\n"
        
        "<b>Для работы с таблицами испульзуйте команды:</b>\n"
        "<code>/add_sheet</code> для добавления новой таблицы\n"
        "<code>/delete_sheet</code> для удаления уже существующей таблицы"
    )


@router.message(Command("delete_sheet"))
async def delete_sheet_cmd(
    message: types.Message,
    command: CommandObject,
) -> None:
    sheet_name = (
        command.args or ""
    ).strip()

    if not sheet_name:
        await message.answer(
            "Укажите название листа после команды.\n\n"
            "Пример:\n"
            "<code>/delete_sheet МАЙКИ (#G)</code>"
        )
        return

    try:
        was_deleted = await asyncio.to_thread(
            delete_sheet,
            sheet_name,
        )
    except Exception:
        logger.exception(
            "Не удалось удалить лист %r",
            sheet_name,
        )

        await message.answer(
            "Не удалось удалить лист."
        )
        return

    if not was_deleted:
        await message.answer(
            f"Лист «{html.escape(sheet_name)}» "
            "не найден среди обрабатываемых."
        )
        return

    await message.answer(
        f"Лист «{html.escape(sheet_name)}» "
        "удалён из списка обрабатываемых."
    )


@router.message(Command("add_sheet"))
async def add_sheet_cmd(
    message: types.Message,
    command: CommandObject,
) -> None:
    sheet_name = (
        command.args or ""
    ).strip()

    if not sheet_name:
        await message.answer(
            "Укажите название листа после команды и через пробелы первый "
            "порядковый номер столбца с фото и размером\n\n"
            "Пример:\n"
            "<code>/delete_sheet МАЙКИ (#G) 5 7</code>"
        )
        return

    try:
        sheet_name, photo_column_str, size_column_str = sheet_name.rsplit(" ", 2)
        photo_column = int(photo_column_str)
        size_column = int(size_column_str)
    except ValueError:
        await message.answer(
            "Не удалось разобрать команду. Формат:\n"
            "<code>/delete_sheet МАЙКИ (#G) 5 7</code>"
        )
        return

    logger.debug(f"sheet_name={sheet_name!r}, photo_column={photo_column}, size_column={size_column}")

    try:
        was_added = await asyncio.to_thread(
            add_sheet,
            Sheet(
                sheet_name,
                photo_column - 1,
                size_column - 1
            )
        )
    except Exception:
        logger.exception(
            "Не удалось добавить лист %r",
            sheet_name,
        )

        await message.answer(
            "Не удалось добавить лист."
        )
        return

    if not was_added:
        await message.answer(
            f"Лист «{html.escape(sheet_name)}» "
            "найден среди обрабатываемых."
        )
        return

    await message.answer(
        f"Лист «{html.escape(sheet_name)}» "
        " успешно добавлен."
    )
    try:
        await asyncio.to_thread(
            update_database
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


main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Вывести БД"), KeyboardButton(text="Найти размеры по коду")],
    ],
    resize_keyboard=True,
)

@router.message(F.text == "Вывести БД")
async def my_servers_handler(message: types.Message):
    ...