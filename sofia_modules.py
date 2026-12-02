from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime
import uuid
from database import db
from sqlalchemy import text
from fastapi import Header
from pydantic import Field
from decimal import Decimal
from auth import get_current_user, get_user_age

class ExpectedItem(BaseModel):
    kind: str
    id: int
    name: str
    price: float

class OrderCreate(BaseModel):
    user_id: Optional[int] = None
    table_number: int
    dish_ids: List[int] = Field(default_factory=list)
    bar_item_ids: List[int] = Field(default_factory=list)
    expected_items: Optional[List[ExpectedItem]] = None


class PaymentRequest(BaseModel):
    order_id: str
    amount: float


class ReviewCreate(BaseModel):
    order_id: str
    rating: int  # 1–5
    comment: Optional[str] = None


class QRRequest(BaseModel):
    order_id: str


orders_router = APIRouter(prefix="/orders", tags=["Заказы"])
payments_router = APIRouter(prefix="/payments", tags=["Оплата"])
reviews_router = APIRouter(prefix="/reviews", tags=["Отзывы"])
kitchen_router = APIRouter(prefix="/kitchen", tags=["Кухня"])


def _table_exists(table_name: str) -> bool:
    try:
        inspector = db.engine
        from sqlalchemy import inspect
        inspector_obj = inspect(inspector)
        return table_name in inspector_obj.get_table_names()
    except:
        return False


def _column_exists(table_name: str, column_name: str) -> bool:
    try:
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        columns = inspector.get_columns(table_name)
        return any(col['name'] == column_name for col in columns)
    except:
        return False


@orders_router.get("/inventory/check", summary="Проверить наличие блюд")
async def check_inventory(dish_ids: str):
    try:
        ids = [int(x.strip()) for x in dish_ids.split(",")]
    except:
        raise HTTPException(400, "dish_ids — список через запятую")

    result = {}

    if not _table_exists('dishes'):
        raise HTTPException(500, "Таблица dishes не найдена в БД")

    with db.engine.connect() as conn:
        for dish_id in ids:
            dish_result = conn.execute(
                text("SELECT id, name, is_available FROM dishes WHERE id = :dish_id"),
                {"dish_id": dish_id}
            )
            dish = dish_result.fetchone()

            if dish:
                is_available = bool(dish.is_available) if hasattr(dish, 'is_available') else True
                result[dish_id] = {
                    "В наличии": is_available,
                    "Название": dish.name,
                    "Остаток": "Есть" if is_available else "Нет"
                }
            else:
                result[dish_id] = {"В наличии": False, "Остаток": "Блюдо не найдено"}

    return result


