import os
import re

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "panaderia_saas.settings")

import django

django.setup()

from django.db import connection


assert connection.vendor == "postgresql"
with connection.cursor() as cursor:
    cursor.execute(
        """
        SELECT conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE conname = 'o2c_cxc_un_origen_ck'
        ORDER BY conname
        """
    )
    constraints = dict(cursor.fetchall())

    cursor.execute(
        """
        SELECT
            idx.indisunique,
            idx.indisvalid,
            idx.indisready,
            idx.indpred IS NOT NULL AS is_partial,
            pg_get_expr(idx.indpred, idx.indrelid) AS predicate,
            ARRAY(
                SELECT attribute.attname
                FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY AS key(attnum, position)
                JOIN pg_attribute AS attribute
                  ON attribute.attrelid = idx.indrelid
                 AND attribute.attnum = key.attnum
                WHERE key.position <= idx.indnkeyatts
                ORDER BY key.position
            ) AS key_columns
        FROM pg_index AS idx
        JOIN pg_class AS index_class ON index_class.oid = idx.indexrelid
        JOIN pg_class AS table_class ON table_class.oid = idx.indrelid
        JOIN pg_namespace AS namespace ON namespace.oid = table_class.relnamespace
        WHERE namespace.nspname = current_schema()
          AND table_class.relname = 'comercial_movimientofactoring'
          AND index_class.relname = 'o2c_movfact_cesion_idem_uniq'
        """
    )
    partial_index = cursor.fetchone()

assert "o2c_cxc_un_origen_ck" in constraints
assert "factura_id IS NOT NULL" in constraints["o2c_cxc_un_origen_ck"]
assert "factura_historica_id IS NOT NULL" in constraints["o2c_cxc_un_origen_ck"]

assert partial_index is not None
is_unique, is_valid, is_ready, is_partial, predicate, key_columns = partial_index
assert is_unique and is_valid and is_ready and is_partial
assert key_columns == ["cesion_id", "clave_idempotencia"]

normalized_predicate = re.sub(
    r"\s+|::(?:text|character varying)",
    "",
    predicate.lower(),
)
excludes_empty_keys = (
    "clave_idempotencia" in normalized_predicate
    and (
        "<>''" in normalized_predicate
        or "!=''" in normalized_predicate
        or ("not(" in normalized_predicate and "=''" in normalized_predicate)
    )
)
assert excludes_empty_keys
print("FINANCIAL_SCHEMA=OK")
