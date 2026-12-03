"""Unit tests for SQL query builder, identifier validation, and credential security."""

from __future__ import annotations

import sys
import unittest

from core.database.credentials import (
    InMemoryCredentialStore,
    OSCredentialStore,
    build_libpq_conninfo,
    build_sqlalchemy_pg_url,
    strip_secrets_from_pipeline,
)
from core.database.query_builder import (
    FilterRule,
    SpatialFilter,
    build_pointcloud_where_clause,
    quote_identifier,
    validate_identifier,
    validate_operator,
    validate_wkt_line,
    validate_wkt_polygon,
)
from core.logger import redact_secrets


class TestSqlSecurity(unittest.TestCase):
    def test_validate_identifier_accepts_valid_names(self) -> None:
        self.assertEqual(validate_identifier("public"), "public")
        self.assertEqual(validate_identifier("pc_table_01"), "pc_table_01")
        self.assertEqual(quote_identifier("my_schema"), '"my_schema"')

    def test_validate_identifier_rejects_sql_injection_payloads(self) -> None:
        malicious = [
            'public"; DROP TABLE users; --',
            "table name",
            "123_starts_with_digit",
            "",
            "a" * 64,
            "schema.table",
            "tbl' OR '1'='1",
        ]
        for bad in malicious:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_identifier(bad)

    def test_validate_operator_rejects_injection(self) -> None:
        self.assertEqual(validate_operator("like"), "LIKE")
        for bad in ("= 1 OR 1=1 --", "ILIKE; DROP", "=="):
            with self.assertRaises(ValueError):
                validate_operator(bad)

    def test_validate_wkt_rejects_sql_injection_and_wrong_geom_type(self) -> None:
        poly = validate_wkt_polygon("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        self.assertTrue(poly.startswith("POLYGON"))

        line = validate_wkt_line("LINESTRING(0 0, 1 1)")
        self.assertTrue(line.startswith("LINESTRING"))

        with self.assertRaises(ValueError):
            validate_wkt_polygon("POLYGON((0 0, 1 0, 1 1, 0 0))', 4326); DROP TABLE x; --")
        with self.assertRaises(ValueError):
            validate_wkt_polygon("POINT(1 2)")
        with self.assertRaises(ValueError):
            validate_wkt_line("POLYGON((0 0, 1 0, 1 1, 0 0))")

    def test_build_pointcloud_where_parameterizes_malicious_rule_values(self) -> None:
        payload = "x' OR '1'='1; DROP TABLE patches; --"
        sa_where, params, pdal_where = build_pointcloud_where_clause(
            rules=[
                FilterRule(column="source", operator="=", value=payload),
                FilterRule(column="pcid", operator=">=", value="2"),
            ],
            allowed_columns=["source", "pcid", "id"],
            spatial_filter=SpatialFilter(kind="bbox", coords=(28.0, 40.0, 29.5, 41.5)),
        )

        # SQLAlchemy WHERE uses bind placeholders, never raw payload text.
        self.assertIn(":p_0", sa_where)
        self.assertIn(":p_1", sa_where)
        self.assertNotIn("DROP TABLE", sa_where)
        self.assertEqual(params["p_0"], payload)
        self.assertEqual(params["p_1"], 2)

        # PDAL WHERE escapes single quotes cleanly by doubling them.
        self.assertIn("'x'' OR ''1''=''1; DROP TABLE patches; --'", pdal_where)
        self.assertIn('"pcid" >= 2', pdal_where)

    def test_build_pointcloud_where_rejects_disallowed_column(self) -> None:
        with self.assertRaises(ValueError):
            build_pointcloud_where_clause(
                rules=[FilterRule(column="secret_col", operator="=", value="1")],
                allowed_columns=["id", "source"],
            )

    def test_build_pointcloud_where_line_buffer_validation(self) -> None:
        sa_where, params, pdal_where = build_pointcloud_where_clause(
            rules=[],
            spatial_filter=SpatialFilter(
                kind="line", wkt="LINESTRING(29.0 41.0, 29.1 41.1)", buffer_m=15.0
            ),
        )
        self.assertIn(":buffer_m", sa_where)
        self.assertEqual(params["buffer_m"], 15.0)
        self.assertIn("ST_Buffer", pdal_where)

        with self.assertRaises(ValueError):
            build_pointcloud_where_clause(
                rules=[],
                spatial_filter=SpatialFilter(
                    kind="line", wkt="LINESTRING(29.0 41.0, 29.1 41.1)", buffer_m=-5.0
                ),
            )


class TestCredentialsAndRedaction(unittest.TestCase):
    def test_connection_builders_escape_special_password_characters(self) -> None:
        conn = {
            "host": "db.example.local",
            "port": 5432,
            "dbname": "lidar_db",
            "user": "gis_user",
            "password": "p@ss:w/rd'with spaces\\and#hash",
        }
        url = build_sqlalchemy_pg_url(conn)
        self.assertEqual(url.password, conn["password"])
        self.assertEqual(url.host, "db.example.local")
        self.assertEqual(url.port, 5432)

        libpq = build_libpq_conninfo(conn)
        self.assertIn("password='p@ss:w/rd\\'with spaces\\\\and#hash'", libpq)

    def test_strip_secrets_from_pipeline_masks_password(self) -> None:
        stages = [
            {
                "type": "readers.pgpointcloud",
                "connection": "host='localhost' port=5432 dbname='pc' user='u' password='super_secret_pw'",
            },
            {"type": "filters.smrf"},
        ]
        sanitized = strip_secrets_from_pipeline(stages)
        self.assertNotIn("super_secret_pw", sanitized[0]["connection"])
        self.assertIn("password='***'", sanitized[0]["connection"])
        # Original input must not be mutated.
        self.assertIn("super_secret_pw", stages[0]["connection"])

    def test_redact_secrets_masks_uri_and_kv(self) -> None:
        msg = "Connect failed for postgresql://admin:TopSecret123@localhost:5432/db password='abc'"
        cleaned = redact_secrets(msg)
        self.assertNotIn("TopSecret123", cleaned)
        self.assertNotIn("'abc'", cleaned)

    def test_in_memory_credential_store_lifecycle(self) -> None:
        store = InMemoryCredentialStore()
        store.set_password("acct", "secret")
        self.assertEqual(store.get_password("acct"), "secret")
        store.delete_password("acct")
        self.assertIsNone(store.get_password("acct"))

    @unittest.skipUnless(sys.platform == "win32", "Windows Credential Manager test")
    def test_windows_os_credential_store_roundtrip(self) -> None:
        store = OSCredentialStore(service_name="PDALDesktopToolkit_UnitTest")
        acct = "test_temp_account"
        try:
            store.set_password(acct, "s3cr3t!@#")
            self.assertEqual(store.get_password(acct), "s3cr3t!@#")
        finally:
            store.delete_password(acct)
        self.assertIsNone(store.get_password(acct))


if __name__ == "__main__":
    unittest.main()
