"""Общая настройка логирования через rich."""

import logging
import sys

from rich.console import Console
from rich.logging import RichHandler


# На Windows консоль может быть в cp1251 — переключаем stdout/stderr на utf-8.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

console = Console(force_terminal=True, legacy_windows=False)


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[
            RichHandler(
                console=console,
                show_path=False,
                rich_tracebacks=True,
                markup=True,
            )
        ],
    )


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
