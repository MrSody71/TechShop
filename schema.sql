-- TechShop. Выполнить один раз для новой базы, затем seed.sql.
-- Внешние ключи необходимо включать ПРИ КАЖДОМ подключении, до BEGIN.
-- При ошибке остановить выполнение и выполнить ROLLBACK.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    category TEXT NOT NULL CHECK (length(trim(category)) > 0),
    description TEXT NOT NULL,
    image TEXT NOT NULL,
    price INTEGER NOT NULL CHECK (typeof(price) = 'integer' AND price > 0),
    stock INTEGER NOT NULL CHECK (typeof(stock) = 'integer' AND stock >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_name TEXT NOT NULL CHECK (length(trim(customer_name)) > 0),
    phone TEXT NOT NULL CHECK (length(trim(phone)) > 0),
    -- Московское календарное время, YYYY-MM-DD HH:MM:SS.
    created_at TEXT NOT NULL CHECK (
        length(created_at) = 19
        AND strftime('%Y-%m-%d %H:%M:%S', created_at, '+0 seconds') IS NOT NULL
        AND strftime('%Y-%m-%d %H:%M:%S', created_at, '+0 seconds') = created_at
    ),
    total_amount INTEGER NOT NULL CHECK (typeof(total_amount) = 'integer' AND total_amount > 0)
);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity > 0),
    -- Цена единицы В МОМЕНТ заказа. Все денежные значения — целые копейки.
    price INTEGER NOT NULL CHECK (typeof(price) = 'integer' AND price > 0),
    UNIQUE (order_id, product_id)
);

CREATE TABLE admins (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE CHECK (length(trim(username)) > 0),
    password_hash TEXT NOT NULL CHECK (length(trim(password_hash)) > 0)
);

CREATE INDEX idx_orders_created_at ON orders(created_at);
CREATE INDEX idx_order_items_product_id ON order_items(product_id);

-- Логическое удаление товара: UPDATE products SET is_active = 0 WHERE id = ...;
-- Сервер при оформлении должен одной транзакцией проверить остаток,
-- создать непустой заказ, скопировать цены, вычислить итог и уменьшить остаток.
-- Эти межтабличные правила не обеспечиваются обычными CHECK.
COMMIT;

PRAGMA integrity_check;   -- Ожидается одна строка: ok.
PRAGMA foreign_key_check; -- Ожидается ноль строк.
