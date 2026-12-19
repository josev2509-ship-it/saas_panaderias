import os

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
        WHERE conname IN ('o2c_cxc_un_origen_ck', 'o2c_movfact_cesion_idem_uniq')
        ORDER BY conname
        """
    )
    constraints = dict(cursor.fetchall())

assert "o2c_cxc_un_origen_ck" in constraints
assert "factura_id IS NOT NULL" in constraints["o2c_cxc_un_origen_ck"]
assert "factura_historica_id IS NOT NULL" in constraints["o2c_cxc_un_origen_ck"]
assert "o2c_movfact_cesion_idem_uniq" in constraints
print("FINANCIAL_SCHEMA=OK")
