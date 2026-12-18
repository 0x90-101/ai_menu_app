"""Run once from the local demo project: python seed_menu.py"""
import sqlite3
from pathlib import Path

# Price and estimated protein, fat, carbs per portion of each component.
BASES = [
    ("Овсянка", "Овсяные хлопья", 60, 140, 8, 4, 38),
    ("Рисовая каша", "Рис", 60, 150, 4, 1, 47),
    ("Гречневая каша", "Гречка", 60, 160, 8, 2, 39),
    ("Пшённая каша", "Пшено", 60, 150, 7, 2, 41),
    ("Киноа", "Киноа", 60, 210, 8, 4, 38),
]
FRUIT = [
    ("с бананом", "Банан", 100, 60, 1, 0, 22),
    ("с черникой", "Черника", 80, 110, 1, 0, 10),
    ("с яблоком", "Яблоко", 100, 50, 0, 0, 13),
    ("с клубникой", "Клубника", 100, 90, 1, 0, 8),
    ("с грушей", "Груша", 100, 70, 0, 0, 15),
]
MAINS = [
    ("Индейка", "Филе индейки", 150, 310, 34, 3, 0),
    ("Лосось", "Лосось", 150, 570, 30, 20, 0),
    ("Тофу", "Тофу", 150, 240, 18, 11, 3),
    ("Куриная грудка", "Куриная грудка", 150, 260, 34, 3, 0),
    ("Говядина", "Говядина", 150, 430, 30, 16, 0),
]
SIDES = [
    ("с брокколи", "Брокколи", 160, 120, 5, 1, 11),
    ("с картофелем", "Картофель", 180, 90, 4, 0, 31),
    ("с рисом", "Рис", 60, 80, 4, 1, 47),
    ("с гречкой", "Гречка", 60, 100, 8, 2, 39),
    ("с кабачком", "Кабачок", 160, 110, 2, 0, 5),
]

ALLERGEN_WORDS = {
    "рыба": ("рыб", "лосос", "тунц", "форел", "семг", "треск", "анчоус"),
    "молоко": ("молок", "сыр", "сливк", "сметан", "творог", "йогурт"),
    "орехи": ("орех", "миндал", "арахис", "фундук", "кешью", "фисташ"),
    "глютен": ("глютен", "пшен", "ржан", "ячмен", "хлеб", "сухар", "булк"),
}


def verified_tags(ingredients, category, base_name):
    evidence = " ".join(ingredients).casefold().replace("ё", "е")
    tags = [category]
    if not any(word in evidence for word in ("мяс", "курин", "индей", "говяд", "свин", "рыб", "лосос")):
        tags.append("вегетарианство")
    for allergen, words in ALLERGEN_WORDS.items():
        if not any(word in evidence for word in words):
            tags.append(f"без {allergen}")
    return tags


def seed(db):
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS demo_import (name TEXT PRIMARY KEY)")
    count = 0
    for bases, additions, category in [(BASES, FRUIT, "Завтрак"), (MAINS, SIDES, "Ужин")]:
        cat = db.execute("SELECT id FROM visit_categories WHERE name=?", (category,)).fetchone()
        for base in bases:
            for extra in additions:
                name = base[0] + " " + extra[0]
                if db.execute("SELECT 1 FROM dishes WHERE name=? UNION SELECT 1 FROM demo_import WHERE name=?", (name, name)).fetchone():
                    continue
                price, p, f, c = [base[i]+extra[i] for i in range(3, 7)]
                kcal = 4*(p+c)+9*f
                desc = f"{base[1]} {base[2]} г, {extra[1]} {extra[2]} г • ≈{kcal} ккал · Б {p} / Ж {f} / У {c} г"
                dish = db.execute("INSERT INTO dishes(name,description,price,category_id,is_available) VALUES(?,?,?,?,1)",
                                  (name, desc, price, cat[0] if cat else None)).lastrowid
                for _, ingredient, grams, *_ in (base, extra):
                    row = db.execute("SELECT id FROM ingredients WHERE name=? AND unit='г'", (ingredient,)).fetchone()
                    ingredient_id = row[0] if row else db.execute("INSERT INTO ingredients(name,unit,current_stock) VALUES(?,'г',5000)", (ingredient,)).lastrowid
                    db.execute("INSERT INTO dish_ingredients(dish_id,ingredient_id,quantity) VALUES(?,?,?)", (dish,ingredient_id,grams))
                tags = verified_tags([base[1], extra[1]], category, base[0])
                for tag in tags:
                    db.execute("INSERT OR IGNORE INTO dish_tags(name) VALUES(?)", (tag,))
                    db.execute("INSERT INTO dish_tag_map(dish_id,tag_id) SELECT ?,id FROM dish_tags WHERE name=?", (dish,tag))
                db.execute("INSERT INTO demo_import VALUES(?)", (name,))
                count += 1
    return count


if __name__ == "__main__":
    path = Path(__file__).with_name("restaurant.db")
    if not path.exists():
        raise SystemExit("Сначала запустите local_server.py")
    with sqlite3.connect(path) as db:
        with sqlite3.connect("before-menu-" + __import__("uuid").uuid4().hex + ".db") as backup:
            db.backup(backup)
        added = seed(db)
    print("Добавлено блюд:", added)
