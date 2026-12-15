"""Public TechnoSun retail products, facets, offers and comparison."""

import asyncio
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import Field

from .http import ApiError, api
from .registry import tool

Query = Annotated[
    str, Field(pattern=r"\S", min_length=1, max_length=100, description="Product name or model, e.g. کابل.")
]
ProductID = Annotated[int, Field(ge=1, le=2147483647, description="Product ID from tsn_search or tsn_suggest.")]
Option = Annotated[int | None, Field(ge=1, le=2147483647, description="Matching option ID from tsn_filters.")]
Limit = Annotated[int, Field(ge=1, le=24, description="Maximum number of results.")]
Page = Annotated[int, Field(ge=1, le=5000, description="Page starting at 1.")]
ORDERS = {
    "cheapest": "price",
    "expensive": "price_desc",
    "popular": "most_sale",
    "views": "most_visited",
    "discount": "most_discount",
}


def _identity(row: dict) -> dict:
    identifier = row.get("id")
    if not isinstance(identifier, int) or identifier <= 0 or not row.get("heading"):
        raise ApiError("TechnoSun did not provide a product name and ID.")
    slug = row.get("slug") or ""
    url = f"https://technosun.ir/p/{identifier}"
    if slug and slug not in {".", ".."}:
        url += "/" + quote(slug, safe="-_")
    image = row.get("image_path") or row.get("product_image") or ""
    return {
        "id": identifier,
        "title": row["heading"],
        "url": url,
        "image": image if image.startswith("https://static.technosun.ir/") else None,
    }