@orders_router.post("/", summary="Создать заказ")
async def create_order(
    order: OrderCreate,
    authorization: Optional[str] = Header(default=None)
):
    dish_ids = order.dish_ids
    bar_ids = order.bar_item_ids
    all_ids = dish_ids + bar_ids

    if not all_ids:
        raise HTTPException(400, "Корзина пуста")

    if len(all_ids) > 100:
        raise HTTPException(400, "Слишком много позиций")

    if any(item_id <= 0 for item_id in all_ids):
        raise HTTPException(400, "Некорректный ID позиции")

    current_user = None

    if authorization is not None:
        scheme, _, token = authorization.partition(" ")

        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Некорректный токен")

        current_user = await get_current_user(token)

    elif order.user_id is not None:
        raise HTTPException(401, "Необходима авторизация")

    expected = {
        (item.kind, item.id): item
        for item in (order.expected_items or [])
    }

    def check_price(kind, item):
        price = Decimal(str(item.price))

        if not price.is_finite() or price < 0:
            raise HTTPException(400, "Некорректная цена")

        if order.expected_items is not None:
            saved = expected.get((kind, item.id))

            if (
                saved is None
                or saved.name != item.name
                or Decimal(str(saved.price)) != price
            ):
                raise HTTPException(
                    409,
                    f"Меню изменилось: {item.name}. "
                    "Обновите меню и корзину"
                )

        return price

    def insert_with_id(conn, query, params):
        if conn.dialect.name == "postgresql":
            return conn.execute(
                text(query + " RETURNING id"),
                params
            ).scalar_one()

        result = conn.execute(text(query), params)
        return result.lastrowid

    with db.engine.begin() as conn:

        table = conn.execute(
            text("""
                SELECT id FROM tables
                WHERE table_number = :number
            """),
            {"number": order.table_number}
        ).fetchone()

        if not table:
            raise HTTPException(404, "Столик не найден")

        user_age = None

        if current_user is not None:
            user_id = int(current_user["user_id"])

            if (
                order.user_id is not None
                and order.user_id != user_id
            ):
                raise HTTPException(403, "Чужой аккаунт")

            user = conn.execute(
                text("""
                    SELECT id, login, birth_date
                    FROM users
                    WHERE id = :id
                """),
                {"id": user_id}
            ).fetchone()

            if not user or user.login != current_user["email"]:
                raise HTTPException(401, "Пользователь не найден")

            if user.birth_date:
                user_age = get_user_age(
                    str(user.birth_date)
                )

        else:
            guest_login = "guest_" + uuid.uuid4().hex

            user_id = insert_with_id(
                conn,
                """
                INSERT INTO users (login, password_hash)
                VALUES (:login, NULL)
                """,
                {"login": guest_login}
            )

        total_price = Decimal("0.00")

        # Проверяем обычные блюда

        for dish_id in dish_ids:
            dish = conn.execute(
                text("""
                    SELECT id, name, price, is_available
                    FROM dishes
                    WHERE id = :id
                """),
                {"id": dish_id}
            ).fetchone()

            if not dish:
                raise HTTPException(
                    404, f"Блюдо {dish_id} не найдено"
                )

            if not dish.is_available:
                raise HTTPException(
                    400, f"{dish.name} недоступно"
                )

            if (
                _table_exists("dish_tag_map")
                and _table_exists("dish_tags")
            ):
                tags = conn.execute(
                    text("""
                        SELECT dt.name
                        FROM dish_tag_map dm
                        JOIN dish_tags dt
                          ON dm.tag_id = dt.id
                        WHERE dm.dish_id = :id
                    """),
                    {"id": dish_id}
                ).scalars().all()

                alcoholic = any(
                    "алкоголь" in str(tag).casefold()
                    for tag in tags
                )

                if alcoholic and (
                    user_age is None or user_age < 18
                ):
                    raise HTTPException(
                        403, "Возрастное ограничение 18+"
                    )

            total_price += check_price("dish", dish)

        # Проверяем напитки из бара

        for bar_id in bar_ids:
            drink = conn.execute(
                text("""
                    SELECT id, name, price,
                           is_available, is_alcoholic
                    FROM bar_items
                    WHERE id = :id
                """),
                {"id": bar_id}
            ).fetchone()

            if not drink:
                raise HTTPException(
                    404, f"Напиток {bar_id} не найден"
                )

            if not drink.is_available:
                raise HTTPException(
                    400, f"{drink.name} недоступен"
                )

            if drink.is_alcoholic is None:
                raise HTTPException(
                    400, "Не указан тип напитка"
                )

            if drink.is_alcoholic and (
                user_age is None or user_age < 18
            ):
                raise HTTPException(
                    403,
                    "Для заказа алкоголя необходим "
                    "аккаунт с подтвержденным возрастом 18+"
                )

            total_price += check_price("bar", drink)

        # Создаём общий заказ

        status_val = "В обработке"

        order_db_id = insert_with_id(
            conn,
            """
            INSERT INTO orders (
                user_id,
                table_number,
                created_at,
                status,
                total_price
            )
            VALUES (
                :user_id,
                :table_number,
                :created_at,
                :status,
                :total_price
            )
            """,
            {
                "user_id": user_id,
                "table_number": order.table_number,
                "created_at": datetime.now(),
                "status": status_val,
                "total_price": float(total_price)
            }
        )

        # Записываем блюда

        for dish_id in dish_ids:
            conn.execute(
                text("""
                    INSERT INTO order_items (
                        order_id,
                        dish_id,
                        bar_item_id
                    )
                    VALUES (:order_id, :dish_id, NULL)
                """),
                {
                    "order_id": order_db_id,
                    "dish_id": dish_id
                }
            )

        # Записываем напитки

        for bar_id in bar_ids:
            conn.execute(
                text("""
                    INSERT INTO order_items (
                        order_id,
                        dish_id,
                        bar_item_id
                    )
                    VALUES (:order_id, NULL, :bar_id)
                """),
                {
                    "order_id": order_db_id,
                    "bar_id": bar_id
                }
            )

        return {
            "success": True,
            "order_id": str(order_db_id),
            "db_order_id": order_db_id,
            "status": status_val,
            "total_price": float(total_price),
            "message": "Заказ создан успешно"
        }

