from datetime import datetime, timedelta
from fastapi import Header, UploadFile, File
from pathlib import Path
import shutil
import uuid
import json
from sqlalchemy import text
import secrets

_report_sessions = {}
from typing import List, Optional
from fastapi import HTTPException, Query, APIRouter, Depends, status
from pydantic import BaseModel, Field
import hashlib
import time
import logging

from storage import visitor_submissions, session_flags
from database import db
from integration_service import sync_onec
from allergy_tagging import tag_dishes_for_allergy

logger = logging.getLogger(__name__)

# Создаем роутер для админских эндпоинтов
admin_router = APIRouter(
    prefix="/admin",
    tags=["Админ"],
    responses={404: {"description": "Не найдено"}}
)

class AdminLoginRequest(BaseModel):
    login: str
    password: str

    model_config = {
        "json_schema_extra": {
            "example": {
                "login": "admin",
                "password": "password123"
            }
        }
    }

class AdminLoginResponse(BaseModel):
    token: str
    role: str
    user_id: int
    login: str

class AdminUserResponse(BaseModel):
    id: int
    login: str
    role: str

    class Config:
        from_attributes = True

class AdminUserCreate(BaseModel):
    login: str
    password: str
    role: str = "waiter"

    model_config = {
        "json_schema_extra": {
            "example": {
                "login": "waiter1",
                "password": "password123",
                "role": "waiter"
            }
        }
    }

class AdminUserUpdate(BaseModel):
    login: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None

    model_config = {
        "json_schema_extra": {
            "example": {
                "login": "updated_waiter",
                "password": "newpassword456",
                "role": "waiter"
            }
        }
    }

class UserFromDB(BaseModel):
    id: Optional[int] = None
    login: Optional[str] = None
    birth_date: Optional[str] = None
    diet_type: Optional[str] = None
    meal_style: Optional[str] = None

    class Config:
        from_attributes = True

class Category(BaseModel):
    id: Optional[int] = None
    name: str
    description: Optional[str] = None

    class Config:
        from_attributes = True

class DishCreate(BaseModel):
    name: str
    description: Optional[str] = None
    price: float
    category_id: Optional[int] = None
    is_available: bool = True
    image_width: Optional[int] = None
    image_height: Optional[int] = None
    characteristics: dict[str, str] = Field(default_factory=dict)

class DishResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    price: float
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    is_available: bool = True
    image_url: Optional[str] = None
    image_width: Optional[int] = None
    image_height: Optional[int] = None
    characteristics: dict[str, str] = Field(default_factory=dict)

    class Config:
        from_attributes = True

class DishUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    price: Optional[float] = None
    category_id: Optional[int] = None
    is_available: Optional[bool] = None
    image_url: Optional[str] = None
    image_width: Optional[int] = None
    image_height: Optional[int] = None
    characteristics: Optional[dict[str, str]] = None

class ImageSettings(BaseModel):
    max_image_size_mb: int = Field(ge=1, le=100)
    default_image_width: int = Field(ge=1, le=4000)
    default_image_height: int = Field(ge=1, le=4000)

class BarItemResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    price: float
    is_alcoholic: bool
    strength: Optional[float] = None
    is_available: bool

    class Config:
        from_attributes = True

class BarItemCreate(BaseModel):
    name: str
    description: Optional[str] = None
    price: float
    is_alcoholic: bool
    strength: Optional[float] = None
    is_available: bool = True

class BarItemUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    price: Optional[float] = None
    is_alcoholic: Optional[bool] = None
    strength: Optional[float] = None
    is_available: Optional[bool] = None

class IngredientResponse(BaseModel):
    id: int
    name: str
    unit: str
    current_stock: float
    min_stock_level: float

    class Config:
        from_attributes = True

class IngredientCreate(BaseModel):
    name: str
    unit: str
    current_stock: float = 0.0
    min_stock_level: float = 0.0

class IngredientUpdate(BaseModel):
    name: Optional[str] = None
    unit: Optional[str] = None
    current_stock: Optional[float] = None
    min_stock_level: Optional[float] = None

class AllergyResponse(BaseModel):
    id: int
    name: str
    description: str = ""

