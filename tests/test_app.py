"""Интеграционные проверки на точных SQL и отдельной временной базе каждого теста."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import io
from pathlib import Path
import sqlite3
import struct
import tempfile
import threading
import unittest
import zlib

from app import CATEGORIES, MOSCOW, clean_png, create_app
from db import connect
from init_db import ROOT, initialize


def png():
    parts = [b"\x89PNG\r\n\x1a\n"]
    for kind, payload in ((b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)),
                          (b"IDAT", zlib.compress(b"\x00\xff\x00\x00")), (b"IEND", b"")):
        parts.append(struct.pack(">I", len(payload)) + kind + payload
                     + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff))
    return b"".join(parts)


class ShopTest(unittest.TestCase):
    def setUp(self):
        # Изолируем файлы, базу и cookie, чтобы тесты не зависели друг от друга.
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.database = self.directory / "test.sqlite3"
        initialize(self.database)
        self.app = create_app(dict(TESTING=True, SECRET_KEY="test-only-" * 5,
                                   DATABASE=str(self.database),
                                   UPLOAD_FOLDER=str(self.directory / "uploads")))
        self.client = self.app.test_client()

    def sql(self, query, values=()):
        # Контрольные чтения выполняются отдельным реальным соединением SQLite.
        connection = connect(self.database)
        try:
            return connection.execute(query, values).fetchall()
        finally:
            connection.close()

    def post(self, path, data=None, client=None):
        client = client or self.client
        client.get("/admin/login")
        with client.session_transaction() as state:
            token = state["csrf_token"]
        response = client.post(path, data={**(data or {}), "csrf_token": token})
        # Большие multipart-запросы тестового клиента используют временный поток.
        response.request.environ["wsgi.input"].close()
        return response

    def login(self):
        response = self.post("/admin/login", dict(username="admin", password="TechShop-Demo-2026!"))
        self.assertEqual(response.status_code, 302)

    def add(self, product=1, quantity="1", client=None):
        return self.post(f"/cart/add/{product}", dict(quantity=quantity), client)

    def checkout(self, client=None, **changes):
        return self.post("/checkout", dict(customer_name="Иван Петров", phone="+7 (900) 123-45-67", **changes), client)

    def form(self, **changes):
        return dict(dict(name="Тестовый товар", category=CATEGORIES[0], description="Описание",
                         price="12345", stock="7", is_active="1"), **changes)

    def test_seed_and_integrity(self):
        # Проверяем исправленный seed и связи после фактического выполнения SQL.
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 50)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM order_items")[0][0], 100)
        self.assertEqual(self.sql("SELECT category FROM products WHERE id=6")[0][0], "Материнские платы")
        self.assertEqual(self.sql("PRAGMA integrity_check")[0][0], "ok")
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.sql("SELECT COUNT(DISTINCT date(created_at)) FROM orders")[0][0], 25)

    def test_initialization_repeat_preserves_bytes(self):
        # Повторные команды должны отказывать, сохраняя существующие данные.
        original = self.database.read_bytes()
        with self.assertRaises(FileExistsError):
            initialize(self.database)
        self.assertEqual(self.database.read_bytes(), original)
        connection = connect(self.database)
        try:
            with self.assertRaises(sqlite3.Error):
                connection.executescript((ROOT / "seed.sql").read_text(encoding="utf-8-sig"))
            connection.rollback()
        finally:
            connection.close()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 50)

    def test_foreign_keys_on_every_connection(self):
        # PRAGMA действует на соединение, поэтому одной проверки запуска недостаточно.
        for _ in range(2):
            self.assertEqual(self.sql("PRAGMA foreign_keys")[0][0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("INSERT INTO order_items(order_id,product_id,quantity,price) VALUES(99999,1,1,1)")

    def test_catalog_filter_hidden_zero_stock(self):
        # Нулевой остаток и скрытый товар имеют разные правила видимости.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Материнская плата B550", html)
        self.assertNotIn("Блок питания 650 Вт", html)
        filtered = self.client.get("/", query_string={"category": "Процессоры"}).get_data(as_text=True)
        self.assertIn("AMD Ryzen", filtered)
        self.assertNotIn("GeForce", filtered)
        self.assertEqual(self.client.get("/product/5").status_code, 404)
        self.assertEqual(self.client.get("/product/999").status_code, 404)
        self.assertIn("Нет в наличии", self.client.get("/product/6").get_data(as_text=True))
        self.assertEqual(self.client.get("/?category=unknown").status_code, 400)

    def test_cart_add_update_remove(self):
        # Проверяем накопление количества и отсутствие цен внутри cookie корзины.
        self.assertEqual(self.add(quantity="2").status_code, 302)
        self.add(quantity="3")
        with self.client.session_transaction() as state:
            self.assertEqual(state["cart"], {"1": 5})
        self.assertEqual(self.post("/cart/update/1", dict(quantity="2")).status_code, 302)
        self.assertEqual(self.client.get("/cart").status_code, 200)
        self.post("/cart/remove/1")
        self.post("/cart/remove/1")
        with self.client.session_transaction() as state:
            self.assertEqual(state["cart"], {})

    def test_invalid_quantity_and_unavailable_products(self):
        # Проверки сервера должны работать и при обходе ограничений HTML-формы.
        for value in ("0", "-1", "1.5", "1e2", "", "99999999999999999999", "10001"):
            self.assertEqual(self.add(quantity=value).status_code, 400, value)
        for product in (5, 6, 999):
            self.assertEqual(self.add(product).status_code, 400)
        self.assertEqual(self.post("/cart/update/1", dict(quantity="1")).status_code, 404)

    def test_checkout_current_price_history_and_moscow(self):
        # Цена меняется между добавлением и заказом, затем ещё раз после заказа.
        old_stock = self.sql("SELECT stock FROM products WHERE id=1")[0][0]
        self.add(quantity="2")
        self.sql("UPDATE products SET price=12345 WHERE id=1")
        self.assertEqual(self.client.get("/checkout").status_code, 200)
        before = datetime.now(MOSCOW).replace(tzinfo=None, microsecond=0)
        self.assertEqual(self.checkout().status_code, 302)
        order = self.sql("SELECT * FROM orders ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(order["total_amount"], 24690)
        self.assertLessEqual(before, datetime.fromisoformat(order["created_at"]))
        self.assertLessEqual(datetime.fromisoformat(order["created_at"]), datetime.now(MOSCOW).replace(tzinfo=None))
        self.assertEqual(self.sql("SELECT stock FROM products WHERE id=1")[0][0], old_stock - 2)
        self.sql("UPDATE products SET price=67890 WHERE id=1")
        self.assertEqual(self.sql("SELECT price FROM order_items WHERE order_id=?", (order["id"],))[0][0], 12345)
        with self.client.session_transaction() as state:
            self.assertNotIn("cart", state)
        self.assertEqual(self.checkout().status_code, 400)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 51)

    def test_stale_hidden_stock_missing(self):
        # Изменяем базу после формирования корзины, имитируя действия администратора.
        for update in ("UPDATE products SET is_active=0 WHERE id=1",
                       "UPDATE products SET stock=0 WHERE id=1"):
            self.sql("UPDATE products SET is_active=1,stock=100 WHERE id=1")
            self.post("/cart/remove/1")
            self.add()
            self.sql(update)
            self.assertEqual(self.checkout().status_code, 400)
            with self.client.session_transaction() as state:
                self.assertEqual(state["cart"], {"1": 1})
        with self.client.session_transaction() as state:
            state["cart"] = {"99999": 1}
        self.assertIn("Недоступная позиция", self.client.get("/cart").get_data(as_text=True))
        self.assertEqual(self.checkout().status_code, 400)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 50)

    def test_checkout_validation(self):
        # Неверные контактные данные не должны создавать даже пустой заказ.
        self.assertEqual(self.checkout().status_code, 400)
        self.add()
        for name, phone in ((" ", "+79001234567"), ("Иван", "abc"), ("Иван", "123-------"), ("A" * 101, "79001234567")):
            response = self.post("/checkout", dict(customer_name=name, phone=phone))
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 50)

    def test_checkout_failure_rolls_back_everything(self):
        self.add(1)
        self.add(2)
        original = [tuple(row) for row in self.sql("SELECT id,stock FROM products")]
        # Ошибка на второй позиции должна отменить уже записанную первую позицию.
        self.sql("CREATE TRIGGER test_failure BEFORE INSERT ON order_items WHEN NEW.product_id=2 "
                 "BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(self.checkout().status_code, 503)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 50)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM order_items")[0][0], 100)
        self.assertEqual([tuple(row) for row in self.sql("SELECT id,stock FROM products")], original)
        with self.client.session_transaction() as state:
            self.assertEqual(state["cart"], {"1": 1, "2": 1})

    def test_two_buyers_last_unit(self):
        # Барьер одновременно выпускает два независимых клиентских оформления.
        self.sql("UPDATE products SET stock=1 WHERE id=1")
        buyers = [self.app.test_client(), self.app.test_client()]
        for buyer in buyers:
            self.assertEqual(self.add(client=buyer).status_code, 302)
        barrier = threading.Barrier(2)

        def buy(buyer):
            barrier.wait(timeout=5)
            return self.checkout(client=buyer).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(buy, buyers))
        self.assertEqual(sorted(statuses), [302, 400])
        self.assertEqual(self.sql("SELECT stock FROM products WHERE id=1")[0][0], 0)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM orders")[0][0], 51)

    def test_all_admin_routes_require_login(self):
        # С валидным CSRF запрос всё равно обязан пройти авторизацию администратора.
        for path in ("/admin/products", "/admin/orders", "/admin/products/add", "/admin/products/edit/1"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertTrue(response.location.endswith("/admin/login"))
        for path in ("/admin/products/add", "/admin/products/edit/1", "/admin/products/delete/1", "/admin/logout"):
            self.assertEqual(self.post(path, self.form()).status_code, 302, path)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM products")[0][0], 6)
        self.assertEqual(self.sql("SELECT is_active FROM products WHERE id=1")[0][0], 1)

    def test_login_logout_and_bad_password(self):
        # Используем настоящий пароль исходного seed, а не подмену проверки хеша.
        for username, password in (("admin", "bad"), ("' OR 1=1 --", "bad")):
            self.assertEqual(self.post("/admin/login", dict(username=username, password=password)).status_code, 401)
        self.login()
        self.assertEqual(self.client.get("/admin/products").status_code, 200)
        self.assertEqual(self.client.get("/admin/orders").status_code, 200)
        self.post("/admin/logout")
        self.assertEqual(self.client.get("/admin/orders").status_code, 302)

    def test_deleted_admin_loses_access(self):
        # Ранее выданная cookie не даёт доступа после удаления записи администратора.
        self.login()
        self.sql("DELETE FROM admins")
        self.assertEqual(self.client.get("/admin/orders").status_code, 302)

    def test_csrf_every_post(self):
        # Перечисляем все изменяющие маршруты, включая вход и выход из сессии.
        self.login()
        for path in ("/cart/add/1", "/cart/update/1", "/cart/remove/1", "/checkout", "/admin/login",
                     "/admin/logout", "/admin/products/add", "/admin/products/edit/1", "/admin/products/delete/1"):
            for token in (None, "incorrect"):
                self.assertEqual(self.client.post(path, data={} if token is None else {"csrf_token": token}).status_code, 400, path)

    def test_admin_create_edit_soft_delete_and_history(self):
        # Скрытие товара должно сохранить все исторические строки заказов.
        self.login()
        self.assertEqual(self.client.get("/admin/products/add").status_code, 200)
        self.assertEqual(self.post("/admin/products/add", self.form()).status_code, 302)
        item = self.sql("SELECT * FROM products ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(item["price"], 12345)
        self.assertEqual(self.client.get(f"/admin/products/edit/{item['id']}").status_code, 200)
        self.assertEqual(self.post(f"/admin/products/edit/{item['id']}", self.form(price="999")).status_code, 302)
        self.assertEqual(self.sql("SELECT price FROM products WHERE id=?", (item["id"],))[0][0], 999)
        original = [tuple(row) for row in self.sql("SELECT * FROM order_items")]
        self.assertEqual(self.post("/admin/products/delete/1").status_code, 302)
        self.assertEqual(self.sql("SELECT is_active FROM products WHERE id=1")[0][0], 0)
        self.assertEqual([tuple(row) for row in self.sql("SELECT * FROM order_items")], original)
        self.assertEqual(self.post("/admin/products/delete/999").status_code, 404)
        self.assertEqual(self.client.get("/admin/products/edit/999").status_code, 404)

    def test_product_validation(self):
        # Каждое некорректное поле проверяется отдельно при корректных остальных.
        self.login()
        for changes in (dict(name=""), dict(category="Корпуса"), dict(price="0"), dict(price="1.5"),
                        dict(stock="-1"), dict(is_active="2"), dict(description="x" * 10001)):
            self.assertEqual(self.post("/admin/products/add", self.form(**changes)).status_code, 400, changes.keys())
        self.assertEqual(self.sql("SELECT COUNT(*) FROM products")[0][0], 6)

    def test_upload_safe_png_and_placeholder(self):
        # Попытка обхода каталога в имени заменяется случайным серверным именем.
        self.login()
        response = self.post("/admin/products/add", self.form(image=(io.BytesIO(png()), "../../evil.png")))
        self.assertEqual(response.status_code, 302)
        item = self.sql("SELECT * FROM products ORDER BY id DESC LIMIT 1")[0]
        self.assertRegex(item["image"], r"^uploads/[a-f0-9]{32}\.png$")
        saved = self.directory / "uploads" / Path(item["image"]).name
        self.assertTrue(saved.is_file())
        self.assertEqual(clean_png(saved.read_bytes()), saved.read_bytes())
        self.assertIn(item["image"], self.client.get(f"/product/{item['id']}").get_data(as_text=True))
        self.assertIn("placeholder.svg", self.client.get("/product/1").get_data(as_text=True))

    def test_bad_uploads_do_not_change_database(self):
        # Расширение .png не превращает HTML или повреждённые байты в изображение.
        self.login()
        for content in (b"<svg onload='alert(1)'></svg>", b"not png", png() + b"extra",
                        png()[:-1], b"a" * (2 * 1024 * 1024 + 1)):
            self.assertEqual(self.post("/admin/products/add", self.form(image=(io.BytesIO(content), "photo.png"))).status_code, 400)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM products")[0][0], 6)
        self.assertEqual(self.client.post("/admin/products/add", data=b"x" * (3 * 1024 * 1024 + 1),
                                          content_type="application/octet-stream").status_code, 413)

    def test_xss_escaped_and_sql_parameterized(self):
        # Строка с HTML и SQL должна остаться безопасными данными товара.
        self.login()
        name = "<script>alert(1)</script> '); DROP TABLE products; --"
        self.assertEqual(self.post("/admin/products/add", self.form(name=name)).status_code, 302)
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM products")[0][0], 7)

    def test_headers_and_secret(self):
        # Проверяем настройки ответа и отказ запуска без подходящего секрета.
        response = self.client.get("/admin/login")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertIn("SameSite=Lax", response.headers["Set-Cookie"])
        with self.assertRaises(RuntimeError):
            create_app(dict(SECRET_KEY="short"))

    def test_extreme_identifier_and_unicode_csrf(self):
        # Граничные входные данные не должны превращаться во внутреннюю ошибку 500.
        self.assertEqual(self.client.get("/product/999999999999999999999999").status_code, 404)
        self.client.get("/admin/login")
        self.assertEqual(self.client.post("/admin/login", data={"csrf_token": "токен"}).status_code, 400)

    def test_mutations_reject_get(self):
        # Простое открытие ссылки не изменяет корзину, товары или сессию.
        for path in ("/cart/add/1", "/cart/update/1", "/cart/remove/1", "/admin/logout", "/admin/products/delete/1"):
            self.assertEqual(self.client.get(path).status_code, 405)


if __name__ == "__main__":
    unittest.main()
