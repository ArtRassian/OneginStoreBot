# OneginStoreBot

Telegram-бот склада: поиск товара по фото (open_clip + FAISS), остатки из Google Sheets,
обрезка штрихкодов и QR-кодов.

**Правило для фото:** если на фото найден штрихкод или QR, бот его только обрезает (3:2) и
никогда не ищет по базе, даже если у фото есть подпись. Поиск товара запускается только для
фото с подписью, на которых кода нет. Фото без подписи и без кода обрезается по центру.

## Запуск в GitHub Actions (по требованию, с телефона)

1. **Settings → Secrets and variables → Actions → New repository secret:**
   - `BOT_TOKEN` — токен бота;
   - `GOOGLE_SPREADSHEET_ID` — id Google-таблицы;
   - `GOOGLE_API_JSON` — содержимое файла ключа сервисного аккаунта целиком;
   - `HF_TOKEN` — необязательно, только если модель Hugging Face закрытая.
2. Папка `data/` должна быть в репозитории: `products.db`, `product_images/`, XLSX «НАЛИЧИЕ ТОВАРА»,
   `sheets.dat`. Файл ключа Google (`data/*.json`) в репозиторий **не коммитить**: он в `.gitignore`.
3. Приложение GitHub → репозиторий → **Actions → Run bot → Run workflow**. Можно указать,
   сколько минут бот должен работать. Готовность видна по строке «Бот запущен и готов к работе».
4. Остановить раньше: открыть запуск и нажать **Cancel workflow**.

Состояние между запусками:

- `data/sheets.dat` (список листов, меняется командами `/add_sheet`, `/delete_sheet`) workflow
  сам коммитит обратно в репозиторий после остановки.
- Опция **save_data** при запуске дополнительно сохраняет `products.db` и `product_images/`.
- Очередь карточек (`/print`, `/count`) хранится в памяти и между запусками не сохраняется.

## Локальный запуск

```bash
pip install torch torchvision
pip install -r requirements.txt
sudo apt install libzbar0        # для pyzbar (Linux)
cp .env.example .env             # заполнить токен и id таблицы
python main.py
```

## Настройки (переменные окружения / `.env`)

| Переменная | Назначение |
|---|---|
| `BOT_TOKEN_TEST` или `BOT_TOKEN` | токен бота (приоритет у `BOT_TOKEN_TEST`) |
| `GOOGLE_SPREADSHEET_ID` | id Google-таблицы |
| `LOG_LEVEL` | `DEBUG` / `INFO` (по умолчанию) / `WARNING` / `ERROR` |
| `DROP_PENDING_UPDATES` | `true` — не обрабатывать сообщения, накопившиеся, пока бот был выключен |
| `NO_COLOR` / `FORCE_COLOR` | выключить / принудительно включить цвета в логах |

## Структура

- `main.py` — точка входа; `config.py` — настройки; `logging_setup.py` — логирование.
- `handlers/` — `photo.py`, `album.py`, `commands.py` (хендлеры), `database.py` (SQLite + FAISS),
  `embedding.py` (модель и поиск), `excel_reader.py` и `Sheets.py` (XLSX и Google Sheets).