class AllergyCreate(BaseModel):
    name: str
    description: str = ""

class AllergyUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None

def require_superuser(authorization: str = Header("")):
    token = authorization.removeprefix("Bearer ")
    session = _report_sessions.get(token)
    if not session or session[1] <= time.monotonic():
        raise HTTPException(401, "Войдите заново")
    with db.engine.connect() as conn:
        role = conn.execute(
            text("SELECT role FROM admin_users WHERE id=:id"),
            {"id": session[0]},
        ).scalar()
    if role not in {"superuser", "admin"}:
        raise HTTPException(403, "Только для администратора")

@admin_router.get("/image-settings", response_model=ImageSettings)
async def get_image_settings():
    return db.get_app_settings()

@admin_router.put("/image-settings", response_model=ImageSettings)
async def update_image_settings(settings: ImageSettings, _=Depends(require_superuser)):
    return db.update_app_settings(settings.model_dump())

@admin_router.post("/admins/login",
                   response_model=AdminLoginResponse,
                   summary="Вход администратора",
                   description="Аутентификация администратора в системе")
async def admin_login(login_data: AdminLoginRequest):
    try:
        admin_data = db.verify_admin_password(login_data.login, login_data.password)

        if not admin_data:
            raise HTTPException(
                status_code=401,
                detail="Неверный логин или пароль"
            )

        token = secrets.token_urlsafe(32)
        if admin_data["role"] in {"superuser", "admin"}:
            now = time.monotonic()
            for old, (_, expiry) in list(_report_sessions.items()):
                if expiry <= now:
                    _report_sessions.pop(old, None)
            _report_sessions[token] = (admin_data["id"], now + 28800)

        return {
            "token": token,
            "role": admin_data['role'],
            "user_id": admin_data['id'],
            "login": admin_data['login']
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Ошибка при входе: {str(e)}"
        )

@admin_router.get("/admins",
                  response_model=List[AdminUserResponse],
                  summary="Получить всех администраторов",
                  description="Возвращает список всех администраторов системы без паролей")
async def get_all_admin_users():
    try:
        admins = db.get_all_admin_users()
        return admins
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.post("/admins",
                   response_model=AdminUserResponse,
                   summary="Создать нового пользователя системы",
                   description="Создает нового пользователя с правами superuser/cook/waiter")
async def create_admin_user(admin: AdminUserCreate):
    try:
        if not admin.login or len(admin.login) < 3:
            raise HTTPException(status_code=400, detail="Логин должен быть не менее 3 символов")

        if not admin.password:
            raise HTTPException(status_code=400, detail="Пароль не может быть пустым")

        valid_roles = ["superuser", "admin", "cook", "waiter"]
        if admin.role not in valid_roles:
            raise HTTPException(
                status_code=400,
                detail=f"Роль должна быть одна из: {', '.join(valid_roles)}"
            )

        admin_data = {
            "login": admin.login,
            "password_hash": admin.password,
            "role": admin.role
        }

        created_admin = db.create_admin_user(admin_data)
        return created_admin
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.put("/admins/{admin_id}",
                  response_model=AdminUserResponse,
                  summary="Обновить пользователя системы",
                  description="Обновляет логин, пароль и/или роль пользователя")
async def update_admin_user(admin_id: int, admin: AdminUserUpdate):
    try:
        update_data = admin.model_dump(exclude_unset=True, exclude_none=True)
        if not update_data:
            raise HTTPException(status_code=400, detail="Нет данных для обновления")

        if 'login' in update_data and update_data['login'] and len(update_data['login']) < 3:
            raise HTTPException(status_code=400, detail="Логин должен быть не менее 3 символов")

        if 'password' in update_data and update_data['password']:
            password = update_data['password']
            if not password:
                raise HTTPException(status_code=400, detail="Пароль не может быть пустой строкой")
            if len(password) < 3:
                raise HTTPException(status_code=400, detail="Пароль должен быть не менее 3 символов")

        if 'role' in update_data and update_data['role']:
            valid_roles = ["superuser", "admin", "cook", "waiter"]
            if update_data['role'] not in valid_roles:
                raise HTTPException(
                    status_code=400,
                    detail=f"Роль должна быть одна из: {', '.join(valid_roles)}"
                )

        updated_admin = db.update_admin_user(admin_id, update_data)
        if not updated_admin:
            raise HTTPException(status_code=404, detail="Пользователь не найден")

        return updated_admin
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.delete("/admins/{admin_id}",
                     summary="Удалить администратора",
                     description="Удаляет администратора по ID. Нельзя удалить последнего администратора.")
