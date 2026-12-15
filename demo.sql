BEGIN TRANSACTION;
CREATE TABLE admin_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL
);
CREATE TABLE bar_ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bar_item_id INTEGER,
    ingredient_id INTEGER,
    quantity REAL NOT NULL,
    FOREIGN KEY (bar_item_id) REFERENCES bar_items(id) ON DELETE CASCADE,
    FOREIGN KEY (ingredient_id) REFERENCES ingredients(id)
);
INSERT INTO "bar_ingredients" VALUES(6,1,6,18.0);
INSERT INTO "bar_ingredients" VALUES(7,2,7,50.0);
INSERT INTO "bar_ingredients" VALUES(8,2,8,5.0);
INSERT INTO "bar_ingredients" VALUES(9,2,9,1.0);
INSERT INTO "bar_ingredients" VALUES(10,3,10,2.0);
CREATE TABLE bar_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    price REAL NOT NULL,
    is_alcoholic BOOLEAN NOT NULL,
    strength REAL,
    is_available BOOLEAN DEFAULT 1
);
INSERT INTO "bar_items" VALUES(1,'Эспрессо','Крепкий чёрный кофе',120.0,0,NULL,1);
INSERT INTO "bar_items" VALUES(2,'Мохито','Ром, мята, лайм',350.0,1,12.5,1);
INSERT INTO "bar_items" VALUES(3,'Апельсиновый сок','Свежевыжатый',200.0,0,NULL,1);
INSERT INTO "bar_items" VALUES(7,'Маргарита','Коктейль с текилой',490.0,1,19.0,1);
INSERT INTO "bar_items" VALUES(8,'Апель Шприц','Итальянский аперитив',550.0,1,11.0,1);
CREATE TABLE dish_ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dish_id INTEGER,
    ingredient_id INTEGER,
    quantity REAL NOT NULL,
    FOREIGN KEY (dish_id) REFERENCES dishes(id) ON DELETE CASCADE,
    FOREIGN KEY (ingredient_id) REFERENCES ingredients(id)
);
INSERT INTO "dish_ingredients" VALUES(8,1,1,120.0);
INSERT INTO "dish_ingredients" VALUES(9,1,4,40.0);
INSERT INTO "dish_ingredients" VALUES(10,1,5,20.0);
INSERT INTO "dish_ingredients" VALUES(11,2,2,200.0);
INSERT INTO "dish_ingredients" VALUES(12,2,4,30.0);
INSERT INTO "dish_ingredients" VALUES(13,3,3,3.0);
INSERT INTO "dish_ingredients" VALUES(14,3,5,15.0);
CREATE TABLE dish_tag_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dish_id INTEGER,
    tag_id INTEGER,
    FOREIGN KEY (dish_id) REFERENCES dishes(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES dish_tags(id)
);
INSERT INTO "dish_tag_map" VALUES(5,1,3);
INSERT INTO "dish_tag_map" VALUES(6,2,5);
INSERT INTO "dish_tag_map" VALUES(7,2,4);
INSERT INTO "dish_tag_map" VALUES(8,3,3);
CREATE TABLE dish_tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
INSERT INTO "dish_tags" VALUES(1,'веганское');
INSERT INTO "dish_tags" VALUES(2,'острое');
INSERT INTO "dish_tags" VALUES(3,'богато_белком');
INSERT INTO "dish_tags" VALUES(4,'низкоуглеводное');
INSERT INTO "dish_tags" VALUES(5,'морепродукты');
CREATE TABLE dishes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    price REAL NOT NULL,
    category_id INTEGER,
    is_available BOOLEAN DEFAULT 1,
    FOREIGN KEY (category_id) REFERENCES visit_categories(id)
);
INSERT INTO "dishes" VALUES(1,'Салат Цезарь','Классический с курицей',450.0,2,1);
INSERT INTO "dishes" VALUES(2,'Лосось на гриле','Лосось с лимонным соусом',900.0,3,1);
INSERT INTO "dishes" VALUES(3,'Омлет','Яйца с сыром',300.0,1,1);
INSERT INTO "dishes" VALUES(7,'Пицца Маргарита','',45890.0,NULL,0);
INSERT INTO "dishes" VALUES(8,'Бургер классический','',450.0,NULL,0);
INSERT INTO "dishes" VALUES(9,'Картофель фри','',190.0,NULL,0);
CREATE TABLE ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    current_stock REAL DEFAULT 0,
    min_stock_level REAL DEFAULT 0
);
INSERT INTO "ingredients" VALUES(1,'Куриная грудка','г',5000.0,1000.0);
INSERT INTO "ingredients" VALUES(2,'Лосось','г',3000.0,800.0);
INSERT INTO "ingredients" VALUES(3,'Яйцо','шт',200.0,30.0);
INSERT INTO "ingredients" VALUES(4,'Листья салата','г',1500.0,300.0);
INSERT INTO "ingredients" VALUES(5,'Сыр','г',1000.0,200.0);
INSERT INTO "ingredients" VALUES(6,'Кофейные зёрна','г',800.0,200.0);
INSERT INTO "ingredients" VALUES(7,'Ром','мл',3000.0,500.0);
INSERT INTO "ingredients" VALUES(8,'Мята','г',400.0,100.0);
INSERT INTO "ingredients" VALUES(9,'Лайм','шт',50.0,10.0);
INSERT INTO "ingredients" VALUES(10,'Апельсины','шт',60.0,10.0);
CREATE TABLE integration_id_map (
	source VARCHAR(80) NOT NULL, 
	kind VARCHAR(30) NOT NULL, 
	external_id VARCHAR(150) NOT NULL, 
	local_id INTEGER NOT NULL, 
	PRIMARY KEY (source, kind, external_id)
);
CREATE TABLE menu_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dish_id INTEGER NOT NULL UNIQUE,
                    is_hit BOOLEAN DEFAULT 0,
                    is_new BOOLEAN DEFAULT 0,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (dish_id) REFERENCES dishes(id)
                );
