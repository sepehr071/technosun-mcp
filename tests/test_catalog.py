import pytest
from conftest import fixture

pytestmark = pytest.mark.anyio
SEARCH = "/v1/search"
PRODUCT = "/v1/product"


async def test_filters_paging_and_toman_prices(client, api):
    api[SEARCH] = fixture("typec.json")
    args = {
        "query": " کابل ",
        "sort": "cheapest",
        "brand_id": 3710,
        "category_id": 7049,
        "feature_id": 80521,
        "min_price": 150000,
        "max_price": 1000000,
        "limit": 5,
    }
    result = (await client.call_tool("tsn_search", args)).structured_content
    assert api.params() == {
        "q": "کابل",
        "sort": "price",
        "instock": "1",
        "brands": "3710",
        "categories": "7049",
        "filters": "80521",
        "min_price": "150000",
        "max_price": "1000000",
        "page": "1",
        "per_page": "5",
    }
    assert result["total"] == 1 and result["pages"] == 1
    (first,) = result["products"]
    assert first["id"] == 1504580 and first["final_price"] == 813800 and first["in_stock"]
    assert "تایپ سی" in first["title"] and "P10355703" in first["title"]
    assert "/p/1504580/" in first["url"] and "baseus" in first["url"]
    api[PRODUCT] = fixture("typec_product.json")
    product = (await client.call_tool("tsn_product", {"product_id": first["id"]})).structured_content
    assert product["url"] == first["url"] and product["final_price"] == first["final_price"]
    assert product["brand"] == "باسئوس - Baseus" and product["categories"][-1] == "کابل تایپ سی"
    assert product["specifications"]["مشخصات"]["نوع محصول"] == "کابل USB to Type-C"


async def test_unfiltered_prices_cover_regular_and_discounted_products(client, api):
    api[SEARCH] = fixture("search.json")
    result = (await client.call_tool("tsn_search", {"query": "کابل"})).structured_content
    assert result["total"] == 10668 and result["pages"] == 445
    first, second = result["products"]
    assert first["id"] == 1576878 and first["final_price"] == 703400 and first["original_price"] is None
    assert second["original_price"] == 1345000 and second["final_price"] == 807000


async def test_search_rechecks_price_and_availability(client, api):
    response = fixture("search.json")
    response["data"]["product"][0]["in_stock"] = False
    api[SEARCH] = response
    result = await client.call_tool("tsn_search", {"query": "کابل", "max_price": 750000})
    assert result.structured_content["products"] == []
    more = await client.call_tool("tsn_search", {"query": "کابل", "in_stock_only": False})
    assert more.structured_content["products"][0]["in_stock"] is False
    assert more.structured_content["products"][0]["final_price"] is None
    assert "instock" not in api.params() and "sort" not in api.params()
    capped = await client.call_tool("tsn_search", {"query": "کابل", "in_stock_only": False, "max_price": 750000})
    assert not capped.structured_content["products"]


@pytest.mark.parametrize("offer", [{"price": -1}, {"price": True}, {"price": "12000"}, {"in_stock": "false"}])
async def test_search_does_not_quote_invalid_offers(client, api, offer):
    response = fixture("search.json")
    response["data"]["product"][0].update(offer)
    api[SEARCH] = response
    result = await client.call_tool("tsn_search", {"query": "کابل"})
    assert [row["final_price"] for row in result.structured_content["products"]] == [807000]
    all_cards = await client.call_tool("tsn_search", {"query": "کابل", "in_stock_only": False})
    first = all_cards.structured_content["products"][0]
    assert first["final_price"] is None
    assert first["in_stock"] is None or isinstance(first["in_stock"], bool)


@pytest.mark.parametrize("change", [{"inventory": 0}, {"in_stock": "false"}, {"price": -1}, {"price": True}])
async def test_unavailable_or_invalid_variant_has_no_payable_price(client, api, change):
    response = fixture("product.json")
    response["data"]["varieties"][0].update(change)
    response["data"]["product"]["old_price"] = -1
    api[PRODUCT] = response
    result = await client.call_tool("tsn_product", {"product_id": 1576878})
    assert result.structured_content["variants"][0]["final_price"] is None
    assert result.structured_content["original_price"] is None


async def test_feature_lookup_and_brand_counts(client, api):
    api[SEARCH] = fixture("filters.json")
    result = (
        await client.call_tool("tsn_filters", {"query": "کابل", "group": "features", "contains": "type-c"})
    ).structured_content
    assert result["options"][0]["id"] == 80521 and result["options"][0]["group"] == "نوع محصول"
    assert result["price_range"] == {"min": 26000, "max": 60000000}
    brands = (
        await client.call_tool("tsn_filters", {"query": "کابل", "group": "brands", "contains": "baseus"})
    ).structured_content
    assert brands["options"][0]["id"] == 3710
    assert len(api.calls) == 1 and api.params()["get_filters"] == "3"


