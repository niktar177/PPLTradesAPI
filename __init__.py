"""
PPLTradesAPI — публичный вход в библиотеку.
PPLTradesAPI — public entry point.

Реэкспорт из ядра, чтобы работало:
    from PPLTradesAPI import get_pplt, set_base
    from PPLTradesAPI import CloudflareBlockedError, RateLimitError
"""

from .core.pplt import *  # noqa: F401,F403в