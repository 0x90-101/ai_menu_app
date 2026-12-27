import os
from threading import Lock

import requests
from fastapi import APIRouter, HTTPException

onec_router = APIRouter(prefix="/onec", tags=["1C OData"])
_lock = Lock()


def read_catalog(entity: str) -> list:
    base = os.getenv(
        "ONEC_ODATA_URL",
        "http://localhost/restaurant_test/odata/standard.odata/",
    ).rstrip("/")
    user = os.getenv("ONEC_USER")
    auth = (user, os.getenv("ONEC_PASSWORD", "")) if user else None
    try:
        with _lock:
            response = requests.get(
                f"{base}/{entity}",
                # 1C 8.5 OData rejects the OData v3 `$format=json` query
                # option for this publication. JSON is selected through the
                # standard HTTP content-negotiation header instead.
                headers={"Accept": "application/json"},
                auth=auth,
                timeout=(5, 20),
            )
            response.encoding = 'utf-8-sig'
            if not response.ok:
                if 'предельное количество подключений' in response.text.casefold():
                    raise HTTPException(503, 'В 1С достигнут лимит подключений. Закройте лишний сеанс и повторите синхронизацию.')
                raise HTTPException(502, f'1С отклонила запрос к справочнику {entity} (HTTP {response.status_code})')
            data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("value"), list):
            raise ValueError("Unexpected OData response")
        return data["value"]
    except requests.exceptions.JSONDecodeError as exc:
        raise HTTPException(502, '1С вернула ответ не в формате JSON') from exc
    except requests.RequestException as exc:
        raise HTTPException(
            status_code=502,
            detail=f"1С недоступна: HTTP-запрос не выполнен ({type(exc).__name__})",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail="1С вернула некорректный OData-ответ: ожидался JSON со списком value",
        ) from exc


@onec_router.get("/dishes")
def get_onec_dishes():
    rows = read_catalog(os.getenv("ONEC_DISHES_ENTITY", "Catalog_DIshes"))
    dishes = [
        {
            "onec_id": row["Ref_Key"],
            "name": row.get("Description", "").strip(),
            "description": row.get("DishDescription", ""),
            "price": row.get("Prise"),
            "is_available": row.get("IsAvailable"),
            "category_key": row.get("Category_Key"),
        }
        for row in rows if not row.get("DeletionMark", False)
    ]
    return {"success": True, "count": len(dishes), "dishes": dishes}


@onec_router.get("/drinks")
def get_onec_drinks():
    rows = read_catalog("Catalog_BarItems")
    drinks = [row for row in rows if not row.get("DeletionMark", False)]
    return {"success": True, "count": len(drinks), "drinks": drinks}