@orders_router.get("/bar-menu", summary="Меню бара")
async def bar_menu(user_id: int):
    if not _table_exists('bar_items'):
        raise HTTPException(404, "Меню бара не найдено")

    with db.engine.connect() as conn:
        if _column_exists('users', 'birth_date'):
            user_result = conn.execute(
                text("SELECT birth_date FROM users WHERE id = :user_id"),
                {"user_id": user_id}
            )
            user = user_result.fetchone()

            is_minor = False
            if user and hasattr(user, 'birth_date') and user.birth_date:
                try:
                    from datetime import date
                    birth_date = datetime.strptime(user.birth_date, "%Y-%m-%d").date()
                    today = date.today()
                    user_age = today.year - birth_date.year - (
                                (today.month, today.day) < (birth_date.month, birth_date.day))
                    is_minor = user_age < 18
                except:
                    is_minor = False
        else:
            is_minor = False

        if is_minor and _column_exists('bar_items', 'is_alcoholic'):
            query = """
                SELECT id, name, description, price, strength
                FROM bar_items 
                WHERE is_alcoholic = 0 AND is_available = 1
                ORDER BY name
            """
            message = "Алкоголь недоступен для несовершеннолетних"
        else:
            if _column_exists('bar_items', 'is_alcoholic'):
                query = """
                    SELECT id, name, description, price, strength,
                           CASE WHEN is_alcoholic = 1 THEN 'Алкогольный' ELSE 'Безалкогольный' END as type
                    FROM bar_items 
                    WHERE is_available = 1
                    ORDER BY is_alcoholic DESC, name
                """
            else:
                query = """
                    SELECT id, name, description, price, strength
                    FROM bar_items 
                    WHERE is_available = 1
                    ORDER BY name
                """
            message = "Меню бара"

        items_result = conn.execute(text(query))
        items = []
        for row in items_result:
            item = dict(row._mapping)
            item['price'] = float(item['price'])
            items.append(item)

        return {
            "Сообщение": message,
            "Напитки": items
        }


@orders_router.get("/{order_id}", summary="Получить информацию о заказе")
async def get_order(order_id: str):
    try:
        order_num_id = int(order_id)
    except:
        order_num_id = None

    if not _table_exists('orders'):
        raise HTTPException(404, "Заказы не найдены")

    with db.engine.connect() as conn:
        if order_num_id:
            if _table_exists('users'):
                order_result = conn.execute(
                    text("""
                        SELECT o.*, u.login as user_login
                        FROM orders o
                        LEFT JOIN users u ON o.user_id = u.id
                        WHERE o.id = :id
                    """),
                    {"id": order_num_id}
                )
            else:
                order_result = conn.execute(
                    text("SELECT * FROM orders WHERE id = :id"),
                    {"id": order_num_id}
                )
        else:
            if _table_exists('users'):
                order_result = conn.execute(
                    text("""
                        SELECT o.*, u.login as user_login
                        FROM orders o
                        LEFT JOIN users u ON o.user_id = u.id
                        WHERE CAST(o.id as TEXT) = :order_id
                    """),
                    {"order_id": order_id}
                )
            else:
                order_result = conn.execute(
                    text("SELECT * FROM orders WHERE CAST(id as TEXT) = :order_id"),
                    {"order_id": order_id}
                )

        order = order_result.fetchone()
        if not order:
            raise HTTPException(404, "Заказ не найден")

        items = []
        total_price = 0.0

        if _table_exists('order_items'):
            items_query = """
                SELECT 
                    CASE 
                        WHEN oi.dish_id IS NOT NULL THEN 'Блюдо'
                        WHEN oi.bar_item_id IS NOT NULL THEN 'Напиток'
                        ELSE 'Неизвестно'
                    END as type,
                    COALESCE(d.name, bi.name) as name,
                    COALESCE(d.price, bi.price) as price
                FROM order_items oi
                LEFT JOIN dishes d ON oi.dish_id = d.id
                LEFT JOIN bar_items bi ON oi.bar_item_id = bi.id
                WHERE oi.order_id = :order_id
            """

            if not _table_exists('bar_items'):
                items_query = """
                    SELECT 
                        'Блюдо' as type,
                        d.name as name,
                        d.price as price
                    FROM order_items oi
                    LEFT JOIN dishes d ON oi.dish_id = d.id
                    WHERE oi.order_id = :order_id AND oi.dish_id IS NOT NULL
                """

            items_result = conn.execute(text(items_query), {"order_id": order.id})

            for item in items_result:
                item_dict = dict(item._mapping)
                if 'price' in item_dict:
                    item_dict['price'] = float(item_dict['price'])
                    total_price += item_dict['price']
                items.append(item_dict)

        order_dict = dict(order._mapping)
        order_dict['total_price'] = float(order_dict.get('total_price', total_price))
        order_dict['items'] = items

        return order_dict


