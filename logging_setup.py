"""
Единая настройка логирования.

Уровень задаётся переменной окружения LOG_LEVEL (DEBUG, INFO, WARNING, ERROR),
по умолчанию INFO. Цвета включаются, если вывод идёт в терминал, в GitHub Actions
или задана FORCE_COLOR; переменная NO_COLOR их отключает.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Библиотеки, чьи INFO/DEBUG-сообщения только засоряют вывод.
_NOISY_LOGGERS = (
    "PIL",
    "asyncio",
    "faiss",
    "google_auth_httplib2",
    "googleapiclient.discovery_cache",
    "httpcore",
    "httpx",
    "huggingface_hub",
    "open_clip",
    "transformers",
    "urllib3",
)


def _resolve_level() -> int:
    name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = logging.getLevelName(name)
    return level if isinstance(level, int) else logging.INFO


def _use_colors(stream) -> bool:
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR") or os.getenv("GITHUB_ACTIONS"):
        return True
    return bool(getattr(stream, "isatty", lambda: False)())


def _build_formatter(stream) -> logging.Formatter:
    if _use_colors(stream):
        try:
            import colorlog
        except ImportError:
            pass
        else:
            return colorlog.ColoredFormatter(
                "%(asctime)s | %(log_color)s%(levelname)-8s%(reset)s | %(name)s | %(message)s",
                datefmt=DATE_FORMAT,
                log_colors={
                    "DEBUG": "cyan",
                    "INFO": "green",
                    "WARNING": "yellow",
                    "ERROR": "red",
                    "CRITICAL": "bold_red",
                },
            )
    return logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)


class _DropRootChatter(logging.Filter):
    """
    open_clip пишет подробности загрузки модели прямо в корневой логгер
    (`logging.info(...)`), из-за чего в логе появляются строки `| root |`.
    Скрываем их ниже WARNING, пока включён не DEBUG.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return not (
            record.name == "root"
            and record.levelno < logging.WARNING
            and logging.getLogger().level > logging.DEBUG
        )


def setup_logging() -> None:
    """Настраивает корневой логгер. Безопасно вызывать повторно."""
    stream = sys.stdout
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_build_formatter(stream))
    handler.addFilter(_DropRootChatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(_resolve_level())

    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    # Предупреждения warnings.warn() пишем в лог, а не в stderr.
    logging.captureWarnings(True)

    # Необработанные исключения тоже должны попадать в лог с traceback.
    def _log_uncaught(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.getLogger("uncaught").critical(
            "Необработанное исключение", exc_info=(exc_type, exc, tb)
        )

    sys.excepthook = _log_uncaught


@contextmanager
def timed(logger: logging.Logger, label: str) -> Iterator[None]:
    """Логирует начало и длительность этапа: `with timed(logger, "Загрузка"): ...`"""
    logger.info("%s...", label)
    started = time.perf_counter()
    try:
        yield
    except Exception:
        logger.error("%s: ошибка через %.1f с", label, time.perf_counter() - started)
        raise
    logger.info("%s: готово за %.1f с", label, time.perf_counter() - started)