async def test_suggest_distinguishes_products_and_categories(client, api):
    api["/v1/autocomplete/"] = fixture("suggest.json")
    result = (await client.call_tool("tsn_suggest", {"query": "کابل"})).structured_content
    assert result["products"][0]["id"] == 1550527
    assert "final_price" not in result["products"][0]
    assert result["categories"][0]["id"] == 6931
    assert "HDMI" in result["categories"][0]["name"]
    assert result["tags"] == ["کابل شبکه Cat6"]


async def test_product_and_related_share_one_public_response(client, api):
    api[PRODUCT] = fixture("product.json")
    args = {"product_id": 1576878}
    product = (await client.call_tool("tsn_product", args)).structured_content
    assert api.params() == {
        "id": "1576878",
        "product_id": "1576878",
        "related": "1",
        "brand": "1",
        "attributes": "1",
        "variants": "1",
    }
    assert product["final_price"] == 703400 and product["variants"][0]["seller"] == "تکنوسان"
    assert product["variants"][0]["final_price"] == 703400
    assert product["specifications"]["مشخصات"]["طول کابل"] == "3 متر"
    assert product["categories"][-1] == "کابل فیبر نوری"
    related = (await client.call_tool("tsn_related", args | {"limit": 1})).structured_content
    assert len(related["products"]) == 1 and related["products"][0]["id"] == 1576876
    assert len(api.calls) == 1


async def test_compare_keeps_order_and_group_names(client, api):
    import httpx

    api[PRODUCT] = lambda r: httpx.Response(
        200, json=fixture("product.json" if r.url.params["id"] == "1576878" else "hdmi.json")
    )
    result = await client.call_tool("tsn_compare", {"product_ids": [1550527, 1576878]})
    comparison = result.structured_content
    assert [p["id"] for p in comparison["products"]] == [1550527, 1576878]
    rows = {r["name"]: r for r in comparison["specifications"]}
    assert rows["نوع رابط"]["values"] == ["HDMI", None]
    assert rows["طول کابل"]["values"] == ["3 متر", "3 متر"]
    assert rows["طول کابل"]["group"] == "مشخصات"


async def test_empty_and_malformed_payloads(client, api):
    api[SEARCH] = {"status": True, "data": {"product": [], "total": 0}}
    assert (await client.call_tool("tsn_search", {"query": "x"})).structured_content["products"] == []
    api[SEARCH] = {"status": False, "message": "invalid"}
    assert (await client.call_tool("tsn_search", {"query": "y"})).is_error
    api[PRODUCT] = fixture("product.json")
    assert (await client.call_tool("tsn_product", {"product_id": 999})).is_error


async def test_bad_arguments_are_local(client, api):
    for ids in ([1], [1, 1], [1, -1], [1, 2, 3, 4]):
        assert (await client.call_tool("tsn_compare", {"product_ids": ids})).is_error
    assert (await client.call_tool("tsn_search", {"query": "x", "min_price": 100, "max_price": 50})).is_error
    assert (await client.call_tool("tsn_product", {"product_id": "../../cart"})).is_error
    assert not api.calls


@pytest.mark.parametrize(("count", "truncated"), [(51, False), (80, False), (81, True)])
async def test_specification_limits_are_reported(client, api, count, truncated):
    import httpx

    def product(request):
        result = fixture("product.json" if request.url.params["id"] == "1576878" else "hdmi.json")
        result["data"]["attributes"] = {"spec": {f"attribute {i}": str(i) for i in range(count)}}
        return httpx.Response(200, json=result)

    api[PRODUCT] = product
    comparison = (await client.call_tool("tsn_compare", {"product_ids": [1576878, 1550527]})).structured_content
    assert len(comparison["specifications"]) == min(count, 80)
    assert comparison["specifications"][50]["values"] == ["50", "50"]
    assert comparison["truncated"] is truncated
    detail = (await client.call_tool("tsn_product", {"product_id": 1576878})).structured_content
    assert detail["specifications"]["spec"]["attribute 50"] == "50"
    assert detail["specifications_truncated"] is truncated


async def test_aligned_values_survive_different_group_orders_and_long_text_is_flagged(client, api):
    import httpx

    def product(request):
        result = fixture("product.json" if request.url.params["id"] == "1576878" else "hdmi.json")
        groups = {f"group {i}": {"value": "a" * 321 if i == 12 else str(i)} for i in range(13)}
        if request.url.params["id"] == "1550527":
            groups = dict(reversed(groups.items()))
        result["data"]["attributes"] = groups
        return httpx.Response(200, json=result)

    api[PRODUCT] = product
    comparison = (await client.call_tool("tsn_compare", {"product_ids": [1576878, 1550527]})).structured_content
    assert comparison["specifications"][0]["values"] == ["0", "0"]
    assert comparison["specifications"][-1]["values"] == ["a" * 320, "a" * 320]
    assert comparison["truncated"] is True
