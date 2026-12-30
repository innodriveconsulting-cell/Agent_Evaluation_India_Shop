"""Every SQL statement the server runs, in one place.

Rules (checked by tests/unit/test_repo_rules.py):
  - every statement has an ORDER BY, and every text sort key uses COLLATE "C"
    (code-point order, identical to Python's sort, whatever the database locale)
  - the index statement selects no experiment-sensitive column
``{s}`` is replaced by the quoted schema name.
"""

from __future__ import annotations

from typing import Any, Final

from psycopg import sql

CATALOG_VERSIONS: Final = """
SELECT "version_id" FROM {s}."catalog_versions" ORDER BY "version_id" COLLATE "C"
"""

SERVER_INFO: Final = """
SELECT i."server_version", i."read_only"
  FROM (SELECT current_setting('server_version') AS server_version,
               current_setting('default_transaction_read_only') AS read_only) i
 ORDER BY i."server_version" COLLATE "C"
"""

# One row per product: the index document fields (and product type for the filter table).
INDEX_DOCS: Final = """
SELECT p."id", p."title", p."metadata.brand" AS brand, c."value" AS category,
       p."metadata.material" AS material, p."metadata.gender" AS gender,
       p."description.plain" AS description, p."metadata.product_type" AS product_type,
       (SELECT string_agg(vo."label", ' ' ORDER BY v."position", vo."position")
          FROM {s}."variants" v JOIN {s}."variant_options" vo ON vo."variant_id" = v."id"
         WHERE v."product_id" = p."id" AND vo."name" = 'Color') AS color,
       (SELECT string_agg(vo."label", ' ' ORDER BY v."position", vo."position")
          FROM {s}."variants" v JOIN {s}."variant_options" vo ON vo."variant_id" = v."id"
         WHERE v."product_id" = p."id" AND vo."name" = 'Size') AS size
  FROM {s}."products" p
  LEFT JOIN {s}."product_categories" c
    ON c."product_id" = p."id" AND c."taxonomy" = 'research-v1'
 ORDER BY p."id" COLLATE "C"
"""

VARIANT_PRICES: Final = """
SELECT v."product_id", v."price.amount" AS amount, v."price.currency" AS currency
  FROM {s}."variants" v
 ORDER BY v."product_id" COLLATE "C", v."position"
"""

ALL_IDS: Final = """
SELECT v."product_id", v."id" AS variant_id, p."metadata.source_dataset" AS source
  FROM {s}."variants" v JOIN {s}."products" p ON p."id" = v."product_id"
 ORDER BY v."product_id" COLLATE "C", v."position"
"""

RESOLVE_IDS: Final = """
SELECT r."input_id", r."product_id", r."variant_id"
  FROM (SELECT p."id" AS input_id, p."id" AS product_id, NULL::text AS variant_id
          FROM {s}."products" p WHERE p."id" = ANY(%(ids)s)
        UNION ALL
        SELECT v."id", v."product_id", v."id" FROM {s}."variants" v
         WHERE v."id" = ANY(%(ids)s)) r
 ORDER BY r."input_id" COLLATE "C", r."variant_id" COLLATE "C" NULLS FIRST
"""

PRODUCTS: Final = """
SELECT "id", "handle", "title", "description.plain", "description.html",
       "description.markdown", "url", "rating.value", "rating.scale_min", "rating.scale_max",
       "rating.count", "tags", "metadata.brand", "metadata.material", "metadata.product_type",
       "metadata.gender", "metadata.extra" -> 'attributes' AS attributes
  FROM {s}."products" WHERE "id" = ANY(%(ids)s)
 ORDER BY "id" COLLATE "C"
"""

PRODUCT_CATEGORIES: Final = """
SELECT "product_id", "value", "taxonomy" FROM {s}."product_categories"
 WHERE "product_id" = ANY(%(ids)s) AND "taxonomy" = 'research-v1'
 ORDER BY "product_id" COLLATE "C", "position"
"""

PRODUCT_OPTIONS: Final = """
SELECT "product_id", "option_position", "name", "value_position", "values.id", "values.label"
  FROM {s}."product_options" WHERE "product_id" = ANY(%(ids)s)
 ORDER BY "product_id" COLLATE "C", "option_position", "value_position"
"""