CREATE TABLE order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER,
    dish_id INTEGER,
    bar_item_id INTEGER,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE,
    FOREIGN KEY (dish_id) REFERENCES dishes(id),
    FOREIGN KEY (bar_item_id) REFERENCES bar_items(id)
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL,
    total_price REAL,
    table_number INTEGER,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (table_number) REFERENCES tables(table_number)
);
CREATE TABLE reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    user_id INTEGER,
    rating INTEGER CHECK (rating >= 1 AND rating <= 5),
    comment TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE TABLE stock_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_id INTEGER,
    change_amount REAL NOT NULL,
    reason TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    order_item_id INTEGER,
    FOREIGN KEY (ingredient_id) REFERENCES ingredients(id),
    FOREIGN KEY (order_item_id) REFERENCES order_items(id)
);
CREATE TABLE tables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_number INTEGER NOT NULL UNIQUE
);
INSERT INTO "tables" VALUES(1,1);
INSERT INTO "tables" VALUES(2,2);
INSERT INTO "tables" VALUES(3,3);
INSERT INTO "tables" VALUES(4,4);
INSERT INTO "tables" VALUES(5,5);
CREATE TABLE user_allergies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    allergen TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE user_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    tag_id INTEGER,
    weight REAL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES dish_tags(id)
);
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT UNIQUE,
    password_hash TEXT,
    birth_date DATE,
    diet_type TEXT,
    meal_style TEXT
);
CREATE TABLE visit_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL
);
INSERT INTO "visit_categories" VALUES(1,'Завтрак');
INSERT INTO "visit_categories" VALUES(2,'Обед');
INSERT INTO "visit_categories" VALUES(3,'Ужин');
INSERT INTO "visit_categories" VALUES(4,'Праздник');
INSERT INTO "visit_categories" VALUES(5,'Выпить');
INSERT INTO "visit_categories" VALUES(6,'Прочее');
CREATE INDEX idx_menu_items_dish_id
                ON menu_items(dish_id)
            ;
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('bar_items',8);
INSERT INTO "sqlite_sequence" VALUES('ingredients',10);
INSERT INTO "sqlite_sequence" VALUES('bar_ingredients',10);
INSERT INTO "sqlite_sequence" VALUES('visit_categories',6);
INSERT INTO "sqlite_sequence" VALUES('dishes',9);
INSERT INTO "sqlite_sequence" VALUES('dish_ingredients',14);
INSERT INTO "sqlite_sequence" VALUES('dish_tags',5);
INSERT INTO "sqlite_sequence" VALUES('dish_tag_map',8);
INSERT INTO "sqlite_sequence" VALUES('tables',5);
COMMIT;