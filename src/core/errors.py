"""Typed errors. Core raises these; adapters map them to exit codes or HTTP
statuses. Core never chooses either.
"""

from __future__ import annotations


class CoreError(Exception):
    """Base for everything this package raises deliberately."""


class NotFound(CoreError):
    """A requested id does not exist. CLI: exit 2. HTTP: 404."""


class SearchError(CoreError):
    """A query could not be answered -- bad parameters, or the database is
    unreachable. CLI: exit 1. HTTP: 503 for unavailable, 400 for bad input."""


class Unavailable(SearchError):
    """The database is unreachable. HTTP: 503."""


class IndexError_(CoreError):
    """Writing to the index failed in a way the caller must know about.

    Named with a trailing underscore so it cannot shadow the builtin
    `IndexError` at a call site that does `from .errors import *`.
    """


class IngestionCancelled(CoreError):
    """The user stopped ingestion; this is not a processing failure."""
