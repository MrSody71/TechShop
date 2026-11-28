-- TechShop. Только тестовая база; сначала выполнить schema.sql.
-- Запускать вне уже открытой транзакции. При любой ошибке остановиться
-- и выполнить ROLLBACK. Повторный запуск на заполненной базе запрещён.
-- Даты вычисляются при запуске: последние 30 ЗАВЕРШЁННЫХ дней UTC+3
-- (Москва), без зависимости от часового пояса компьютера.
-- Для запуска 28.11.2026 это 29.10.2026–27.11.2026 включительно.
-- Все имена, телефоны, цены и продажи вымышленные; пути изображений условные.
-- Тестовый вход: admin / TechShop-Demo-2026!
-- Пароль публичный, только для демонстрации. В таблице хранится лишь хеш.
-- Хеш scrypt:32768:8:1 со случайной солью совместим с Werkzeug
-- check_password_hash. SQLite самостоятельно пароль не хеширует.
-- https://werkzeug.palletsprojects.com/en/stable/utils/#werkzeug.security.generate_password_hash
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- Временные объекты ниже не расширяют постоянную схему из четырёх таблиц.
CREATE TEMP TABLE _seed_assert (ok INTEGER);
CREATE TEMP TRIGGER _seed_assert_fail BEFORE INSERT ON _seed_assert
WHEN NEW.ok IS NOT 1
BEGIN
    SELECT RAISE(ROLLBACK, 'TechShop seed: empty database or integrity assertion failed');
END;
INSERT INTO _seed_assert
SELECT NOT EXISTS(SELECT 1 FROM products)
   AND NOT EXISTS(SELECT 1 FROM orders)
   AND NOT EXISTS(SELECT 1 FROM order_items)
   AND NOT EXISTS(SELECT 1 FROM admins);

INSERT INTO admins (id, username, password_hash) VALUES
(1, 'admin', 'scrypt:32768:8:1$BBSoWsyX3FGYOOzc8X49Tu6p$3d0b10ff3f2c199dd90b7cdce2d0cf1f14a9a542ccd744b72080203f249ee54c284cedeb30bffc2a30328e2bfc3172581b832e4142b9e863d0fdd09733ceac5e');

-- Исходные остатки. После добавления истории из них вычитаются продажи.
INSERT INTO products (id, name, category, description, image, price, stock, is_active) VALUES
(1, 'AMD Ryzen 5 5600', 'Процессоры', 'Шестиядерный процессор AM4', 'images/ryzen-5600.jpg', 1500000, 300, 1),
(2, 'GeForce RTX 4060', 'Видеокарты', 'Видеокарта с памятью 8 ГБ', 'images/rtx-4060.jpg', 3500000, 300, 1),
(3, 'DDR4 16 ГБ', 'Оперативная память', 'Комплект памяти 2 × 8 ГБ', 'images/ddr4-16.jpg', 450000, 300, 1),
(4, 'SSD 1 ТБ', 'Накопители', 'Твердотельный накопитель NVMe', 'images/ssd-1tb.jpg', 700000, 300, 1),
(5, 'Блок питания 650 Вт', 'Блоки питания', 'Блок питания для настольного ПК', 'images/psu-650.jpg', 600000, 300, 1),
(6, 'Материнская плата B550', 'Материнские платы', 'Материнская плата с сокетом AM4 и поддержкой памяти DDR4', 'images/motherboard-b550.jpg', 500000, 0, 1);

CREATE TEMP TABLE _seed_days (n INTEGER PRIMARY KEY, day TEXT NOT NULL);
INSERT INTO _seed_days
WITH RECURSIVE days(n) AS (
    SELECT 0 UNION ALL SELECT n + 1 FROM days WHERE n < 29
)
SELECT n, date('now', '+3 hours', '-30 days', '+' || n || ' days') FROM days;

-- Нулевые дни: индексы 0, 7, 14, 21, 28. Фиктивные заказы не создаются.
-- В остальные 25 дней — два заказа, по две разные позиции в каждом.
INSERT INTO orders (id, customer_name, phone, created_at, total_amount)
SELECT d.n * 2 + k.slot, 'Тестовый покупатель ' || (d.n * 2 + k.slot),
       '+70000000000', d.day || CASE k.slot WHEN 1 THEN ' 10:30:00' ELSE ' 18:45:00' END,
       1 -- Временный итог, заменяется суммой позиций до COMMIT.
