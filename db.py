"""Подключение SQLite на время запроса; соединения не разделяются между запросами."""
import sqlite3

from flask import current_app, g


def connect(path):
    # Управляем транзакциями явно, включая блокировку при оформлении заказа.
    connection = sqlite3.connect(path, timeout=5, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(error=None):
    connection = g.pop("db", None)
    if connection is not None:
        # Незавершённая транзакция не должна переживать завершение запроса.
        if connection.in_transaction:
            connection.rollback()
        connection.close()
