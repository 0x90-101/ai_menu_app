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
                params={"$format": "json"},
                auth=auth,
                timeout=(5, 20),
            )
            response.raise_for_status()
            # Educational 1C OData often omits the charset and prefixes JSON
            # with UTF-8 BOM. requests may otherwise decode Cyrillic as the
            # Windows code page (????), which breaks recipe/tag parsing.
            response.encoding = "utf-8-sig"
            data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("value"), list):
            raise ValueError("Unexpected OData response")
        return data["value"]
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Ошибка чтения данных из 1С") from exc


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