@kitchen_router.get("/orders/new", summary="Новые заказы для кухни")
async def get_new_orders_for_kitchen():
    if not _table_exists('orders'):
        return {"new_orders": [], "count": 0}

    with db.engine.connect() as conn:
        if _table_exists('users') and _table_exists('order_items'):
            query = """
                SELECT o.*, u.login as user_login,
                       COUNT(oi.id) as items_count
                FROM orders o
                LEFT JOIN users u ON o.user_id = u.id
                LEFT JOIN order_items oi ON o.id = oi.order_id
                WHERE o.status = 'В обработке' OR o.status = 'новый'
                GROUP BY o.id
                ORDER BY o.created_at
            """
        elif _table_exists('users'):
            query = """
                SELECT o.*, u.login as user_login,
                       0 as items_count
                FROM orders o
                LEFT JOIN users u ON o.user_id = u.id
                WHERE o.status = 'В обработке' OR o.status = 'новый'
                ORDER BY o.created_at
            """
        else:
            query = """
                SELECT o.*, '' as user_login,
                       0 as items_count
                FROM orders o
                WHERE o.status = 'В обработке' OR o.status = 'новый'
                ORDER BY o.created_at
            """

        result = conn.execute(text(query))
        orders = []
        for row in result:
            order = dict(row._mapping)
            order['total_price'] = float(order.get('total_price', 0))
            orders.append(order)

        return {
            "new_orders": orders,
            "count": len(orders)
        }


@kitchen_router.post("/orders/{order_id}/accept", summary="Принять заказ на кухне")
async def accept_order(order_id: str):
    try:
        order_num_id = int(order_id)
    except:
        order_num_id = None

    if not _table_exists('orders'):
        raise HTTPException(404, "Таблица orders не найдена")

    with db.engine.connect() as conn:
        if order_num_id:
            result = conn.execute(
                text("""
                    UPDATE orders 
                    SET status = 'Заказ принят'
                    WHERE id = :id AND (status = 'В обработке' OR status = 'новый')
                """),
                {"id": order_num_id}
            )
        else:
            result = conn.execute(
                text("""
                    UPDATE orders 
                    SET status = 'Заказ принят'
                    WHERE CAST(id as TEXT) = :order_id AND (status = 'В обработке' OR status = 'новый')
                """),
                {"order_id": order_id}
            )

        conn.commit()

        if result.rowcount > 0:
            return {"message": "Заказ принят на кухню"}
        else:
            raise HTTPException(400, "Заказ не найден или уже принят")


