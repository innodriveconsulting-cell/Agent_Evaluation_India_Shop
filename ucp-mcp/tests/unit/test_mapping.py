from fixtures import bundles
from ucp_mcp.mapping.product import build_product
from ucp_mcp.mapping.selection import Candidate, relax, select, signal_for


def test_missing_description_is_empty_plain_and_nothing_invented():
    b = bundles()["AZ-1"]
    p = build_product(b, variant_ids=["AZ-1-V01"])
    assert p["description"] == {"plain": ""}
    assert p["variants"][0]["description"] == {"plain": ""}


def test_stored_description_kept():
    p = build_product(bundles()["MY-1"], variant_ids=["MY-1-V01"])
    assert p["description"] == {"plain": "Banarasi silk saree with zari border"}


def test_availability_default_only_where_catalog_has_none():
    az = build_product(bundles()["AZ-1"], variant_ids=["AZ-1-V01"])
    assert az["variants"][0]["availability"] == {"available": True}
    fk = build_product(bundles()["FK-2"], variant_ids=["FK-2-V03"])
    assert fk["variants"][0]["availability"] == {"available": False, "status": "out_of_stock"}


def test_metadata_has_no_provenance_and_nulls_are_omitted():
    p = build_product(bundles()["FK-2"], variant_ids=["FK-2-V01"])
    assert p["metadata"] == {
        "attributes": {"Fit": "Slim"},
        "brand": "Levis",
        "gender": "men",
        "material": "Denim",
        "product_type": "Jeans",
    }
    assert "handle" not in p and "url" not in p and "tags" not in p
    no_rating = build_product(bundles()["AZ-2"], variant_ids=["AZ-2-V01"])
    assert "rating" not in no_rating


def test_price_ranges_follow_returned_variants():
    p = build_product(bundles()["FK-2"], variant_ids=["FK-2-V02", "FK-2-V01"])
    assert p["price_range"]["min"]["amount"] == 150000
    assert p["price_range"]["max"]["amount"] == 160000
    assert [v["id"] for v in p["variants"]] == ["FK-2-V02", "FK-2-V01"]


def candidates():
    def c(i, colour, size, ok=True):
        return Candidate(
            f"V{i}", ({"name": "Color", "label": colour}, {"name": "Size", "label": size}), ok
        )

    return [c(1, "Blue", "30"), c(2, "Blue", "32"), c(3, "Black", "30", ok=False)]


OPTIONS = [
    ("Color", [{"label": "Blue"}, {"label": "Black"}]),
    ("Size", [{"label": "30"}, {"label": "32"}]),
]


def test_no_selection_uses_featured_variant():
    s = select(candidates(), OPTIONS)
    assert s.variant_ids == ("V1",)
    assert [o["label"] for o in s.selected] == ["Blue", "30"]


def test_partial_selection_returns_matching_variants_and_signals():
    s = select(candidates(), OPTIONS, requested=[{"name": "Color", "label": "black"}])
    assert s.variant_ids == ("V3",)
    assert signal_for(s, "Size", "30") == (False, True)  # exists, out of stock
    assert signal_for(s, "Size", "32") == (False, False)  # no Black/32 variant
    assert signal_for(s, "Color", "Blue") == (True, True)


def test_relaxation_drops_from_end_of_preferences():
    req = [{"name": "Color", "label": "Black"}, {"name": "Size", "label": "32"}]
    s = select(candidates(), OPTIONS, requested=req, preferences=["Color", "Size"])
    assert [o["label"] for o in s.selected] == ["Black"]
    s = select(candidates(), OPTIONS, requested=req, preferences=["Size", "Color"])
    assert [o["label"] for o in s.selected] == ["32"]


def test_unpreferred_selections_are_dropped_first():
    req = [{"name": "Size", "label": "32"}, {"name": "Color", "label": "Black"}]
    kept = relax(req, ["Size"], lambda sel: len(sel) < 2)
    assert kept == [{"name": "Size", "label": "32"}]


def test_variant_id_fixes_selection():
    s = select(
        candidates(), OPTIONS, requested=[{"name": "Color", "label": "Blue"}], fixed_variant="V3"
    )
    assert s.variant_ids[0] == "V3"
    assert [o["label"] for o in s.selected] == ["Black", "30"]