def _positive(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _prices(row: dict, *, available: bool) -> dict:
    price = _positive(row.get("price")) if available else None
    return {"final_price": price, "original_price": _positive(row.get("old_price"))}


def _card(row: dict) -> dict:
    stock = row.get("in_stock")
    return {
        **_identity(row),
        **_prices(row, available=stock is True),
        "in_stock": stock if isinstance(stock, bool) else None,
        "minimum_quantity": row.get("minimum"),
    }


async def _data(path: str, params: dict) -> dict:
    payload = await api("/v1/" + path, params)
    if not isinstance(payload, dict) or payload.get("status") is not True or not isinstance(payload.get("data"), dict):
        raise ApiError("TechnoSun could not return a catalog response. Check the filter or product ID.")
    return payload["data"]


@tool("Search TechnoSun retail products")
async def tsn_search(
    query: Query,
    sort: Literal["newest", "cheapest", "expensive", "popular", "views", "discount"] = "newest",
    brand_id: Option = None,
    category_id: Option = None,
    feature_id: Option = None,
    min_price: Annotated[int | None, Field(ge=0, description="Minimum Toman.")] = None,
    max_price: Annotated[int | None, Field(ge=1, description="Maximum Toman.")] = None,
    in_stock_only: bool = True,
    page: Page = 1,
    limit: Limit = 10,
) -> dict:
    """Search the retail catalog. Use tsn_filters for brand, category or specification IDs.

    Totals come from the store before local stock and price checks.
    """
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ApiError("Minimum price cannot exceed maximum price.")
    params: dict[str, Any] = {"q": query.strip(), "page": page, "per_page": limit}
    options = {
        "sort": ORDERS.get(sort),
        "instock": 1 if in_stock_only else None,
        "brands": brand_id,
        "categories": category_id,
        "filters": feature_id,
        "min_price": min_price,
        "max_price": max_price,
    }
    params.update({k: v for k, v in options.items() if v is not None})
    data = await _data("search", params)
    if not isinstance(data.get("product"), list):
        raise ApiError("Unrecognized TechnoSun search data.")
    products = []
    for row in data["product"][:limit]:
        card = _card(row)
        price = card["final_price"]
        if in_stock_only and price is None:
            continue
        if min_price is not None and (not price or price < min_price):
            continue
        if max_price is not None and (not price or price > max_price):
            continue
        products.append(card)
    return {
        "page": data.get("current_page", page),
        "pages": data.get("last_page"),
        "total": data.get("total"),
        "products": products,
    }


@tool("TechnoSun filters and price range")
async def tsn_filters(
    query: Query,
    group: Literal["brands", "categories", "features"],
    contains: Annotated[
        str | None, Field(pattern=r"\S", max_length=100, description="Optional part of a name or feature group.")
    ] = None,
    page: Page = 1,
    limit: Limit = 15,
) -> dict:
    """Find IDs and match counts to narrow a keyword search. Filtering and paging are local."""
    data = await _data("search", {"q": query.strip(), "get_filters": 3})
    filters = data.get("filters")
    if not isinstance(filters, dict):
        raise ApiError("No recognizable TechnoSun filter response.")
    groups = filters.get("filters") or {} if group == "features" else {group: filters.get(group) or {}}
    options = []
    if isinstance(groups, dict):
        for heading, block in groups.items():
            for row in block.get("items") or []:
                name = row.get("heading") or row.get("content") or ""
                if contains and contains.strip().casefold() not in (heading + " " + name).casefold():
                    continue
                if row.get("id") and name:
                    options.append({"group": heading, "id": int(row["id"]), "name": name, "count": row.get("count")})
    start = (page - 1) * limit
    prices = filters.get("price_range") or {}
    return {
        "page": page,
        "total": len(options),
        "options": options[start : start + limit],
        "price_range": {key: (prices.get(key + "Price") or {}).get("value") for key in ("min", "max")},
    }


@tool("TechnoSun keyword suggestions")
async def tsn_suggest(query: Query, limit: Limit = 5) -> dict:
    """Return up to limit matches per group. Prices require tsn_product or tsn_search."""
    data = await api("/v1/autocomplete/", {"q": query.strip()})
    if not isinstance(data, dict) or not isinstance(data.get("products"), list):
        raise ApiError("No recognizable TechnoSun suggestions.")
    return {
        "products": [_identity(r) for r in data["products"][:limit]],
        **{
            group: [
                {"id": int(r["id"]), "name": r["heading"]}
                for r in (data.get(group) or [])[:limit]
                if r.get("id") and r.get("heading")
            ]
            for group in ("brands", "categories")
        },
        "tags": [r["name"] for r in (data.get("tags") or [])[:limit] if r.get("name")],
    }


async def _product(product_id: int) -> dict:
    data = await _data(
        "product",
        {"id": product_id, "product_id": product_id, "attributes": 1, "variants": 1, "brand": 1, "related": 1},
    )
    if not isinstance(data.get("product"), dict) or data["product"].get("id") != product_id:
        raise ApiError("TechnoSun did not return the requested product. Try an ID from tsn_search.")
    return data


def _specs(pages: list[dict]) -> tuple[dict[tuple[str, str], list[str | None]], bool]:
    """Keep up to 80 unique fields, filling existing rows even when later products order them differently."""
    rows: dict[tuple[str, str], list[str | None]] = {}
    truncated = False
    for column, page in enumerate(pages):
        attributes = page.get("attributes") or {}
        if not isinstance(attributes, dict):
            continue
        for heading, group in attributes.items():
            if not isinstance(group, dict):
                continue
            for name, value in group.items():
                if value is None:
                    continue
                key = (heading, name)
                if key not in rows:
                    if len(rows) >= 80:
                        truncated = True
                        continue
                    rows[key] = [None] * len(pages)
                text = str(value)
                if len(text) > 320:
                    truncated = True
                rows[key][column] = text[:320]
    return rows, truncated


@tool("TechnoSun product and retail variants")
async def tsn_product(product_id: ProductID) -> dict:
    """Read up to 80 grouped specifications and retail variants with seller, warranty and quantity limits."""
    data = await _product(product_id)
    row = data["product"]
    fields, truncated = _specs([data])
    groups: dict[str, dict] = {}
    for (heading, name), values in fields.items():
        groups.setdefault(heading, {})[name] = values[0]
    return {
        **_card(row),
        "title_en": row.get("label"),
        "brand": row.get("brand_heading"),
        "categories": [c["heading"] for c in (data.get("breadcrumb2") or []) if c.get("heading")],
        "specifications": groups,
        "specifications_truncated": truncated,
        "variants": [
            {
                "id": offer["id"],
                "seller": offer.get("seller_company_name"),
                "warranty": offer.get("guarantee_name"),
                "color": offer.get("color"),
                "maximum_quantity": offer.get("max_quantity"),
                # The variant feed reports inventory but can omit the card's stock flag.
                **_prices(
                    offer,
                    available=row.get("in_stock") is True
                    and offer.get("in_stock", True) is True
                    and ("inventory" not in offer or _positive(offer["inventory"]) is not None),
                ),
            }
            for offer in (data.get("varieties") or [])[:25]
        ],
    }


@tool("Related TechnoSun products")
async def tsn_related(product_id: ProductID, limit: Limit = 8) -> dict:
    """Find related product IDs and prices from the detail page."""
    data = await _product(product_id)
    return {"id": product_id, "products": [_card(p) for p in (data.get("related") or [])[:limit]]}


@tool("Compare TechnoSun specifications")
async def tsn_compare(
    product_ids: Annotated[
        list[ProductID],
        Field(min_length=2, max_length=3, description="Two or three distinct IDs in desired column order."),
    ],
) -> dict:
    """Compare prices and up to 80 technical fields in input order. Missing values are null.

    The truncated flag reports omitted rows or values shortened to 320 characters.
    """
    if len(set(product_ids)) != len(product_ids):
        raise ApiError("Choose distinct product IDs.")
    pages = await asyncio.gather(*(_product(i) for i in product_ids))
    specs, truncated = _specs(pages)
    return {
        "products": [_card(p["product"]) for p in pages],
        "specifications": [{"group": group, "name": key, "values": values} for (group, key), values in specs.items()],
        "truncated": truncated,
    }