async def delete_admin_user(admin_id: int):
    try:
        success = db.delete_admin_user(admin_id)
        if not success:
            raise HTTPException(status_code=404, detail="Администратор не найден")

        return {
            "success": True,
            "message": f"Администратор с ID {admin_id} удален",
            "deleted_id": admin_id
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.get("/users", response_model=List[UserFromDB], summary="Получить всех пользователей")
async def get_all_users():
    try:
        users = db.get_all_users()
        return users
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.delete("/users/{user_id}", summary="Удалить пользователя")
async def delete_user(user_id: int):
    try:
        success = db.delete_user(user_id)
        if not success:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        return {
            "success": True,
            "message": f"Пользователь с ID {user_id} удален",
            "deleted_id": user_id
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.get("/users/count", summary="Получить число пользователей")
async def get_users_count():
    try:
        count = db.get_users_count()
        return {
            "success": True,
            "count": count,
            "message": f"В базе данных {count} пользователей"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.get("/dishes", response_model=List[DishResponse], summary="Получить все блюда")
async def get_all_dishes(
        category_id: Optional[int] = Query(None, description="Фильтр по категории"),
        available_only: bool = Query(False, description="Только доступные блюда")
):
    try:
        dishes = db.get_all_dishes(category_id=category_id, available_only=available_only)
        return dishes
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/dishes/{dish_id}", response_model=DishResponse, summary="Получить блюдо")
async def get_dish(dish_id: int):
    dish = db.get_dish_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Блюдо не найдено")
    return dish

@admin_router.post("/dishes", response_model=DishResponse, summary="Создать блюдо")
async def create_dish(dish: DishCreate):
    try:
        created_dish = db.create_dish(dish.model_dump())
        return created_dish
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.put("/dishes/{dish_id}", response_model=DishResponse, summary="Изменить блюдо")
async def update_dish(dish_id: int, dish: DishUpdate):
    try:
        update_data = {k: v for k, v in dish.model_dump().items() if v is not None}
        updated_dish = db.update_dish(dish_id, update_data)
        if not updated_dish:
            raise HTTPException(status_code=404, detail="Блюдо не найдено")
        return updated_dish
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.delete("/dishes/{dish_id}", summary="Удалить блюдо")
async def delete_dish(dish_id: int):
    success = db.delete_dish(dish_id)
    if not success:
        raise HTTPException(status_code=404, detail="Блюдо не найдено")
    return {"success": True, "message": f"Блюдо с ID {dish_id} удалено"}


@admin_router.post("/dishes/{dish_id}/image", response_model=DishResponse, summary="Загрузить изображение блюда")
async def upload_dish_image(
    dish_id: int,
    image: UploadFile = File(...),
    width: Optional[int] = Query(None, ge=1, le=4000),
    height: Optional[int] = Query(None, ge=1, le=4000),
):
    # В админке файл отправляется отдельным multipart-запросом после сохранения
    # самого блюда. Поэтому здесь уже есть dish_id, к которому привязываем фото.
    dish = db.get_dish_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Блюдо не найдено")
    # Проверяем MIME-тип файла до записи на диск. Расширение берём из этого
    # списка, а имя файла от пользователя не используем.
    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    suffix = allowed.get((image.content_type or '').lower())
    if not suffix:
        raise HTTPException(status_code=415, detail="Поддерживаются JPG, PNG и WEBP")
    # Лимит и размеры читаются из БД, поэтому администратор может изменить их
    # через интерфейс без изменения исходного кода.
    settings = db.get_app_settings()
    max_size = settings.get('max_image_size_mb', 10) * 1024 * 1024
    width = width or settings.get('default_image_width', 800)
    height = height or settings.get('default_image_height', 600)
    # Физический файл хранится в static/uploads/dishes. FastAPI раздаёт папку
    # static, поэтому сохранённый файл позже будет доступен по URL /static/...
    root = Path(__file__).resolve().parent / "static" / "uploads" / "dishes"
    root.mkdir(parents=True, exist_ok=True)
    old_url = dish.get('image_url')
    # UUID предотвращает совпадения имён при повторной загрузке одной картинки.
    filename = f"dish_{dish_id}_{uuid.uuid4().hex}{suffix}"
    target = root / filename
    size = 0
    try:
        with target.open('wb') as output:
            # Читаем файл кусками, чтобы большой файл не загружался целиком в RAM.
            while chunk := await image.read(1024 * 1024):
                size += len(chunk)
                if size > max_size:
                    target.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail=f"Изображение не должно быть больше {settings.get('max_image_size_mb', 10)} МБ")
                output.write(chunk)
    finally:
        await image.close()
    if old_url and old_url.startswith('/static/uploads/dishes/'):
        (Path(__file__).resolve().parent / old_url.lstrip('/')).unlink(missing_ok=True)
    # В БД сохраняется не содержимое картинки, а относительный URL и размеры.
    # Само содержимое остаётся в static/uploads/dishes.
    updated = db.update_dish(dish_id, {
        'image_url': f"/static/uploads/dishes/{filename}",
        'image_width': width,
        'image_height': height,
    })
    return updated


@admin_router.delete("/dishes/{dish_id}/image", response_model=DishResponse, summary="Удалить изображение блюда")
async def delete_dish_image(dish_id: int):
    dish = db.get_dish_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Блюдо не найдено")
    if dish.get('image_url', '').startswith('/static/uploads/dishes/'):
        (Path(__file__).resolve().parent / dish['image_url'].lstrip('/')).unlink(missing_ok=True)
    return db.update_dish(dish_id, {'image_url': None, 'image_width': None, 'image_height': None})

@admin_router.get("/bar-items", response_model=List[BarItemResponse], summary="Получить все напитки")
async def get_all_bar_items():
    try:
        items = db.get_all_bar_items()
        return items
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/bar-items/{item_id}", response_model=BarItemResponse, summary="Получить напиток")
async def get_bar_item(item_id: int):
    item = db.get_bar_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Напиток не найден")
    return item

@admin_router.post("/bar-items", response_model=BarItemResponse, summary="Создать напиток")
async def create_bar_item(item: BarItemCreate):
    try:
        created_item = db.create_bar_item(item.model_dump())
        return created_item
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.put("/bar-items/{item_id}", response_model=BarItemResponse, summary="Изменить напиток")
async def update_bar_item(item_id: int, item: BarItemUpdate):
    try:
        update_data = {k: v for k, v in item.model_dump().items() if v is not None}
        updated_item = db.update_bar_item(item_id, update_data)
        if not updated_item:
            raise HTTPException(status_code=404, detail="Напиток не найден")
        return updated_item
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.delete("/bar-items/{item_id}", summary="Удалить напиток")
async def delete_bar_item(item_id: int):
    success = db.delete_bar_item(item_id)
    if not success:
        raise HTTPException(status_code=404, detail="Напиток не найден")
    return {"success": True, "message": f"Напиток с ID {item_id} удален"}

@admin_router.get("/categories", response_model=List[Category], summary="Получить все категории")
async def get_all_categories():
    try:
        categories = db.get_all_categories()
        return categories
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/visit_categories", summary="Получить категорию")
async def get_visit_categories():
    try:
        categories = db.get_all_categories()
        return categories
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/menu/all", summary="Получить всё меню")
async def get_complete_menu():
    try:
        dishes = db.get_all_dishes()
        bar_items = db.get_all_bar_items()

        return {
            "dishes": dishes,
            "bar_items": bar_items,
            "total_dishes": len(dishes),
            "total_drinks": len(bar_items),
            "total_items": len(dishes) + len(bar_items)
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/ingredients", response_model=List[IngredientResponse], summary="Получить все ингредиенты")
async def get_all_ingredients():
    try:
        ingredients = db.get_all_ingredients()
        return ingredients
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@admin_router.get("/allergies", response_model=List[AllergyResponse], summary="Получить справочник аллергий", dependencies=[Depends(require_superuser)])
async def get_all_allergies():
    try:
        return db.get_allergies()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка: {str(e)}")

@admin_router.post("/allergies", response_model=AllergyResponse, summary="Добавить аллергию", dependencies=[Depends(require_superuser)])
async def create_allergy(allergy: AllergyCreate):
    try:
        data = allergy.model_dump()
        created = db.create_allergy(data)
        try:
            tag_dishes_for_allergy(created["name"], created.get("description", ""))
        except Exception:
            # Справочник аллергий остаётся доступен, если GigaChat временно
            # недоступен. Непроверенные блюда не попадут в рекомендации для неё.
            logger.exception("Не удалось разметить блюда для аллергии %s", created["name"])
        return created
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Не удалось проверить блюда через GigaChat: {str(e)}")

@admin_router.put("/allergies/{allergy_id}", response_model=AllergyResponse, summary="Изменить аллергию", dependencies=[Depends(require_superuser)])
async def update_allergy(allergy_id: int, allergy: AllergyUpdate):
    try:
        result = db.update_allergy(allergy_id, allergy.model_dump(exclude_unset=True))
        if not result:
            raise HTTPException(status_code=404, detail="Аллергия не найдена")
        try:
            tag_dishes_for_allergy(result["name"], result.get("description", ""))
        except Exception:
            logger.exception("Не удалось повторно разметить блюда для аллергии %s", result["name"])
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось изменить аллергию: {str(e)}")


@admin_router.post("/allergies/retag-all", response_model=dict,
                   summary="Повторно проверить все блюда для всех аллергий",
                   dependencies=[Depends(require_superuser)])
async def retag_all_allergies():
    results = []
    errors = []
    for allergy in db.get_allergies():
        try:
            tagging = tag_dishes_for_allergy(
                allergy["name"], allergy.get("description", "")
            )
            results.append({"allergy": allergy["name"], **tagging})
        except Exception as exc:
            logger.exception("Не удалось повторно разметить блюда для аллергии %s", allergy["name"])
            errors.append({"allergy": allergy["name"], "error": str(exc)})
    return {"results": results, "errors": errors}

@admin_router.delete("/allergies/{allergy_id}", summary="Удалить аллергию", dependencies=[Depends(require_superuser)])
async def delete_allergy(allergy_id: int):
    try:
        if not db.delete_allergy(allergy_id):
            raise HTTPException(status_code=404, detail="Аллергия не найдена")
        return {"success": True, "deleted_id": allergy_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось удалить аллергию: {str(e)}")

@admin_router.post("/ingredients", response_model=IngredientResponse, summary="Создать ингредиент")
async def create_ingredient(ingredient: IngredientCreate):
    try:
        created_ingredient = db.create_ingredient(ingredient.model_dump())
        return created_ingredient
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.put("/ingredients/{ingredient_id}", summary="Изменить ингредиент")
async def update_ingredient(ingredient_id: int, ingredient: IngredientUpdate):
    try:
        update_data = {k: v for k, v in ingredient.model_dump().items() if v is not None}
        updated_ingredient = db.update_ingredient(ingredient_id, update_data)
        if not updated_ingredient:
            raise HTTPException(status_code=404, detail="Ингредиент не найден")
        return updated_ingredient
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@admin_router.delete("/ingredients/{ingredient_id}", summary="Удалить ингредиент")
async def delete_ingredient(ingredient_id: int):
    success = db.delete_ingredient(ingredient_id)
    if not success:
        raise HTTPException(status_code=404, detail="Ингредиент не найден")
    return {"success": True, "message": f"Ингредиент с ID {ingredient_id} удален"}

@admin_router.get("/db/health", summary="Проверка соединения с бд")
async def db_health_check():
    try:
        tables = db.get_all_tables()
        has_users_table = 'users' in tables

        import os
        from database import db as db_instance

        db_info = {
            "status": "connected",
            "database_file": os.path.basename(db_instance.db_path),
            "database_path": db_instance.db_path,
            "file_size_kb": round(os.path.getsize(db_instance.db_path) / 1024, 1) if os.path.exists(
                db_instance.db_path) else 0,
            "has_users_table": has_users_table,
            "tables_count": len(tables),
            "tables": tables,
            "message": "Подключение к базе данных успешно"
        }

        db_info["users_count"] = db.get_users_count()
        db_info["dishes_count"] = db.get_dishes_count()
        db_info["bar_items_count"] = db.get_bar_items_count()

        return db_info

    except Exception as e:
        return {
            "status": "error",
            "database": "unknown",
            "error": str(e),
            "message": "Ошибка подключения к базе данных"
        }

@admin_router.get("/submissions", summary="Получить все заявки посетителей")
async def get_all_submissions():
    return {
        "submissions": visitor_submissions,
        "total": len(visitor_submissions),
        "active_sessions": len([f for f in session_flags.values() if f])
    }

@admin_router.get("/submissions/{table_number}", summary="Получить заявку по номеру стола")
async def get_table_submission(table_number: int):
    table_subs = [s for s in visitor_submissions if s["table_number"] == table_number]
    session_status = session_flags.get(table_number, False)

    return {
        "submissions": table_subs,
        "table_number": table_number,
        "session_active": session_status,
        "has_active_order": len(table_subs) > 0
    }

@admin_router.get("/tables/status", summary="Получить статус всех столов")
async def get_tables_status():
    statuses = []
    all_tables = set([s["table_number"] for s in visitor_submissions])

    for table_num in sorted(all_tables):
        table_orders = [s for s in visitor_submissions if s["table_number"] == table_num]
        session_active = session_flags.get(table_num, False)

        statuses.append({
            "table_number": table_num,
            "session_active": session_active,
            "orders_count": len(table_orders),
            "last_order": table_orders[-1]["timestamp"] if table_orders else None,
            "has_active_order": len(table_orders) > 0
        })

    return {
        "tables": statuses,
        "total_tables": len(all_tables),
        "active_sessions": len([f for f in session_flags.values() if f]),
        "total_orders": len(visitor_submissions)
    }

@admin_router.put("/complete/{table_number}", summary="Сделать стол обслуженным")
async def mark_table_completed(table_number: int):
    global visitor_submissions
    visitor_submissions = [
        s for s in visitor_submissions
        if s["table_number"] != table_number
    ]

    if table_number in session_flags:
        session_flags[table_number] = False

    return {
        "message": f"Столик {table_number} обслужен",
        "session_ended": True,
        "table_number": table_number
    }

@admin_router.post("/onec/sync", dependencies=[Depends(require_superuser)])
def sync_menu_from_onec():
    return sync_onec()


@admin_router.get("/analytics", dependencies=[Depends(require_superuser)])
def sales_report(days: int = Query(7, ge=1, le=31)):
    today = datetime.now().date()
    start = today - timedelta(days=days - 1)
    series = {str(start + timedelta(days=n)): {"sales": 0, "orders": 0} for n in range(days)}
    params = {"start": str(start), "end": str(today + timedelta(days=1))}
    where = """o.status = 'Оплачен' AND o.created_at >= :start AND o.created_at < :end"""
    with db.engine.connect() as conn:
        for day, amount, count in conn.execute(text(f"""
            SELECT DATE(o.created_at), SUM(o.total_price), COUNT(*)
            FROM orders o WHERE {where} GROUP BY DATE(o.created_at)
        """), params):
            if str(day) in series:
                series[str(day)] = {"sales": round(float(amount or 0), 2), "orders": count}
        top = conn.execute(text(f"""
            SELECT i.dish_id, d.name, COUNT(*) AS portions
            FROM order_items i JOIN orders o ON o.id=i.order_id
            LEFT JOIN dishes d ON d.id=i.dish_id
            WHERE {where} AND i.dish_id IS NOT NULL
            GROUP BY i.dish_id, d.name ORDER BY portions DESC, i.dish_id LIMIT 8
        """), params)
        dishes = [{"name": name or f"Блюдо №{i}", "count": n} for i, name, n in top]
    return {"daily": [{"date": d, **v} for d, v in series.items()], "top": dishes}
