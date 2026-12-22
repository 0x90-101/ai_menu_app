"""REST integration for ai_menu_app. Add integration_router in main.py."""
import os
import secrets
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Column, Integer, MetaData, String, Table, select, update, insert
from sqlalchemy.exc import SQLAlchemyError

from database import db
from onec_service import read_catalog

integration_router = APIRouter(prefix='/integration/v1', tags=['Внешние системы'])
_api_key = APIKeyHeader(name='X-API-Key', auto_error=False)
_lock = Lock()


def authorize(key: str | None = Depends(_api_key)):
    expected = os.getenv('INTEGRATION_API_KEY', '')
    if not expected:
        raise HTTPException(503, 'Не задан INTEGRATION_API_KEY на сервере')
    if not key or not secrets.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, 'Неверный X-API-Key')


class Item(BaseModel):
    external_id: str = Field(min_length=1, max_length=150)
    name: str = Field(min_length=1, max_length=250)
    description: str = ''
    price: float = Field(ge=0, allow_inf_nan=False)
    is_available: bool = False
    # Указываются только ID существующих категорий нашей БД.
    category_id: int | None = Field(default=None, gt=0)
    # Для напитков обязательно явно указать, алкогольный ли напиток.
    is_alcoholic: bool | None = None
    strength: float | None = Field(default=None, ge=0, le=100)


class Batch(BaseModel):
    items: list[Item] = Field(max_length=1000)


Kind = Literal['dishes', 'bar_items']


def save_items(source: str, kind: Kind, items: list[Item]):
    if len({i.external_id for i in items}) != len(items):
        raise HTTPException(422, 'Повторяющиеся external_id в запросе')
    if kind == 'bar_items' and any(i.is_alcoholic is None for i in items):
        raise HTTPException(422, 'Для напитка укажи is_alcoholic')
    if any(not i.name.strip() or not i.external_id.strip() for i in items):
        raise HTTPException(422, 'Пустое название или внешний ID')
    created = changed = 0
    local_ids = []
    try:
        with _lock, db.engine.begin() as conn:
            metadata = MetaData()
            mapping = Table('integration_id_map', metadata,
                Column('source', String(80), primary_key=True),
                Column('kind', String(30), primary_key=True),
                Column('external_id', String(150), primary_key=True),
                Column('local_id', Integer, nullable=False))
            mapping.create(conn, checkfirst=True)
            target = Table(kind, metadata, autoload_with=conn)
            required = {'id', 'name', 'description', 'price', 'is_available'}
            if kind == 'bar_items':
                required.add('is_alcoholic')
            if not required.issubset(target.c.keys()):
                raise HTTPException(409, 'Схема таблицы не совпадает с ожидаемой')
            for item in items:
                identity = dict(source=source, kind=kind, external_id=item.external_id)
                condition = (mapping.c.source == source) & (mapping.c.kind == kind) & (mapping.c.external_id == item.external_id)
                local_id = conn.execute(select(mapping.c.local_id).where(condition)).scalar_one_or_none()
                values = dict(name=item.name.strip(), description=item.description,
                              price=item.price, is_available=item.is_available)
                if kind == 'dishes' and item.category_id is not None:
                    categories = Table('visit_categories', metadata, autoload_with=conn)
                    if conn.execute(select(categories.c.id).where(categories.c.id == item.category_id)).scalar_one_or_none() is None:
                        raise HTTPException(422, 'Категория не найдена в нашей БД')
                    values['category_id'] = item.category_id
                if kind == 'bar_items':
                    values['is_alcoholic'] = item.is_alcoholic
                    if item.strength is not None and 'strength' in target.c:
                        values['strength'] = item.strength
                if local_id is None:
                    result = conn.execute(insert(target).values(**values))
                    local_id = result.inserted_primary_key[0]
                    if local_id is None:
                        raise HTTPException(409, 'БД не вернула ID новой записи')
                    conn.execute(insert(mapping).values(**identity, local_id=local_id))
                    created += 1
                else:
                    result = conn.execute(update(target).where(target.c.id == local_id).values(**values))
                    if result.rowcount != 1:
                        raise HTTPException(409, 'Связанная локальная запись отсутствует')
                    changed += 1
                local_ids.append({'external_id': item.external_id, 'id': local_id})
    except SQLAlchemyError as exc:
        raise HTTPException(409, 'Не удалось сохранить данные. Проверь схему БД и ограничения таблиц.') from exc
    return {'success': True, 'created': created, 'updated': changed, 'items': local_ids}


@integration_router.post('/sources/{source}/{kind}', dependencies=[Depends(authorize)])
def import_external(batch: Batch, kind: Kind,
                    source: str = Path(min_length=1, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')):
    """Внешние системы передают нормализованные данные, повторный импорт обновляет записи."""
    if source.lower() == 'onec':
        raise HTTPException(422, 'Имя onec зарезервировано для синхронизации 1С')
    return save_items(source.lower(), kind, batch.items)


@integration_router.post('/onec/sync', dependencies=[Depends(authorize)])
def sync_onec():
    """Импорт блюд 1С. Помеченные на удаление записи остаются недоступными."""
    rows = read_catalog(os.getenv('ONEC_DISHES_ENTITY', 'Catalog_DIshes'))
    items = []
    try:
        for row in rows:
            items.append(Item(external_id=row['Ref_Key'], name=row['Description'],
                description=row.get('DishDescription') or '', price=row['Prise'],
                is_available=bool(row.get('IsAvailable', False)) and not row.get('DeletionMark', False)))
    except (KeyError, TypeError, ValidationError) as exc:
        raise HTTPException(502, 'Неожиданный формат справочника 1С') from exc
    return save_items('onec', 'dishes', items)


@integration_router.get('/menu', dependencies=[Depends(authorize)])
def export_menu():
    """Внешние системы получают меню из существующей БД сервера."""
    return {'dishes': db.get_all_dishes(available_only=True),
            'drinks': [i for i in db.get_all_bar_items() if i.get('is_available')]}
