"""Shared SQLite connection and transaction boundary for local repositories."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(slots=True)
class SqliteTransactionManager:
    connection: sqlite3.Connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()

    def commit(self) -> None:
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()


class SqliteRepository:
    def __init__(self, transactions: SqliteTransactionManager) -> None:
        self._transactions = transactions

    @property
    def connection(self) -> sqlite3.Connection:
        return self._transactions.connection

    @property
    def transaction_manager(self) -> SqliteTransactionManager:
        return self._transactions

    def commit(self) -> None:
        self._transactions.commit()
