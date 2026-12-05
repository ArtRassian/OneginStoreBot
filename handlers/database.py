from __future__ import annotations

import asyncio
import io
import json
import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import config
from handlers import excel_reader
from handlers.embedding import ProductSearchIndex

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class Product:
    code: str
    sizes: dict[str, int]
    image_path: Path | None = None
    embedding: np.ndarray | None = None

    @property
    def available_sizes(self) -> dict[str, int]:
        return {
            size: quantity
            for size, quantity in self.sizes.items()
            if quantity > 0
        }

    @property
    def available_size_count(self) -> int:
        return len(self.available_sizes)

    @property
    def total_quantity(self) -> int:
        return sum(self.available_sizes.values())

    @property
    def card_text(self) -> str:
        if not self.available_sizes:
            sizes_text = "Нет размеров в наличии"
        else:
            sizes_text = "\n".join(
                f"• <b>{size}</b>: {quantity} шт."
                for size, quantity in self.available_sizes.items()
            )

        return (
            f"<b>Артикул:</b> <code>{self.code}</code>\n\n"
            f"<b>Размеры в наличии:</b>\n"
            f"{sizes_text}"
        )


class ProductRepository:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        self._initialize_database()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """
        Открывает соединение, фиксирует изменения (или откатывает их при
        ошибке) и всегда закрывает соединение — в отличие от обычного
        `with sqlite3.connect(...)`, который его не закрывает.
        """
        connection = sqlite3.connect(
            self.database_path,
            timeout=30,
        )
        connection.row_factory = sqlite3.Row

        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    code TEXT PRIMARY KEY,
                    sizes_json TEXT NOT NULL DEFAULT '{}',
                    image_path TEXT,
                    embedding BLOB,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_products_code
                ON products(code)
                """
            )

    @staticmethod
    def _normalize_code(value: str) -> str:
         return excel_reader.normalize_product_code(value)

    @staticmethod
    def _embedding_to_bytes(
        embedding: np.ndarray | None,
    ) -> bytes | None:
        if embedding is None:
            return None

        buffer = io.BytesIO()

        np.save(
            buffer,
            np.asarray(
                embedding,
                dtype=np.float32,
            ),
            allow_pickle=False,
        )

        return buffer.getvalue()

    @staticmethod
    def _embedding_from_bytes(
        data: bytes | None,
    ) -> np.ndarray | None:
        if data is None:
            return None

        buffer = io.BytesIO(data)

        return np.load(
            buffer,
            allow_pickle=False,
        ).astype(np.float32)

    @staticmethod
    def _normalize_sizes(
        sizes: dict[str, int] | None,
    ) -> dict[str, int]:
        if not sizes:
            return {}

        result: dict[str, int] = {}

        for raw_size, raw_quantity in sizes.items():
            size = str(raw_size).strip()

            if not size:
                continue

            try:
                quantity = int(raw_quantity)
            except (TypeError, ValueError):
                continue

            result[size] = max(quantity, 0)

        return result

    def save(self, product: Product) -> None:
        """
        Полностью добавляет или обновляет товар.
        """
        code = self._normalize_code(product.code)

        if not code:
            raise ValueError("Код товара не может быть пустым")

        sizes = self._normalize_sizes(product.sizes)

        # Храним только имя файла — путь пересобирается при чтении
        # из текущего PRODUCT_IMAGES_DIR, чтобы БД была переносимой
        # между машинами (см. _row_to_product).
        image_filename = (
            Path(product.image_path).name
            if product.image_path is not None
            else None
        )

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO products (
                    code,
                    sizes_json,
                    image_path,
                    embedding,
                    updated_at
                )
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)

                ON CONFLICT(code) DO UPDATE SET
                    sizes_json = excluded.sizes_json,
                    image_path = excluded.image_path,
                    embedding = excluded.embedding,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    code,
                    json.dumps(
                        sizes,
                        ensure_ascii=False,
                    ),
                    image_filename,
                    self._embedding_to_bytes(
                        product.embedding
                    ),
                ),
            )

    def save_image_and_embedding(
            self,
            code: str,
            image_path: str | Path,
            embedding: np.ndarray,
    ) -> None:
        normalized_code = self._normalize_code(code)
        if not normalized_code:
            raise ValueError("Код товара не может быть пустым")

        # Храним только имя файла — путь пересобирается при чтении
        # из текущего PRODUCT_IMAGES_DIR, чтобы БД была переносимой.
        filename = Path(image_path).name

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO products (
                    code, sizes_json, image_path, embedding, updated_at
                )
                VALUES (?, '{}', ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(code) DO UPDATE SET
                    image_path = excluded.image_path,
                    embedding = excluded.embedding,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    normalized_code,
                    filename,
                    self._embedding_to_bytes(embedding),
                ),
            )

    def update_sizes(
        self,
        code: str,
        sizes: dict[str, int],
    ) -> bool:
        """
        Обновляет только размеры товара.
        """
        normalized_code = self._normalize_code(code)
        normalized_sizes = self._normalize_sizes(sizes)

        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE products
                SET sizes_json = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE code = ?
                """,
                (
                    json.dumps(
                        normalized_sizes,
                        ensure_ascii=False,
                    ),
                    normalized_code,
                ),
            )

        return cursor.rowcount > 0

    def update_sizes_many(
        self,
        items: Iterable[tuple[str, dict[str, int]]],
    ) -> tuple[int, list[str]]:
        """
        Обновляет размеры многих товаров в одной транзакции
        (вместо отдельного соединения на каждый товар).

        Возвращает (сколько товаров обновлено, коды, которых нет в БД).
        """
        updated = 0
        missing: list[str] = []

        with self._connect() as connection:
            for code, sizes in items:
                normalized_code = self._normalize_code(code)
                cursor = connection.execute(
                    """
                    UPDATE products
                    SET sizes_json = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE code = ?
                    """,
                    (
                        json.dumps(
                            self._normalize_sizes(sizes),
                            ensure_ascii=False,
                        ),
                        normalized_code,
                    ),
                )

                if cursor.rowcount > 0:
                    updated += 1
                else:
                    missing.append(code)

        return updated, missing

    def get(self, code: str) -> Product | None:
        normalized_code = self._normalize_code(code)

        if not normalized_code:
            return None

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    code,
                    sizes_json,
                    image_path,
                    embedding
                FROM products
                WHERE code = ?
                """,
                (normalized_code,),
            ).fetchone()

        if row is None:
            return None

        return self._row_to_product(row)

    def contains(self, code: str) -> bool:
        normalized_code = self._normalize_code(code)

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM products
                WHERE code = ?
                LIMIT 1
                """,
                (normalized_code,),
            ).fetchone()

        return row is not None

    def delete(self, code: str) -> bool:
        normalized_code = self._normalize_code(code)

        with self._connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM products
                WHERE code = ?
                """,
                (normalized_code,),
            )

        return cursor.rowcount > 0

    def count(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS product_count
                FROM products
                """
            ).fetchone()

        return int(row["product_count"])

    def iter_all(self) -> Iterator:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    code,
                    sizes_json,
                    image_path,
                    embedding
                FROM products
                ORDER BY code
                """
            ).fetchall()

        for row in rows:
            yield self._row_to_product(row)

    def clear(self) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM products"
            )

    def _row_to_product(
            self,
            row: sqlite3.Row,
    ) -> Product:
        raw_sizes = json.loads(
            row["sizes_json"] or "{}"
        )

        stored_path = row["image_path"]
        image_path: Path | None = None

        if stored_path:
            # Берём только имя файла — старые записи хранят абсолютный
            # путь с другой машины, новые хранят только имя.
            # Полный путь всегда пересобираем из текущей конфигурации.
            filename = Path(stored_path).name
            candidate = config.PRODUCT_IMAGES_DIR / filename
            if candidate.is_file():
                image_path = candidate

        return Product(
            code=row["code"],
            sizes=self._normalize_sizes(raw_sizes),
            image_path=image_path,
            embedding=self._embedding_from_bytes(
                row["embedding"]
            ),
        )

    def get_all_codes(self) -> set[str]:
        """Возвращает множество всех кодов, сохранённых в БД."""
        with self._connect() as connection:
            rows = connection.execute("SELECT code FROM products").fetchall()
        return {row["code"] for row in rows}


repository = ProductRepository(
    config.PRODUCTS_DATABASE_PATH
)

search_index = ProductSearchIndex(
    repository=repository
)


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
        await asyncio.to_thread(
            rebuild_search_index
        )

    except Exception:
        logger.exception(
            "Не удалось построить поисковый индекс"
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