@payments_router.get("/qr/{order_id}", summary="Генерация QR-кода")
async def get_payment_qr(order_id: str):
    try:
        order_num_id = int(order_id)
    except:
        order_num_id = None

    if not _table_exists('orders'):
        raise HTTPException(404, "Заказ не найден")

    with db.engine.connect() as conn:
        if order_num_id:
            if _table_exists('users'):
                result = conn.execute(
                    text("""
                        SELECT o.id, o.total_price, o.status, u.login
                        FROM orders o
                        LEFT JOIN users u ON o.user_id = u.id
                        WHERE o.id = :id
                    """),
                    {"id": order_num_id}
                )
            else:
                result = conn.execute(
                    text("SELECT id, total_price, status FROM orders WHERE id = :id"),
                    {"id": order_num_id}
                )
        else:
            if _table_exists('users'):
                result = conn.execute(
                    text("""
                        SELECT o.id, o.total_price, o.status, u.login
                        FROM orders o
                        LEFT JOIN users u ON o.user_id = u.id
                        WHERE CAST(o.id as TEXT) = :order_id
                    """),
                    {"order_id": order_id}
                )
            else:
                result = conn.execute(
                    text("SELECT id, total_price, status FROM orders WHERE CAST(id as TEXT) = :order_id"),
                    {"order_id": order_id}
                )

        order = result.fetchone()
        if not order:
            raise HTTPException(404, "Заказ не найден")

        status = getattr(order, 'status', '')
        if status in ['Оплачен', 'Выполнен']:
            raise HTTPException(400, "Заказ уже оплачен")

        amount = float(order.total_price or 0)

        payment_url = f"t.me/send?start=IVp8IUrb6VAZ={order_id}&amount={amount}"

        return {
            "order_id": order_id,
            "amount": amount,
            "payment_url": payment_url,
            "qr_data": payment_url,
            "status": status
        }


@payments_router.post("/pay", summary="Оплатить заказ")
async def pay(payment: PaymentRequest):
    try:
        order_num_id = int(payment.order_id)
    except:
        order_num_id = None

    if not _table_exists('orders'):
        raise HTTPException(404, "Заказ не найден")

    with db.engine.connect() as conn:
        if order_num_id:
            result = conn.execute(
                text("SELECT id, total_price, status FROM orders WHERE id = :id"),
                {"id": order_num_id}
            )
        else:
            result = conn.execute(
                text("SELECT id, total_price, status FROM orders WHERE CAST(id as TEXT) = :order_id"),
                {"order_id": payment.order_id}
            )

        order = result.fetchone()
        if not order:
            raise HTTPException(404, "Заказ не найден")

        status = getattr(order, 'status', '')
        if status == 'Оплачен':
            raise HTTPException(400, "Заказ уже оплачен")

        expected_amount = float(order.total_price or 0)
        if abs(payment.amount - expected_amount) > 0.01:
            raise HTTPException(400, f"Сумма не совпадает. Ожидалось: {expected_amount}")

        if order_num_id:
            conn.execute(
                text("UPDATE orders SET status = 'Оплачен' WHERE id = :id"),
                {"id": order_num_id}
            )
        else:
            conn.execute(
                text("UPDATE orders SET status = 'Оплачен' WHERE CAST(id as TEXT) = :order_id"),
                {"order_id": payment.order_id}
            )

        payment_id = str(uuid.uuid4())[:8]
        conn.commit()

        return {
            "success": True,
            "payment_id": payment_id,
            "message": "Оплата прошла успешно",
            "order_id": payment.order_id,
            "amount": payment.amount
        }


@reviews_router.post("/", summary="Оставить отзыв")
async def add_review(review: ReviewCreate):
    if not _table_exists('orders'):
        raise HTTPException(404, "Заказ не найден")

    with db.engine.connect() as conn:
        try:
            order_id_int = int(review.order_id)
            result = conn.execute(
                text("SELECT id, status FROM orders WHERE id = :id"),
                {"id": order_id_int}
            )
        except:
            result = conn.execute(
                text("SELECT id, status FROM orders WHERE CAST(id as TEXT) = :order_id"),
                {"order_id": review.order_id}
            )

        order = result.fetchone()
        if not order:
            raise HTTPException(404, "Заказ не найден")

        status = getattr(order, 'status', '')
        if status != 'Оплачен':
            raise HTTPException(400, "Можно оставить отзыв только после оплаты")

        if not (1 <= review.rating <= 5):
            raise HTTPException(400, "Рейтинг должен быть от 1 до 5")

        review_id = str(uuid.uuid4())[:8]

        return {
            "success": True,
            "message": "Отзыв добавлен",
            "review_id": review_id,
            "rating": review.rating,
            "comment": review.comment
        }