VARIANTS: Final = """
SELECT "id", "product_id", "position", "sku", "handle", "title", "description.plain",
       "description.html", "description.markdown", "url", "price.amount", "price.currency",
       "list_price.amount", "list_price.currency", "quantity_unit.unit", "quantity_unit.scale",
       "quantity_unit.display_text", "quantity_unit.increment", "unit_price.amount",
       "unit_price.currency", "unit_price.measure.value", "unit_price.measure.unit",
       "unit_price.measure.scale", "unit_price.measure.display_text",
       "unit_price.reference.value", "unit_price.reference.unit", "unit_price.reference.scale",
       "unit_price.reference.display_text", "availability.available", "availability.status",
       "rating.value", "rating.scale_min", "rating.scale_max", "rating.count", "tags",
       "metadata", "seller.name"
  FROM {s}."variants" WHERE "product_id" = ANY(%(ids)s)
 ORDER BY "product_id" COLLATE "C", "position"
"""

VARIANT_OPTIONS: Final = """
SELECT vo."variant_id", vo."position", vo."name", vo."id", vo."label"
  FROM {s}."variant_options" vo JOIN {s}."variants" v ON v."id" = vo."variant_id"
 WHERE v."product_id" = ANY(%(ids)s)
 ORDER BY vo."variant_id" COLLATE "C", vo."position"
"""

MEDIA: Final = """
SELECT "product_id", "variant_id", "position", "type", "url", "alt_text", "width", "height"
  FROM {s}."media" WHERE "product_id" = ANY(%(ids)s)
 ORDER BY "product_id" COLLATE "C", "variant_id" COLLATE "C" NULLS FIRST, "position"
"""

SELLER_LINKS: Final = """
SELECT l."variant_id", l."position", l."type", l."url", l."title"
  FROM {s}."variant_seller_links" l JOIN {s}."variants" v ON v."id" = l."variant_id"
 WHERE v."product_id" = ANY(%(ids)s)
 ORDER BY l."variant_id" COLLATE "C", l."position"
"""

BARCODES: Final = """
SELECT b."variant_id", b."position", b."type", b."value"
  FROM {s}."variant_barcodes" b JOIN {s}."variants" v ON v."id" = b."variant_id"
 WHERE v."product_id" = ANY(%(ids)s)
 ORDER BY b."variant_id" COLLATE "C", b."position"
"""

VARIANT_CATEGORIES: Final = """
SELECT c."variant_id", c."position", c."value", c."taxonomy"
  FROM {s}."variant_categories" c JOIN {s}."variants" v ON v."id" = c."variant_id"
 WHERE v."product_id" = ANY(%(ids)s)
 ORDER BY c."variant_id" COLLATE "C", c."position"
"""

ALL_STATEMENTS: Final = {
    "CATALOG_VERSIONS": CATALOG_VERSIONS,
    "SERVER_INFO": SERVER_INFO,
    "INDEX_DOCS": INDEX_DOCS,
    "VARIANT_PRICES": VARIANT_PRICES,
    "ALL_IDS": ALL_IDS,
    "RESOLVE_IDS": RESOLVE_IDS,
    "PRODUCTS": PRODUCTS,
    "PRODUCT_CATEGORIES": PRODUCT_CATEGORIES,
    "PRODUCT_OPTIONS": PRODUCT_OPTIONS,
    "VARIANTS": VARIANTS,
    "VARIANT_OPTIONS": VARIANT_OPTIONS,
    "MEDIA": MEDIA,
    "SELLER_LINKS": SELLER_LINKS,
    "BARCODES": BARCODES,
    "VARIANT_CATEGORIES": VARIANT_CATEGORIES,
}


def compose(text: str, schema: str) -> sql.Composed:
    """Fill in the schema identifier safely."""
    return sql.SQL(text.strip()).format(s=sql.Identifier(schema))


def with_ids(text: str, schema: str, ids: list[str]) -> tuple[sql.Composed, dict[str, Any]]:
    """A statement and its ``ids`` parameter."""
    return compose(text, schema), {"ids": ids}
