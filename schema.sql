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

INSERT OR IGNORE INTO categories (id, name) VALUES
    (1, 'Завтраки'),
    (2, 'Напитки'),
    (3, 'Десерты');

INSERT OR IGNORE INTO dishes (id, category_id, name, description, price) VALUES
    (1, 1, 'Сырники', 'Три сырника со сметаной и ягодным соусом.', 29000),
    (2, 1, 'Омлет с зеленью', 'Омлет из трёх яиц с зеленью и тостом.', 25000),
    (3, 2, 'Капучино', 'Эспрессо со взбитым молоком, 250 мл.', 19000),
    (4, 2, 'Чёрный чай', '', 12000);

COMMIT;
