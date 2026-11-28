"""TechShop: монолит Flask, HTML-формы и SQLite. Этап 8 курсовой работы."""
from datetime import datetime, timedelta, timezone
from functools import wraps
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import uuid
import zlib

from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash

from db import close_db, get_db
from forecast import build_forecast

ROOT = Path(__file__).resolve().parent
CATEGORIES = ("Процессоры", "Видеокарты", "Материнские платы",
              "Оперативная память", "Накопители", "Блоки питания")
MOSCOW = timezone(timedelta(hours=3))
MAX_VALUE = 1_000_000_000


def integer(value, minimum=1, maximum=MAX_VALUE):
    """Числа из HTML проверяются до преобразования и передачи в SQLite."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}", value):
        raise ValueError("Введите целое число в допустимом диапазоне.")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError(f"Допустимое значение: от {minimum} до {maximum}.")
    return result


def cart_data():
    # В cookie хранятся исключительно идентификаторы и количества товаров.
    raw = session.get("cart", {})
    if not isinstance(raw, dict) or len(raw) > 50:
        raise ValueError("Некорректная корзина.")
    for key, quantity in raw.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", key)
                or type(quantity) is not int or not 1 <= quantity <= 10000):
            raise ValueError("Некорректная позиция корзины.")
    return dict(raw)


def cart_rows(connection, cart):
    rows, total = [], 0
    for key, quantity in cart.items():
        product = connection.execute("SELECT * FROM products WHERE id = ?", (key,)).fetchone()
        problem = ""
        if product is None or not product["is_active"]:
            problem = "Товар больше недоступен. Удалите позицию."
            product = None  # Не раскрываем сведения о скрытых товарах покупателю.
        elif product["stock"] < quantity:
            problem = f"Доступно: {product['stock']}. Измените количество или удалите позицию."
        subtotal = product["price"] * quantity if product else 0
        total += subtotal
        rows.append(dict(id=key, product=product, quantity=quantity,
                         subtotal=subtotal, problem=problem))
    return rows, total


def clean_png(data):
    """Проверка PNG без сторонних библиотек; сохраняются только пиксельные блоки."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Нужен PNG RGB/RGBA, 8 бит, без чересстрочной развёртки.")
    position, chunks, compressed = 8, [], bytearray()
    header = None
    ended = False
    # Проверяем длины и CRC; пользовательские имена и метаданные не сохраняются.
    while position + 12 <= len(data):
        size = struct.unpack(">I", data[position:position + 4])[0]
        kind = data[position + 4:position + 8]
        end = position + 12 + size
        if end > len(data):
            raise ValueError("Повреждённый PNG.")
        payload = data[position + 8:end - 4]
        crc = struct.unpack(">I", data[end - 4:end])[0]
        if zlib.crc32(kind + payload) & 0xffffffff != crc:
            raise ValueError("Неверная контрольная сумма PNG.")
        if header is None and kind != b"IHDR":
            raise ValueError("Нет заголовка PNG.")
        if kind == b"IHDR":
            if header is not None or size != 13:
                raise ValueError("Некорректный заголовок PNG.")
            header = payload
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            if size or end != len(data):
                raise ValueError("Лишние данные PNG.")
            ended = True
            break
        elif not kind[0] & 32:
            raise ValueError("Неподдерживаемый блок PNG.")
        position = end
    if not ended or header is None:
        raise ValueError("Незавершённый PNG.")
    width, height, depth, color, method, filtering, interlace = struct.unpack(">IIBBBBB", header)
    if (not 1 <= width <= 2048 or not 1 <= height <= 2048 or depth != 8
            or color not in (2, 6) or method or filtering or interlace):
        raise ValueError("PNG: RGB/RGBA 8 бит, размер до 2048 × 2048, без interlace.")
    stride = 1 + width * (3 if color == 2 else 4)
    expected = stride * height
    try:
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(bytes(compressed), expected + 1)
    except zlib.error as error:
        raise ValueError("Повреждены данные PNG.") from error
    if (len(pixels) != expected or not decoder.eof or decoder.unused_data
            or any(pixels[i] > 4 for i in range(0, expected, stride))):
        raise ValueError("Некорректные пиксели PNG.")
    # Собираем новый файл без текстовых блоков, вложений и исходного сжатия.
    for kind, payload in ((b"IHDR", header), (b"IDAT", zlib.compress(pixels)), (b"IEND", b"")):
        chunks.append(struct.pack(">I", len(payload)) + kind + payload
                      + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff))
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunks)


