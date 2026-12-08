BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0)
);

CREATE TABLE IF NOT EXISTS dishes (
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    price INTEGER NOT NULL CHECK (price >= 0)
);

CREATE TABLE IF NOT EXISTS dish_stop_list (
    dish_id INTEGER PRIMARY KEY REFERENCES dishes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS dish_details (
    dish_id INTEGER PRIMARY KEY REFERENCES dishes(id) ON DELETE CASCADE,
    ingredients TEXT NOT NULL DEFAULT '',
    name_en TEXT NOT NULL DEFAULT '',
    description_en TEXT NOT NULL DEFAULT '',
    photo BLOB,
    photo_type TEXT
);

CREATE TABLE IF NOT EXISTS modifiers (
    id INTEGER PRIMARY KEY,
    dish_id INTEGER NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    price INTEGER NOT NULL CHECK (price >= 0)
);

CREATE TABLE IF NOT EXISTS cafe_contact (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    address TEXT NOT NULL,
    phone TEXT NOT NULL,
    hours TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS menu_views (
    day TEXT PRIMARY KEY,
    views INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dish_views (
    dish_id INTEGER NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    views INTEGER NOT NULL,
    PRIMARY KEY (dish_id, day)
);

CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY);

WITH sample(id, name) AS (VALUES
    (1, 'Завтраки'),
    (2, 'Напитки'),
    (3, 'Десерты')
)
INSERT OR IGNORE INTO categories (id, name)
SELECT id, name FROM sample WHERE NOT EXISTS (SELECT 1 FROM app_state WHERE key = 'seeded');

WITH sample(id, category_id, name, description, price) AS (VALUES
    (1, 1, 'Сырники', 'Три сырника со сметаной и ягодным соусом.', 29000),
    (2, 1, 'Омлет с зеленью', 'Омлет из трёх яиц с зеленью и тостом.', 25000),
    (3, 2, 'Капучино', 'Эспрессо со взбитым молоком, 250 мл.', 19000),
    (4, 2, 'Чёрный чай', '', 12000)
)
INSERT OR IGNORE INTO dishes (id, category_id, name, description, price)
SELECT id, category_id, name, description, price
FROM sample WHERE NOT EXISTS (SELECT 1 FROM app_state WHERE key = 'seeded');

INSERT OR IGNORE INTO app_state (key) VALUES ('seeded');

COMMIT;
