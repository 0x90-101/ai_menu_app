import sqlite3
import json
from typing import Optional, List, Dict, Any
from datetime import datetime
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from database import db

mobile_router = APIRouter(
    prefix="/mobile",
    tags=["Мобильное приложение"],
    responses={404: {"description": "Не найдено"}}
)


class GuestData(BaseModel):
    category: str
    allergies: List[str] = []
    restrictions: List[str] = []
    preferences: List[str] = []
    table_number: int
    birth_date: Optional[str] = None  # Добавляем дату рождения (формат YYYY-MM-DD)


class OrderUpdate(BaseModel):
    order_id: int
    dish_ids: Optional[List[int]] = None
    bar_item_ids: Optional[List[int]] = None


class MobileGuestHandler:
    def __init__(self, db_path: str = "restaurant.db"):
        self.db_path = db_path
        self.conn = None

    def connect(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row

    def disconnect(self):
        if self.conn:
            self.conn.close()

    def create_guest_user(self,
                          category: str,
                          allergies: List[str],
                          restrictions: List[str],
                          preferences: List[str],
                          table_number: int,
                          birth_date: Optional[str] = None) -> Dict[str, Any]:
        try:
            self.connect()
            cursor = self.conn.cursor()

            # Проверка существования стола
            cursor.execute('SELECT id FROM tables WHERE table_number = ?', (table_number,))
            table_exists = cursor.fetchone()
            if not table_exists:
                return {
                    "success": False,
                    "error": f"Стол №{table_number} не существует",
                    "message": "Указанный стол не найден в системе"
                }

            allergies_str = ", ".join(allergies) if allergies else "Нет аллергии"
            restrictions_str = ", ".join(restrictions) if restrictions else "Нет ограничений"
            preferences_str = ", ".join(preferences) if preferences else "Любое"

            guest_login = f"guest_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

            # Сохраняем дату рождения в таблицу users (колонка birth_date)
            cursor.execute('''
                INSERT INTO users (login, password_hash, birth_date, diet_type, meal_style)
                VALUES (?, ?, ?, ?, ?)
            ''', (guest_login, None, birth_date, restrictions_str, allergies_str))

            user_id = cursor.lastrowid

            # Создаём заказ для гостя
            cursor.execute('''
                INSERT INTO orders (user_id, created_at, status, total_price, table_number)
                VALUES (?, ?, ?, ?, ?)
            ''', (user_id, datetime.now(), 'новый', 0.0, table_number))

            order_id = cursor.lastrowid

            self.conn.commit()

            return {
                "success": True,
                "user_id": user_id,
                "order_id": order_id,
                "guest_login": guest_login,
                "birth_date": birth_date,
                "message": "Данные гостя сохранены успешно",
                "data": {
                    "category": category,
                    "allergies": allergies_str,
                    "restrictions": restrictions_str,
                    "preferences": preferences_str,
                    "table_number": table_number,
                    "birth_date": birth_date
                }
            }

        except Exception as e:
            if self.conn:
                self.conn.rollback()
            return {
                "success": False,
                "error": str(e),
                "message": "Ошибка при сохранении данных гостя"
            }
        finally:
            self.disconnect()

    def get_guest_by_table(self, table_number: int) -> List[Dict[str, Any]]:
        try:
            self.connect()
            cursor = self.conn.cursor()
            cursor.execute('''
                SELECT u.*, o.created_at, o.status, o.id as order_id, o.total_price
                FROM users u
                LEFT JOIN orders o ON u.id = o.user_id
                WHERE o.table_number = ? AND u.login LIKE 'guest_%'
                ORDER BY o.created_at DESC
            ''', (table_number,))
            guests = [dict(row) for row in cursor.fetchall()]
            return guests
        except Exception as e:
            print(f"Ошибка при получении гостей: {e}")
            return []
        finally:
            self.disconnect()

    def update_guest_order(self, order_id: int, dish_ids: List[int] = None,
                           bar_item_ids: List[int] = None) -> Dict[str, Any]:
        try:
            self.connect()
            cursor = self.conn.cursor()
            total_price = 0.0

            if dish_ids:
                for dish_id in dish_ids:
                    cursor.execute('SELECT price FROM dishes WHERE id = ? AND is_available = 1', (dish_id,))
                    dish_row = cursor.fetchone()
                    if dish_row:
                        dish_price = dish_row[0]
                        cursor.execute('''
                            INSERT INTO order_items (order_id, dish_id, bar_item_id)
                            VALUES (?, ?, NULL)
                        ''', (order_id, dish_id))
                        total_price += dish_price

            if bar_item_ids:
                for item_id in bar_item_ids:
                    cursor.execute('SELECT price FROM bar_items WHERE id = ? AND is_available = 1', (item_id,))
                    item_row = cursor.fetchone()
                    if item_row:
                        item_price = item_row[0]
                        cursor.execute('''
                            INSERT INTO order_items (order_id, dish_id, bar_item_id)
                            VALUES (?, NULL, ?)
                        ''', (order_id, item_id))
                        total_price += item_price

            if total_price > 0:
                cursor.execute('''
                    UPDATE orders 
                    SET total_price = total_price + ? 
                    WHERE id = ?
                ''', (total_price, order_id))

            self.conn.commit()
            return {
                "success": True,
                "order_id": order_id,
                "total_added": total_price,
                "message": "Заказ обновлен успешно"
            }
        except Exception as e:
            if self.conn:
                self.conn.rollback()
            return {
                "success": False,
                "error": str(e),
                "message": "Ошибка при обновлении заказа"
            }
        finally:
            self.disconnect()

    def get_menu_dishes(self) -> List[Dict[str, Any]]:
        try:
            # Use the same engine as the rest of the application.  The old
            # implementation always opened a local restaurant.db, so when
            # DATABASE_URL pointed elsewhere the Android API saw an empty or
            # stale database.
            with db.engine.connect() as conn:
                result = conn.execute(text('''
                SELECT d.*, c.name as category_name 
                FROM dishes d
                LEFT JOIN visit_categories c ON d.category_id = c.id
                WHERE d.is_available
                ORDER BY d.name
                '''))
                dishes = []
                for row in result.fetchall():
                    dish = dict(row._mapping)
                    if isinstance(dish.get('characteristics'), str):
                        try:
                            dish['characteristics'] = json.loads(dish['characteristics'] or '{}')
                        except json.JSONDecodeError:
                            dish['characteristics'] = {}
                    elif dish.get('characteristics') is None:
                        dish['characteristics'] = {}
                    dishes.append(dish)
                return dishes
        except Exception as e:
            print(f"Ошибка при получении блюд: {e}")
            return []

    def get_menu_drinks(self) -> List[Dict[str, Any]]:
        try:
            self.connect()
            cursor = self.conn.cursor()
            cursor.execute('''
                SELECT * FROM bar_items 
                WHERE is_available = 1
                ORDER BY name
            ''')
            drinks = [dict(row) for row in cursor.fetchall()]
            return drinks
        except Exception as e:
            print(f"Ошибка при получении напитков: {e}")
            return []
        finally:
            self.disconnect()

    def get_visit_categories(self) -> List[Dict[str, Any]]:
        try:
            self.connect()
            cursor = self.conn.cursor()
            cursor.execute('SELECT id, name FROM visit_categories ORDER BY name')
            return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"Ошибка при получении категорий: {e}")
            return []
        finally:
            self.disconnect()

    def complete_guest_session(self, table_number: int) -> Dict[str, Any]:
        try:
            self.connect()
            cursor = self.conn.cursor()
            cursor.execute('''
                UPDATE orders 
                SET status = 'завершен' 
                WHERE table_number = ? AND status = 'новый'
            ''', (table_number,))
            self.conn.commit()
            return {
                "success": True,
                "table_number": table_number,
                "message": f"Сессия для стола {table_number} завершена"
            }
        except Exception as e:
            if self.conn:
                self.conn.rollback()
            return {
                "success": False,
                "error": str(e),
                "message": "Ошибка при завершении сессии"
            }
        finally:
            self.disconnect()


