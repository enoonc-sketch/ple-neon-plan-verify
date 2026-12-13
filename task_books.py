"""Compatibility shim: the task books live in :mod:`ple.task_books` now.

Kept so anything importing the old top-level ``task_books`` module keeps
working. New code should import ``ple.task_books`` directly.
"""

from ple.task_books import BOOKS, GUARD, load_book, match_book

__all__ = ["BOOKS", "GUARD", "load_book", "match_book"]
