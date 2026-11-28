"""Независимые проверки математики, метаданных, SQLite и защищённой страницы."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from db import connect
from forecast import (MOSCOW, build_forecast, linear_forecast, metadata_path,
                      moscow_now, read_observation_start, save_observation_start)
from init_db import initialize


class MathTest(unittest.TestCase):
    def test_control_five(self):
        result = linear_forecast([4, 6, 5, 8, 12])
        self.assertAlmostEqual(result["a"], 1.8)
        self.assertAlmostEqual(result["b"], 1.6)
        self.assertEqual(result["values"], [12, 14, 16, 18, 20, 21, 23])
        self.assertAlmostEqual(result["raw"][0], 12.4)
        self.assertAlmostEqual(result["raw"][1], 14.2)

    def test_thirty_linear(self):
        result = linear_forecast([2 * x + 3 for x in range(1, 31)])
        self.assertEqual((result["a"], result["b"]), (2, 3))
        self.assertEqual(result["values"], [65, 67, 69, 71, 73, 75, 77])

    def test_negative_trend(self):
        result = linear_forecast([6, 4, 2, 0])
        self.assertTrue(all(v < 0 for v in result["raw"]))
        self.assertEqual(result["values"], [0] * 7)

    def test_zero_observations(self):
        self.assertEqual(linear_forecast([0] * 30)["values"], [0] * 7)
        self.assertEqual(linear_forecast([0, 2, 0])["a"], 0)

    def test_ties_to_even(self):
        # Этот ряд даёт a=0.5, b=0: x=5 -> 2.5 -> 2, x=7 -> 3.5 -> 4.
        self.assertEqual(linear_forecast([1, 0, 2, 2], 3)["values"], [2, 3, 4])

    def test_invalid_observations(self):
        for values in ([], [1], [True, 2], [-1, 2], [1.0, 2], [float("nan"), 2], [float("inf"), 2], ["1", 2]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                linear_forecast(values)

    def test_invalid_horizon(self):
        for value in (0, -1, True, 1.5, "7", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                linear_forecast([1, 2], value)

    def test_nonfinite_calculation(self):
        with self.assertRaises(ValueError):
            linear_forecast([10 ** 400, 2 * 10 ** 400])


class ForecastTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "shop.sqlite3"
        initialize(self.database)
        self.connection = connect(self.database)
        self.addCleanup(self.connection.close)
        self.today = moscow_now().date()
        self.app = create_app(dict(TESTING=True, SECRET_KEY="forecast-tests-" * 4,
                                   DATABASE=str(self.database)))
        self.client = self.app.test_client()

    def result(self, **kwargs):
        return build_forecast(self.connection, self.database, **kwargs)

    def authorize(self):
        # Проверяется существование записи admin; вход с паролем покрыт test_app.
        with self.client.session_transaction() as state:
            state["admin_id"] = 1

    def clear_orders(self):
        self.connection.execute("DELETE FROM order_items")
        self.connection.execute("DELETE FROM orders")

    def add_order(self, stamp, quantity, product=1):
        order = self.connection.execute(
            "INSERT INTO orders(customer_name,phone,created_at,total_amount) VALUES('Test','123',?,?)",
            (stamp, quantity)).lastrowid
        self.connection.execute(
            "INSERT INTO order_items(order_id,product_id,quantity,price) VALUES(?,?,?,1)",
            (order, product, quantity))

    def test_seed_history_zeros_hidden_and_sorting(self):
        result = self.result()
        self.assertEqual(len(result["history"]), 30)
        self.assertEqual(len(result["prediction"]), 7)
        self.assertEqual(sum(row["units"] == 0 for row in result["history"]), 5)
        self.assertEqual([r["day"] for r in result["history"]], sorted(r["day"] for r in result["history"]))
        total = self.connection.execute("SELECT SUM(quantity) FROM order_items").fetchone()[0]
        self.assertEqual(sum(r["units"] for r in result["history"]), total)
        before = result["model"]
        self.connection.execute("UPDATE products SET is_active=0")
        self.assertEqual(self.result()["model"], before)

    def test_sql_linear_thirty(self):
        self.clear_orders()
        for x in reversed(range(1, 31)):
            day = self.today - timedelta(days=31 - x)
            self.add_order(f"{day} 12:00:00", 2 * x + 3)
        self.assertEqual(self.result()["model"]["values"], list(range(65, 78, 2)))

    def test_moscow_day_boundaries(self):
        self.clear_orders()
        start = self.today - timedelta(days=30)
        self.add_order(f"{start - timedelta(days=1)} 23:59:59", 100)
        self.add_order(f"{start} 00:00:00", 2, 5)
        self.add_order(f"{self.today - timedelta(days=1)} 23:59:59", 3)
        self.add_order(f"{self.today} 00:00:00", 200)
        values = [r["units"] for r in self.result()["history"]]
        self.assertEqual(sum(values), 5)
        self.assertEqual((values[0], values[-1]), (2, 3))

    def test_no_orders_in_period(self):
        self.clear_orders()
        self.add_order(f"{self.today} 12:00:00", 1)
        result = self.result()
        self.assertIsNone(result["model"])
        self.assertTrue(all(r["units"] == 0 for r in result["history"]))
        self.assertIn("нет продаж", " ".join(result["messages"]))

    def test_missing_metadata_keeps_known_statistics(self):
        metadata_path(self.database).unlink()
        result = self.result()
        self.assertIsNone(result["model"])
        self.assertIsNone(result["history"][0]["units"])
        self.assertTrue(any(r["units"] for r in result["history"]))
        self.authorize()
        html = self.client.get("/admin/forecast").get_data(as_text=True)
        self.assertIn("Нет данных", html)
        self.assertIn("Дата начала наблюдения не подтверждена", html)

    def test_corrupt_metadata(self):
        for content in ("{", "[]", '{"version":2}', '{"version":1,"database":"wrong"}'):
            metadata_path(self.database).write_text(content, encoding="utf-8")
            self.assertIsNone(self.result()["model"])

    def test_insufficient_history(self):
        metadata_path(self.database).unlink()
        save_observation_start(self.database, self.today - timedelta(days=29))
        result = self.result()
        self.assertIsNone(result["model"])
        self.assertIsNone(result["history"][0]["units"])
        self.assertIn("Недостаточно истории", result["messages"][0])

    def test_metadata_read_failure(self):
        with patch("pathlib.Path.read_text", side_effect=PermissionError("test")):
            result = self.result()
        self.assertIsNone(result["model"])
        self.assertIsNone(result["history"][0]["units"])

    def test_metadata_never_overwritten(self):
        path = metadata_path(self.database)
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            save_observation_start(self.database, self.today)
        with self.assertRaises(FileExistsError):
            initialize(self.database)
        self.assertEqual(path.read_bytes(), before)

    def test_metadata_write_failure_preserves_db(self):
        target = self.database.with_name("failure.sqlite3")
        with patch("init_db.save_observation_start", side_effect=OSError("test")):
            with self.assertWarnsRegex(RuntimeWarning, "НЕ сохранена"):
                initialize(target)
        self.assertTrue(target.is_file())
        self.assertFalse(metadata_path(target).exists())
        self.assertIsNone(read_observation_start(target)[0])

    def test_empty_db_first_complete_day(self):
        for hour, expected in ((0, date(2026, 11, 28)), (12, date(2026, 11, 29))):
            target = self.database.with_name(f"empty-{hour}.sqlite3")
            with patch("init_db.moscow_now", return_value=datetime(2026, 11, 28, hour, tzinfo=MOSCOW)):
                initialize(target, seed=False)
            self.assertEqual(read_observation_start(target)[0], expected)
            db = connect(target)
            try:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
            finally:
                db.close()

    def test_orphan_metadata_blocks_new_database(self):
        target = self.database.with_name("orphan.sqlite3")
        save_observation_start(target, self.today)
        with self.assertRaises(FileExistsError):
            initialize(target)
        self.assertFalse(target.exists())

    def test_authorization_and_revocation(self):
        self.assertEqual(self.client.get("/admin/forecast").status_code, 302)
        self.authorize()
        self.assertEqual(self.client.get("/admin/forecast").status_code, 200)
        self.connection.execute("DELETE FROM admins")
        self.assertEqual(self.client.get("/admin/forecast").status_code, 302)

    def test_invalid_page_parameters(self):
        self.authorize()
        for query in ("horizon=0", "horizon=-1", "horizon=1.5", "horizon=8", "history_days=29",
                      "history_days=", "horizon=7&horizon=7", "today=2026-11-28", "horizon=1%20OR%201=1"):
            self.assertEqual(self.client.get("/admin/forecast?" + query).status_code, 400, query)
        self.assertEqual(self.client.get("/admin/forecast?history_days=30&horizon=7").status_code, 200)
        for value in (True, 0, -1, 1.5, "30"):
            with self.assertRaises(ValueError):
                self.result(history_days=value)

    def test_database_error_503(self):
        self.authorize()
        self.connection.execute("DROP TABLE order_items")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/admin/forecast")
        self.assertEqual(response.status_code, 503)
        self.assertIn("Ошибка базы данных", response.get_data(as_text=True))

    def test_server_tables_and_local_chart(self):
        self.authorize()
        response = self.client.get("/admin/forecast")
        html = response.get_data(as_text=True)
        self.assertEqual(html.count("data-day="), 37)
        self.assertIn("/static/vendor/chart.umd.js", html)
        self.assertIn("/static/forecast.js", html)
        self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])

    def test_order_refresh_after_day_completion(self):
        self.authorize()
        before = self.result()
        self.client.get("/cart")
        with self.client.session_transaction() as state:
            token = state["csrf_token"]
        self.assertEqual(self.client.post("/cart/add/1", data={"quantity": "2", "csrf_token": token}).status_code, 302)
        self.assertEqual(self.client.post("/checkout", data={"customer_name": "Test Buyer",
                         "phone": "+79001234567", "csrf_token": token}).status_code, 302)
        # Текущий день не входит в обучение, даже после нового заказа.
        self.assertEqual(self.result()["model"], before["model"])
        tomorrow = self.today + timedelta(days=1)
        with patch("forecast.moscow_now", return_value=datetime.combine(tomorrow, datetime.min.time(), MOSCOW)):
            after = self.result()
            html = self.client.get("/admin/forecast").get_data(as_text=True)
        self.assertEqual(after["history"][-1]["units"], 2)
        self.assertNotEqual(after["model"], before["model"])
        self.assertIn(f'data-day="{self.today}" data-units="2"', html)


if __name__ == "__main__":
    unittest.main()