guest_handler = MobileGuestHandler()


@mobile_router.post("/guest/register", summary="Регистрация пользователя")
async def register_guest(guest_data: GuestData):
    result = guest_handler.create_guest_user(
        category=guest_data.category,
        allergies=guest_data.allergies,
        restrictions=guest_data.restrictions,
        preferences=guest_data.preferences,
        table_number=guest_data.table_number,
        birth_date=guest_data.birth_date
    )
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@mobile_router.get("/guest/table/{table_number}", summary="Получить инфо о гостях за столом")
async def get_table_guests(table_number: int):
    guests = guest_handler.get_guest_by_table(table_number)
    return {
        "table_number": table_number,
        "guests_count": len(guests),
        "guests": guests
    }


@mobile_router.post("/guest/order/update", summary="Обновить заказ гостя")
async def update_guest_order(order_update: OrderUpdate):
    result = guest_handler.update_guest_order(
        order_id=order_update.order_id,
        dish_ids=order_update.dish_ids,
        bar_item_ids=order_update.bar_item_ids
    )
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@mobile_router.get("/menu/dishes", summary="Получить доступные блюда для меню")
async def get_menu_dishes():
    dishes = guest_handler.get_menu_dishes()
    return {
        "success": True,
        "dishes": dishes,
        "count": len(dishes)
    }


@mobile_router.get("/menu/drinks", summary="Получить доступные напитки для меню")
async def get_menu_drinks():
    drinks = guest_handler.get_menu_drinks()
    return {
        "success": True,
        "drinks": drinks,
        "count": len(drinks)
    }


@mobile_router.get("/menu/all", summary="Получить всё меню")
async def get_full_menu():
    dishes = guest_handler.get_menu_dishes()
    drinks = guest_handler.get_menu_drinks()
    return {
        "success": True,
        "dishes": dishes,
        "drinks": drinks,
        "total_dishes": len(dishes),
        "total_drinks": len(drinks),
        "total_items": len(dishes) + len(drinks)
    }


@mobile_router.post("/guest/table/{table_number}/complete", summary="Закончить сессию гостей")
async def complete_table_session(table_number: int):
    result = guest_handler.complete_guest_session(table_number)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@mobile_router.get("/categories", summary="Получить категории посещений")
async def get_categories():
    categories = guest_handler.get_visit_categories()
    return {
        "success": True,
        "categories": categories,
        "count": len(categories)
    }