FROM _seed_days AS d CROSS JOIN (SELECT 1 AS slot UNION ALL SELECT 2) AS k
WHERE d.n % 7 <> 0;

INSERT INTO order_items (order_id, product_id, quantity, price)
SELECT o.id, p.id, 1 + CAST(d.n / 10 AS INTEGER) + ((o.id + j.offset) % 2),
       p.price - CASE WHEN d.n < 15 THEN 10000 ELSE 0 END
FROM orders AS o
JOIN _seed_days AS d ON date(o.created_at) = d.day
CROSS JOIN (SELECT 0 AS offset UNION ALL SELECT 1) AS j
JOIN products AS p ON p.id = 1 + ((o.id + j.offset) % 5);

UPDATE orders SET total_amount = (
    SELECT SUM(quantity * price) FROM order_items WHERE order_id = orders.id
);
UPDATE products SET stock = stock - COALESCE((
    SELECT SUM(quantity) FROM order_items WHERE product_id = products.id
), 0);
-- Товар с историей скрыт из каталога; его прежние продажи сохранены.
UPDATE products SET is_active = 0 WHERE id = 5;

-- Проверки бизнес-целостности до фиксации. Ошибка отменяет транзакцию.
INSERT INTO _seed_assert
SELECT NOT EXISTS (
    SELECT o.id FROM orders AS o LEFT JOIN order_items AS i ON i.order_id = o.id
    GROUP BY o.id HAVING COUNT(i.id) = 0 OR o.total_amount <> SUM(i.quantity * i.price)
) AND (SELECT COUNT(*) FROM orders) = 50
  AND (SELECT COUNT(*) FROM order_items) = 100
  AND (SELECT COUNT(DISTINCT date(created_at)) FROM orders) = 25
  AND NOT EXISTS(SELECT 1 FROM pragma_foreign_key_check)
  AND (SELECT COUNT(*) FROM admins) = 1;

DROP TABLE _seed_days;
DROP TABLE _seed_assert; -- Связанный временный триггер также удаляется.
COMMIT;

PRAGMA integrity_check;   -- Ожидается: ok.
PRAGMA foreign_key_check; -- Ожидается: ноль строк.

-- Ожидается ноль строк: пустые заказы или несовпадение итога с позициями.
SELECT o.id, o.total_amount, COALESCE(SUM(i.quantity * i.price), 0) AS calculated_amount
FROM orders AS o LEFT JOIN order_items AS i ON i.order_id = o.id
GROUP BY o.id
HAVING COUNT(i.id) = 0 OR o.total_amount <> COALESCE(SUM(i.quantity * i.price), 0);

-- ИСТОРИЯ ДЛЯ ПРОГНОЗИРОВАНИЯ: 30 строк, из них 5 с нулевыми продажами.
-- Для линейной регрессии используются units_sold по всему магазину,
-- включая скрытые товары. Выручка — дополнительно для проверки истории цен.
WITH RECURSIVE
params(start_date, end_date) AS (
    -- Границы включительно. Для другого периода замените эти два выражения
    -- датами 'YYYY-MM-DD'; начало должно быть не позже конца.
    SELECT date('now', '+3 hours', '-30 days'), date('now', '+3 hours', '-1 day')
),
calendar(day) AS (
    SELECT start_date FROM params WHERE start_date <= end_date
    UNION ALL
    SELECT date(day, '+1 day') FROM calendar, params WHERE day < end_date
),
daily AS (
    SELECT date(o.created_at) AS day,
           SUM(i.quantity) AS units_sold,
           SUM(i.quantity * i.price) AS revenue_kopecks
    FROM orders AS o
    JOIN order_items AS i ON i.order_id = o.id
    CROSS JOIN params AS p
    WHERE o.created_at >= p.start_date || ' 00:00:00'
      AND o.created_at < date(p.end_date, '+1 day') || ' 00:00:00'
    GROUP BY date(o.created_at)
)
SELECT c.day, COALESCE(d.units_sold, 0) AS units_sold,
       COALESCE(d.revenue_kopecks, 0) AS revenue_kopecks
FROM calendar AS c LEFT JOIN daily AS d ON d.day = c.day
ORDER BY c.day;
