"""Однократная инициализация новой базы неизменёнными SQL-скриптами."""
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile
import warnings
from datetime import date, time, timedelta

from db import connect
from forecast import metadata_path, moscow_now, save_observation_start

ROOT = Path(__file__).resolve().parent


def initialize(destination, seed=True):
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError("База уже существует; данные сохранены. Выберите новый путь.")
    if metadata_path(destination).exists():
        raise FileExistsError("Для пути остались метаданные другой базы. Выберите новый путь.")

    # Скрипты содержат собственные COMMIT. Выполняем их в отдельном файле,
    # чтобы ошибка seed не оставила пользователю наполовину готовую базу.
    handle, temporary = tempfile.mkstemp(dir=destination.parent, suffix=".tmp")
    os.close(handle)
    connection = connect(temporary)
    try:
        # Границы берём у тех же часов SQLite, которыми пользуется неизменённый seed.
        seed_day = connection.execute("SELECT date('now', '+3 hours')").fetchone()[0]
        for name in (("schema.sql", "seed.sql") if seed else ("schema.sql",)):
            connection.executescript((ROOT / name).read_text(encoding="utf-8-sig"))
        if seed and seed_day != connection.execute("SELECT date('now', '+3 hours')").fetchone()[0]:
            raise sqlite3.IntegrityError("Во время seed наступила московская полночь. Повторите запуск.")
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.IntegrityError("Ошибка целостности базы")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise sqlite3.IntegrityError("Нарушены внешние ключи")
        connection.close()
        # Windows rename не заменяет существующий файл; на POSIX используем
        # создание ссылки с той же гарантией отказа при существующем назначении.
        if os.name == "nt":
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
        # Метаданные создаются только после успешной публикации новой БД.
        now = moscow_now()
        start = (date.fromisoformat(seed_day) - timedelta(days=30) if seed else
                 now.date() + timedelta(days=now.time() != time.min))
        try:
            save_observation_start(destination, start)
        except OSError as error:
            warnings.warn("База создана, но дата наблюдения НЕ сохранена. "
                          "Прогноз недоступен; подтвердите дату по README. " + str(error),
                          RuntimeWarning)
    finally:
        connection.close()
        Path(temporary).unlink(missing_ok=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=str(ROOT / "instance" / "techshop.sqlite3"))
    parser.add_argument("--empty", action="store_true", help="Только схема, без демонстрационных данных")
    args = parser.parse_args()
    try:
        print("Создана база:", initialize(args.database, seed=not args.empty))
    except (OSError, sqlite3.Error) as error:
        parser.exit(1, f"Инициализация не выполнена: {error}\n")
