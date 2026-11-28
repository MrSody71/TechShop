"""История количества продаж и обычная линейная регрессия; только stdlib."""
from datetime import date, datetime, time, timedelta, timezone
import argparse
import json
import math
import os
from pathlib import Path
import tempfile

MOSCOW = timezone(timedelta(hours=3))
HISTORY_DAYS, FORECAST_DAYS = 30, 7


def moscow_now():
    """Единые часы независимо от часового пояса операционной системы."""
    return datetime.now(MOSCOW)


def positive_integer(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Периоды должны быть положительными целыми числами.")


def linear_forecast(observations, horizon=7):
    """OLS для x=1..n; контрольные наборы могут иметь длину, отличную от 30."""
    positive_integer(horizon)
    values = list(observations)
    n = len(values)
    if n < 2:
        raise ValueError("Для регрессии нужны минимум два наблюдения.")
    if any(type(y) is not int or y < 0 for y in values):
        raise ValueError("Наблюдения должны быть неотрицательными целыми числами.")
    # Суммы считаются целыми числами Python без промежуточной потери точности.
    sx = n * (n + 1) // 2
    sxx = n * (n + 1) * (2 * n + 1) // 6
    sy = sum(values)
    sxy = sum(x * y for x, y in enumerate(values, 1))
    denominator = n * sxx - sx * sx
    if denominator <= 0:
        raise ValueError("Невозможно рассчитать регрессию: нулевой знаменатель.")
    try:
        a = (n * sxy - sx * sy) / denominator
        b = (sy - a * sx) / n
        raw = [a * x + b for x in range(n + 1, n + horizon + 1)]
        if not all(math.isfinite(v) for v in [a, b, *raw]):
            raise ValueError("Результат вычислений не является конечным числом.")
    except OverflowError as error:
        raise ValueError("Наблюдения слишком велики для конечного расчёта.") from error
    # round использует ties-to-even; отрицательные количества заменяем нулём.
    return dict(a=a, b=b, raw=raw, values=[max(0, round(v)) for v in raw])


def metadata_path(database):
    """Файл рядом с конкретной БД (обычно instance), а не общий для приложения."""
    path = Path(database).resolve()
    return path.with_name(path.name + ".forecast.json")


def save_observation_start(database, start):
    """Публикуем полный JSON без перезаписи; ошибка не подтверждает историю."""
    if type(start) is not date:
        raise ValueError("Дата начала должна быть календарной датой.")
    target = metadata_path(database)
    payload = dict(version=1, database=Path(database).resolve().name,
                   observation_start=start.isoformat(), timezone="UTC+03:00")
    # Временный файл и эксклюзивная публикация исключают частично записанный JSON.
    handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=".forecast.tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            os.rename(temporary, target)
        else:
            os.link(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target


def read_observation_start(database):
    """Не используем первый заказ или дату файла как доказательство наблюдения."""
    try:
        payload = json.loads(metadata_path(database).read_text(encoding="utf-8"))
        if (not isinstance(payload, dict) or payload.get("version") != 1
                or payload.get("database") != Path(database).resolve().name
                or payload.get("timezone") != "UTC+03:00"):
            raise ValueError("Неверный формат метаданных.")
        start = date.fromisoformat(payload["observation_start"])
        if start.isoformat() != payload["observation_start"]:
            raise ValueError("Неверный формат даты.")
        return start, None
    except (OSError, ValueError, KeyError, TypeError):
        return None, ("Дата начала наблюдения не подтверждена: файл метаданных отсутствует, "
                      "недоступен или повреждён. Укажите подтверждённую дату по README.")


def build_forecast(connection, database, today=None, history_days=30, horizon=7):
    """Читаем БД заново при каждом запросе; неизвестные дни представлены None."""
    positive_integer(history_days)
    positive_integer(horizon)
    if (history_days, horizon) != (HISTORY_DAYS, FORECAST_DAYS):
        raise ValueError("Для страницы согласованы только 30 дней истории и 7 дней прогноза.")
    today = moscow_now().date() if today is None else today
    if type(today) is not date:
        raise ValueError("Некорректная дата расчёта.")
    try:
        start = today - timedelta(days=history_days)
        future = [today + timedelta(days=i) for i in range(horizon)]
    except OverflowError as error:
        raise ValueError("Период выходит за диапазон календаря.") from error
    observed, metadata_error = read_observation_start(database)
    # created_at уже содержит московское время: повторный сдвиг на +3 не нужен.
    # Не соединяем products: скрытие товара не должно исключать его продажи.
    rows = connection.execute(
        "SELECT substr(o.created_at, 1, 10) AS day, SUM(i.quantity) AS units "
        "FROM orders o JOIN order_items i ON i.order_id = o.id "
        "WHERE o.created_at >= ? AND o.created_at < ? "
        "GROUP BY substr(o.created_at, 1, 10) ORDER BY day",
        (start.isoformat() + " 00:00:00", today.isoformat() + " 00:00:00")).fetchall()
    daily = {row["day"]: row["units"] for row in rows}
    if any(type(v) is not int or v < 0 for v in daily.values()):
        raise ValueError("История содержит некорректное количество продаж.")
    history = []
    for index in range(history_days):
        day = start + timedelta(days=index)
        confirmed = observed is not None and day >= observed
        # Известная сумма сохраняется даже за день с неподтверждённой полнотой.
        units = daily.get(day.isoformat(), 0 if confirmed else None)
        history.append(dict(day=day.isoformat(), units=units, confirmed=confirmed))
    messages = []
    if metadata_error:
        messages.append(metadata_error)
    elif observed > start:
        messages.append("Недостаточно истории: необходимы 30 полностью наблюдаемых дней. "
                        f"Начало наблюдения: {observed.isoformat()}.")
    if not rows:
        messages.append("В анализируемом периоде нет продаж (заказов с позициями). "
                        "Прогноз не рассчитывается.")
    result = None
    if not messages:
        result = linear_forecast([row["units"] for row in history], horizon)
    prediction = [] if result is None else [
        dict(day=day.isoformat(), units=value)
        for day, value in zip(future, result["values"])]
    return dict(history=history, prediction=prediction, model=result,
                messages=messages, start=start, today=today,
                observation_start=observed, history_days=history_days, horizon=horizon)


def main():
    """Явное подтверждение оператором даты для существующей базы."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--confirm-start", required=True, metavar="YYYY-MM-DD")
    args = parser.parse_args()
    try:
        if not Path(args.database).is_file():
            raise ValueError("Указанная база не существует.")
        start = date.fromisoformat(args.confirm_start)
        if start.isoformat() != args.confirm_start or start > moscow_now().date():
            raise ValueError("Нужна подтверждённая дата не позднее сегодняшней.")
        print("Сохранено:", save_observation_start(args.database, start))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Дата не сохранена: {error}\n")


if __name__ == "__main__":
    main()
