import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live]


async def call(client, name, **args):
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content[0].text
    return result.structured_content


async def test_live_product_related_and_comparison(client):
    result = await call(client, "tsn_search", query="کابل", limit=4)
    first, second = result["products"][:2]
    assert first["in_stock"] and first["final_price"] > 0
    product = await call(client, "tsn_product", product_id=first["id"])
    assert product["id"] == first["id"] and product["url"] == first["url"]
    assert product["final_price"] > 0 and product["variants"]
    related = await call(client, "tsn_related", product_id=first["id"], limit=3)
    assert all(x["url"].startswith("https://technosun.ir/p/") for x in related["products"])
    comparison = await call(client, "tsn_compare", product_ids=[first["id"], second["id"]])
    assert len(comparison["products"]) == 2 and comparison["specifications"]


async def test_live_suggestions_and_facets(client):
    insights = await call(client, "tsn_suggest", query="کابل", limit=3)
    assert insights["products"] and insights["categories"]
    data = await call(client, "tsn_filters", query="کابل", group="features", contains="type-c")
    assert data["options"] and data["price_range"]["min"] > 0
    filtered = await call(
        client, "tsn_search", query="کابل", feature_id=data["options"][0]["id"], sort="cheapest", limit=3
    )
    values = [x["final_price"] for x in filtered["products"]]
    assert values and values == sorted(values)


async def test_live_type_c_identity(client):
    results = await call(
        client,
        "tsn_search",
        query="کابل",
        brand_id=3710,
        category_id=7049,
        feature_id=80521,
        sort="cheapest",
        limit=5,
        in_stock_only=False,
    )
    assert results["products"]
    first = results["products"][0]
    product = await call(client, "tsn_product", product_id=first["id"])
    assert product["id"] == first["id"] and product["url"] == first["url"]
    assert "baseus" in product["brand"].lower()
    assert "تایپ سی" in product["categories"][-1]
    assert "type-c" in product["specifications"]["مشخصات"]["نوع محصول"].lower()
