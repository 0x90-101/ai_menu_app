"""REST integration for ai_menu_app. Add integration_router in main.py."""
import os
import re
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


class IngredientInput(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    quantity: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    unit: str = Field(default='г', min_length=1, max_length=20)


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
    category_name: str | None = Field(default=None, max_length=250)
    category_key: str | None = Field(default=None, max_length=80)
    ingredients: list[IngredientInput] = Field(default_factory=list, max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=100)
    diet_tags: list[str] = Field(default_factory=list, max_length=50)
    safety_tags: list[str] = Field(default_factory=list, max_length=50)
    allergen_free: list[str] = Field(default_factory=list, max_length=20)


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
                if kind == 'dishes':
                    categories = Table('visit_categories', metadata, autoload_with=conn)
                    category_id = item.category_id
                    if category_id is None and item.category_name:
                        category_id = conn.execute(
                            select(categories.c.id).where(categories.c.name == item.category_name.strip())
                        ).scalar_one_or_none()
                    if category_id is not None:
                        if conn.execute(select(categories.c.id).where(categories.c.id == category_id)).scalar_one_or_none() is None:
                            raise HTTPException(422, 'Категория не найдена в нашей БД')
                        values['category_id'] = category_id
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
                if kind == 'dishes':
                    _save_dish_details(conn, local_id, item)
                local_ids.append({'external_id': item.external_id, 'id': local_id})
    except SQLAlchemyError as exc:
        raise HTTPException(409, 'Не удалось сохранить данные. Проверь схему БД и ограничения таблиц.') from exc
    return {'success': True, 'created': created, 'updated': changed, 'items': local_ids}


def _save_dish_details(conn, dish_id: int, item: Item):
    """Store recipe and recommendation metadata received from the source.

    Empty optional fields are deliberately ignored. This keeps a legacy recipe
    managed in the admin panel intact when an old 1C export contains only the
    basic card fields.
    """
    if item.ingredients:
        ingredients = Table('ingredients', MetaData(), autoload_with=conn)
        links = Table('dish_ingredients', MetaData(), autoload_with=conn)
        conn.execute(links.delete().where(links.c.dish_id == dish_id))
        for ingredient in item.ingredients:
            existing = conn.execute(
                select(ingredients.c.id).where(
                    (ingredients.c.name == ingredient.name.strip()) &
                    (ingredients.c.unit == ingredient.unit.strip())
                )
            ).scalar_one_or_none()
            if existing is None:
                existing = conn.execute(insert(ingredients).values(
                    name=ingredient.name.strip(), unit=ingredient.unit.strip(),
                    current_stock=0, min_stock_level=0
                )).inserted_primary_key[0]
            conn.execute(insert(links).values(
                dish_id=dish_id, ingredient_id=existing,
                quantity=ingredient.quantity if ingredient.quantity is not None else 0
            ))

    received_tags = [x.strip() for x in (
        item.tags + item.diet_tags + item.safety_tags
    ) if x and x.strip()]
    received_tags += [f'без {x.strip().lower()}' for x in item.allergen_free if x and x.strip()]
    if received_tags:
        tags = Table('dish_tags', MetaData(), autoload_with=conn)
        links = Table('dish_tag_map', MetaData(), autoload_with=conn)
        conn.execute(links.delete().where(links.c.dish_id == dish_id))
        for tag_name in dict.fromkeys(received_tags):
            tag_id = conn.execute(select(tags.c.id).where(tags.c.name == tag_name)).scalar_one_or_none()
            if tag_id is None:
                tag_id = conn.execute(insert(tags).values(name=tag_name)).inserted_primary_key[0]
            conn.execute(insert(links).values(dish_id=dish_id, tag_id=tag_id))


def _first(row: dict, *names, default=None):
    for name in names:
        value = row.get(name)
        if value is not None and value != '':
            return value
    return default


def _list_value(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        return [x.strip() for x in value.replace(';', ',').split(',') if x.strip()]
    return [value]


def _parse_ingredients(row: dict) -> list[IngredientInput]:
    raw = _first(row, 'Ingredients', 'ingredients', 'Composition', 'composition', 'Состав', 'DishIngredients')
    description = _first(row, 'DishDescription', 'DescriptionFull', 'description', default='') or ''
    if not raw and 'Состав:' in description:
        raw = description.split('Состав:', 1)[1].split('|', 1)[0].strip()
    result = []
    for value in _list_value(raw):
        if isinstance(value, dict):
            name = _first(value, 'Name', 'name', 'Description', 'description', 'Ingredient', 'ingredient')
            quantity = _first(value, 'Quantity', 'quantity', 'Amount', 'amount', 'Count', 'count')
            unit = _first(value, 'Unit', 'unit', 'ЕдиницаИзмерения', default='г')
        else:
            text = str(value).strip()
            match = re.match(r'^(.+?)\s+(\d+(?:[.,]\d+)?)\s*([А-Яа-яA-Za-z%]+)?$', text)
            if match:
                name = match.group(1).strip()
                quantity = float(match.group(2).replace(',', '.'))
                unit = match.group(3) or 'г'
            else:
                name, quantity, unit = text, None, 'г'
        if name:
            result.append(IngredientInput(name=str(name), quantity=quantity, unit=str(unit or 'г')))
    return result


def _parse_category_id(row: dict):
    value = _first(row, 'Category_Id', 'category_id')
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _merge_onec_details(rows: list[dict]) -> list[dict]:
    """Merge optional tabular 1C composition/tag catalogs into dish cards."""
    by_key = {str(row.get('Ref_Key')): row for row in rows if row.get('Ref_Key')}
    for row in rows:
        row.setdefault('Ingredients', [])
        row.setdefault('Tags', [])

    def owner(detail):
        return _first(detail, 'Owner_Key', 'Dish_Key', 'Catalog_Dish_Key', 'Parent_Key', 'Ref_Key')

    def value(detail, *names):
        return _first(detail, *names, default=None)

    def append_catalog(entity, kind, names):
        try:
            details = read_catalog(entity)
        except HTTPException:
            return
        for detail in details:
            dish = by_key.get(str(owner(detail)))
            if not dish:
                continue
            if kind == 'ingredients':
                name = value(detail, *names)
                if name:
                    dish['Ingredients'].append({
                        'name': name,
                        'quantity': value(detail, 'Quantity', 'Amount', 'Count', 'Количество'),
                        'unit': value(detail, 'Unit', 'UnitName', 'ЕдиницаИзмерения') or 'г',
                    })
            else:
                tag = value(detail, *names)
                if tag:
                    dish['Tags'].append(tag)

    # Some 1C configurations expose only GUIDs in the tabular sections.
    # Optional lookup entities turn those GUIDs into human-readable names.
    ingredient_names = {}
    tag_names = {}
    for env_name, target, key_names, value_names in (
        ('ONEC_INGREDIENTS_ENTITY', ingredient_names, ('Ref_Key', 'Key'), ('Description', 'Name')),
        ('ONEC_TAGS_ENTITY', tag_names, ('Ref_Key', 'Key'), ('Description', 'Name')),
    ):
        entity = os.getenv(env_name, '').strip()
        if entity:
            try:
                for lookup in read_catalog(entity):
                    key = _first(lookup, *key_names)
                    name = _first(lookup, *value_names)
                    if key and name:
                        target[str(key)] = str(name)
            except HTTPException:
                pass

    for row in rows:
        for field in ('Composition', 'composition'):
            if isinstance(row.get(field), list):
                for detail in row[field]:
                    key = _first(detail, 'Ingredient_Key', 'IngredientKey')
                    name = _first(detail, 'Ingredient', 'IngredientName', 'Description', 'Name') or ingredient_names.get(str(key))
                    if name:
                        row['Ingredients'].append({
                            'name': name,
                            'quantity': _first(detail, 'Quantity', 'Amount', 'Count'),
                            'unit': _first(detail, 'Unit', 'UnitName', 'ЕдиницаИзмерения') or 'г',
                        })
        names = []
        for detail in _list_value(row.get('Tags') or row.get('tags')):
            name = detail
            if isinstance(detail, dict):
                key = _first(detail, 'Tag_Key', 'TagKey')
                name = _first(detail, 'Tag', 'TagName', 'Description', 'Name') or tag_names.get(str(key))
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        row['Tags'] = names

    append_catalog(os.getenv('ONEC_DISHES_COMPOSITION_ENTITY', 'Catalog_DIshes_Composition'), 'ingredients', ('Ingredient', 'IngredientName', 'Description', 'Name', 'Номенклатура'))
    append_catalog(os.getenv('ONEC_DISHES_TAGS_ENTITY', 'Catalog_DIshes_Tags'), 'tags', ('Tag', 'TagName', 'Description', 'Name', 'Тег'))
    return rows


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
    rows = _merge_onec_details(rows)
    category_lookup = {}
    category_entity = os.getenv('ONEC_CATEGORIES_ENTITY', '').strip()
    if category_entity:
        try:
            category_lookup = {c['Ref_Key']: c['Description'] for c in read_catalog(category_entity)
                               if c.get('Ref_Key') and c.get('Description')}
        except HTTPException:
            pass
    items = []
    try:
        for row in rows:
            items.append(Item(
                external_id=row['Ref_Key'],
                name=row['Description'],
                description=_first(row, 'DishDescription', 'DescriptionFull', 'description', default='') or '',
                price=_first(row, 'Prise', 'Price', 'price'),
                is_available=bool(_first(row, 'IsAvailable', 'is_available', default=False)) and not row.get('DeletionMark', False),
                category_id=_parse_category_id(row),
                category_name=_first(row, 'Category_Name', 'CategoryDescription', 'CategoryName', 'Category_Description') or category_lookup.get(row.get('Category_Key')),
                category_key=_first(row, 'Category_Key', 'CategoryKey'),
                ingredients=_parse_ingredients(row),
                tags=[str(x) for x in _list_value(_first(row, 'Tags', 'tags'))],
                diet_tags=[str(x) for x in _list_value(_first(row, 'DietTags', 'diet_tags', 'Diets'))],
                safety_tags=[str(x) for x in _list_value(_first(row, 'SafetyTags', 'safety_tags', 'AllergenFreeTags'))],
                allergen_free=[str(x) for x in _list_value(_first(row, 'AllergenFree', 'allergen_free', 'БезАллергенов'))],
            ))
            description = items[-1].description
            if not items[-1].tags:
                section = re.search(r'(?:^|\|)\s*теги\s*:\s*([^|]*)', description, re.I)
                if section:
                    items[-1].tags = _list_value(section.group(1))
            if not items[-1].category_name:
                category_names = {
                    'завтрак': 'Завтрак',
                    'обед': 'Обед',
                    'ужин': 'Ужин',
                    'прочее': 'Прочее',
                    'сыроедение': 'Прочее',
                }
                for tag in items[-1].tags:
                    category = category_names.get(str(tag).strip().casefold())
                    if category:
                        items[-1].category_name = category
                        break
    except (KeyError, TypeError, ValidationError) as exc:
        raise HTTPException(502, 'Неожиданный формат справочника 1С') from exc
    result = save_items('onec', 'dishes', items)
    # Build only conservative tags from the imported recipe. This lets the
    # recommendation service use verified absence tags after a 1C sync while
    # keeping diet and marketing tags supplied by 1C unchanged.
    from airecomendation import ensure_verified_menu_tags
    ensure_verified_menu_tags()
    return result


@integration_router.get('/menu', dependencies=[Depends(authorize)])
def export_menu():
    """Внешние системы получают меню из существующей БД сервера."""
    return {'dishes': db.get_all_dishes(available_only=True),
            'drinks': [i for i in db.get_all_bar_items() if i.get('is_available')]}