def create_app(config=None):
    app = Flask(__name__, instance_path=str(ROOT / "instance"))
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("TECHSHOP_SECRET_KEY"),
        DATABASE=str(ROOT / "instance" / "techshop.sqlite3"),
        UPLOAD_FOLDER=str(ROOT / "static" / "uploads"),
        MAX_CONTENT_LENGTH=3 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("TECHSHOP_HTTPS") == "1",
    )
    if config:
        app.config.update(config)
    if not app.config["SECRET_KEY"] or len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("Установите TECHSHOP_SECRET_KEY длиной не менее 32 символов.")
    app.teardown_appcontext(close_db)

    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(32)
        return session["csrf_token"]

    @app.before_request
    def csrf_check():
        # Проверка распространяется на каждый POST, включая вход и выход.
        product_id = (request.view_args or {}).get("product_id", 0)
        if product_id > 9223372036854775807:
            abort(404)
        if request.method == "POST":
            expected, supplied = session.get("csrf_token"), request.form.get("csrf_token", "")
            if not isinstance(expected, str) or not hmac.compare_digest(expected.encode(), supplied.encode()):
                abort(400, description="Неверный CSRF-токен. Обновите страницу.")

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self'; style-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        response.headers["Cache-Control"] = "no-store"
        return response

    def admin_required(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            # Перепроверяем существование администратора, а не только cookie.
            admin_id = session.get("admin_id")
            if type(admin_id) is not int or get_db().execute(
                    "SELECT id FROM admins WHERE id = ?", (admin_id,)).fetchone() is None:
                return redirect(url_for("login"))
            return function(*args, **kwargs)
        return wrapped

    def image_url(value):
        # Условные пути seed и любые внешние адреса заменяются локальной заглушкой.
        if (isinstance(value, str) and re.fullmatch(r"uploads/[0-9a-f]{32}\.png", value)
                and (Path(app.config["UPLOAD_FOLDER"]) / Path(value).name).is_file()):
            return url_for("static", filename=value)
        return url_for("static", filename="placeholder.svg")

    app.jinja_env.globals.update(csrf_token=csrf_token, categories=CATEGORIES, image_url=image_url)
    app.jinja_env.filters["money"] = lambda value: f"{value // 100}.{value % 100:02d} ₽"

    @app.errorhandler(ValueError)
    def invalid(error):
        return render_template("error.html", message=str(error)), 400

    @app.errorhandler(sqlite3.Error)
    def database_error(error):
        # Детали SQL остаются в журнале, посетитель получает понятное сообщение.
        app.logger.exception("Ошибка SQLite")
        return render_template("error.html", message="Ошибка базы данных. Повторите попытку позже."), 503

    @app.errorhandler(OSError)
    def storage_error(error):
        app.logger.exception("Ошибка файлового хранилища")
        return render_template("error.html", message="Не удалось сохранить файл. Повторите попытку позже."), 503

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(error):
        messages = {404: "Страница или товар не найдены.", 413: "Размер запроса превышает 3 МиБ."}
        return render_template("error.html", message=messages.get(error.code, error.description)), error.code

    @app.get("/")
    def catalog():
        # Фильтр ограничен согласованными категориями; значение передаётся параметром.
        category = request.args.get("category", "")
        if category and category not in CATEGORIES:
            raise ValueError("Неизвестная категория.")
        products = get_db().execute(
            "SELECT * FROM products WHERE is_active = 1 AND (? = '' OR category = ?) ORDER BY id",
            (category, category)).fetchall()
        return render_template("catalog.html", products=products, category=category)

    @app.get("/product/<int:product_id>")
    def product(product_id):
        # Прямой адрес скрытого товара также не раскрывает его содержимое.
        item = get_db().execute("SELECT * FROM products WHERE id = ? AND is_active = 1",
                                (product_id,)).fetchone()
        if item is None:
            abort(404)
        return render_template("product.html", product=item)

    @app.get("/cart")
    def cart():
        rows, total = cart_rows(get_db(), cart_data())
        return render_template("cart.html", rows=rows, total=total)

    def change_cart(product_id, adding):
        # Добавление суммирует количество; редактирование заменяет его целиком.
        quantity = integer(request.form.get("quantity", ""), maximum=10000)
        current = cart_data()
        key = str(product_id)
        if not adding and key not in current:
            abort(404)
        item = get_db().execute("SELECT stock FROM products WHERE id = ? AND is_active = 1",
                               (product_id,)).fetchone()
        if item is None:
            raise ValueError("Товар больше недоступен. Удалите его из корзины.")
        quantity += current.get(key, 0) if adding else 0
        if quantity > min(item["stock"], 10000):
            raise ValueError("Недостаточный остаток или превышен лимит 10000 единиц.")
        if key not in current and len(current) >= 50:
            raise ValueError("В корзине не может быть больше 50 позиций.")
        current[key] = quantity
        session["cart"] = current
        return redirect(url_for("cart"))

    @app.post("/cart/add/<int:product_id>")
    def cart_add(product_id):
        return change_cart(product_id, True)

    @app.post("/cart/update/<int:product_id>")
    def cart_update(product_id):
        return change_cart(product_id, False)

    @app.post("/cart/remove/<int:product_id>")
    def cart_remove(product_id):
        # Повторное удаление безвредно, в том числе для исчезнувшего товара.
        current = cart_data()
        current.pop(str(product_id), None)
        session["cart"] = current
        return redirect(url_for("cart"))

    @app.route("/checkout", methods=["GET", "POST"])
    def checkout():
        current = cart_data()
        connection = get_db()
        if request.method == "GET":
            rows, total = cart_rows(connection, current)
            return render_template("checkout.html", rows=rows, total=total)
        name = request.form.get("customer_name", "").strip()
        phone = request.form.get("phone", "").strip()
        if not 2 <= len(name) <= 100 or any(ord(char) < 32 for char in name):
            raise ValueError("Имя должно содержать от 2 до 100 символов без управляющих знаков.")
        if not re.fullmatch(r"\+?[0-9 ()-]{10,30}", phone):
            raise ValueError("Некорректный телефон.")
        # Удаляем только разрешённые разделители после проверки формата.
        digits = re.sub(r"\D", "", phone)
        if not 10 <= len(digits) <= 15:
            raise ValueError("Телефон должен содержать от 10 до 15 цифр.")
        if not current:
            raise ValueError("Корзина пуста.")
        # Блокировка устанавливается ДО чтения цен и остатков: два покупателя
        # не смогут одновременно приобрести одну последнюю единицу товара.
        try:
            connection.execute("BEGIN IMMEDIATE")
            rows, total = cart_rows(connection, current)
            if any(row["problem"] for row in rows):
                raise ValueError("Корзина устарела. Откройте корзину и исправьте отмеченные позиции.")
            order_id = connection.execute(
                "INSERT INTO orders(customer_name, phone, created_at, total_amount) VALUES (?, ?, ?, ?)",
                (name, ("+" if phone.startswith("+") else "") + digits,
                 datetime.now(MOSCOW).strftime("%Y-%m-%d %H:%M:%S"), total)).lastrowid
            # Каждая позиция получает текущую цену как исторический снимок.
            for row in rows:
                connection.execute(
                    "INSERT INTO order_items(order_id, product_id, quantity, price) VALUES (?, ?, ?, ?)",
                    (order_id, row["id"], row["quantity"], row["product"]["price"]))
                connection.execute("UPDATE products SET stock = stock - ? WHERE id = ?",
                                   (row["quantity"], row["id"]))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        # Cookie изменяется только после успешного COMMIT; ошибка сохраняет корзину.
        session.pop("cart", None)
        flash(f"Заказ №{order_id} оформлен.")
        return redirect(url_for("catalog"))

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            if len(username) > 100 or len(password) > 256:
                raise ValueError("Слишком длинные учётные данные.")
            admin = get_db().execute("SELECT * FROM admins WHERE username = ?", (username,)).fetchone()
            valid = False
            if admin and admin["password_hash"].startswith("scrypt:"):
                try:
                    valid = check_password_hash(admin["password_hash"], password)
                except ValueError:
                    valid = False
            if valid:
                # После входа меняем CSRF-токен, сохраняя покупательскую корзину.
                current = cart_data()
                session.clear()
                session.update(admin_id=admin["id"], cart=current)
                return redirect(url_for("admin_products"))
            error = "Неверный логин или пароль."
        return render_template("login.html", error=error), 401 if error else 200

    @app.post("/admin/logout")
    @admin_required
    def logout():
        # Выход отменяет административную сессию, но не удаляет выбор покупателя.
        current = cart_data()
        session.clear()
        session["cart"] = current
        return redirect(url_for("catalog"))

    @app.get("/admin/products")
    @admin_required
    def admin_products():
        products = get_db().execute("SELECT * FROM products ORDER BY id").fetchall()
        return render_template("admin_products.html", products=products)

    def product_form(product_id=None):
        connection = get_db()
        item = None
        if product_id is not None:
            item = connection.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
            if item is None:
                abort(404)
        if request.method == "GET":
            return render_template("product_form.html", product=item)
        # Данные формы проверяются независимо от HTML-ограничений браузера.
        name = request.form.get("name", "").strip()
        category = request.form.get("category", "")
        description = request.form.get("description", "").strip()
        if not 1 <= len(name) <= 200 or len(description) > 10000:
            raise ValueError("Название: 1–200 символов; описание: не более 10000.")
        if category not in CATEGORIES:
            raise ValueError("Выберите согласованную категорию.")
        price = integer(request.form.get("price", ""))
        stock = integer(request.form.get("stock", ""), minimum=0)
        active = integer(request.form.get("is_active", ""), minimum=0, maximum=1)
        image = item["image"] if item else ""
        upload = request.files.get("image")
        saved = None
        # Проверяем содержимое, а не расширение/MIME. Имя на диске случайное.
        if upload and upload.filename:
            data = upload.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError("Изображение должно быть не больше 2 МиБ.")
            data = clean_png(data)
            folder = Path(app.config["UPLOAD_FOLDER"])
            folder.mkdir(parents=True, exist_ok=True)
            filename = uuid.uuid4().hex + ".png"
            saved = folder / filename
            try:
                with saved.open("xb") as target:
                    target.write(data)
            except OSError:
                saved.unlink(missing_ok=True)
                raise
            image = "uploads/" + filename
        try:
            values = (name, category, description, image, price, stock, active)
            if item is None:
                connection.execute(
                    "INSERT INTO products(name,category,description,image,price,stock,is_active) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", values)
            else:
                connection.execute(
                    "UPDATE products SET name=?,category=?,description=?,image=?,price=?,stock=?,is_active=? "
                    "WHERE id=?", values + (product_id,))
        except Exception:
            if saved:
                saved.unlink(missing_ok=True)
            raise
        return redirect(url_for("admin_products"))

    @app.route("/admin/products/add", methods=["GET", "POST"])
    @admin_required
    def product_add():
        return product_form()

    @app.route("/admin/products/edit/<int:product_id>", methods=["GET", "POST"])
    @admin_required
    def product_edit(product_id):
        return product_form(product_id)

    @app.post("/admin/products/delete/<int:product_id>")
    @admin_required
    def product_delete(product_id):
        # Логическое удаление сохраняет внешние ключи и историю заказов.
        cursor = get_db().execute("UPDATE products SET is_active = 0 WHERE id = ?", (product_id,))
        if cursor.rowcount == 0:
            abort(404)
        return redirect(url_for("admin_products"))

    @app.get("/admin/orders")
    @admin_required
    def admin_orders():
        # Два запроса получают заказы и позиции без отдельного запроса на каждый заказ.
        connection = get_db()
        orders = connection.execute("SELECT * FROM orders ORDER BY created_at DESC, id DESC").fetchall()
        items = connection.execute(
            "SELECT i.*, p.name FROM order_items i JOIN products p ON p.id=i.product_id ORDER BY i.id").fetchall()
        grouped = {}
        for item in items:
            grouped.setdefault(item["order_id"], []).append(item)
        return render_template("admin_orders.html", orders=orders, grouped=grouped)

    @app.get("/admin/forecast")
    @admin_required
    def admin_forecast():
        # Фиксированные периоды проверяются и при ручной подмене URL.
        if any(key not in ("history_days", "horizon") for key in request.args):
            raise ValueError("Неизвестный параметр прогнозирования.")
        for key in request.args:
            if len(request.args.getlist(key)) != 1:
                raise ValueError("Параметр прогнозирования указан несколько раз.")
        history_days = integer(request.args.get("history_days", "30"))
        horizon = integer(request.args.get("horizon", "7"))
        data = build_forecast(get_db(), app.config["DATABASE"],
                              history_days=history_days, horizon=horizon)
        return render_template("forecast.html", **data)

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=False)
