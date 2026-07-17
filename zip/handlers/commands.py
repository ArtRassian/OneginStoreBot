"""
Обработчики команд бота: /start, /count, /version, /clear,
/delete_last_message, и главная — /print, которая собирает и отправляет
карточки товаров из очереди (storage.queue).
"""

from aiogram import Router, types
from aiogram.filters import Command
from aiogram.utils.media_group import MediaGroupBuilder

from handlers.barcode_utils import image_reader
from config import BOT_VERSION
from handlers.sizes import normis_size, malomerat
from handlers.storage import queue

router = Router()


@router.message(Command("start"))
async def start_cmd(message: types.Message) -> None:
    await message.answer("Бот успешно работает на данный момент!")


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
    await message.answer(BOT_VERSION)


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


@router.message(Command("read"))
async def read_xlxs_file(message: types.Message) -> None:
    path = "data/"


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
