"""PostgreSQL / pgpointcloud database inspector with strict identifier validation and pool disposal."""

from __future__ import annotations

import warnings
from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SAWarning
from sqlalchemy.pool import NullPool

from core.database.credentials import build_sqlalchemy_pg_url
from core.database.query_builder import quote_identifier, validate_identifier
from core.logger import get_logger, redact_secrets

_log = get_logger("database.inspector")


class DbInspector:
    """Inspects and manages PostgreSQL/pgpointcloud schemas and tables safely."""

    def __init__(self, conn_info: Dict[str, Any], connect_timeout: int = 10) -> None:
        self.conn_info = dict(conn_info)
        self.engine: Engine = self._create_engine(connect_timeout=connect_timeout)
        self.inspector = inspect(self.engine)

    def _create_engine(self, connect_timeout: int = 10) -> Engine:
        url = build_sqlalchemy_pg_url(self.conn_info)
        return create_engine(
            url,
            poolclass=NullPool,
            connect_args={"connect_timeout": connect_timeout},
        )

    def close(self) -> None:
        """Dispose the SQLAlchemy engine deterministically."""
        self.engine.dispose()

    def __enter__(self) -> DbInspector:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def get_schemas(self) -> List[str]:
        return list(self.inspector.get_schema_names())

    def get_tables(self, schema: str) -> List[str]:
        safe_schema = validate_identifier(schema, label="schema name")
        return list(self.inspector.get_table_names(schema=safe_schema))

    def get_views(self, schema: str) -> List[str]:
        safe_schema = validate_identifier(schema, label="schema name")
        return list(self.inspector.get_view_names(schema=safe_schema))

    def get_columns(self, schema: str, table: str) -> List[Dict[str, Any]]:
        safe_schema = validate_identifier(schema, label="schema name")
        safe_table = validate_identifier(table, label="table name")
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=SAWarning,
                message=".*Did not recognize type 'pcpatch'.*",
            )
            return list(self.inspector.get_columns(table_name=safe_table, schema=safe_schema))

    def validate_pc_table(self, schema: str, table: str) -> bool:
        try:
            columns = {col["name"].lower() for col in self.get_columns(schema, table)}
            required = {"id", "patch", "pcid", "source", "created_at"}
            return required.issubset(columns)
        except Exception as exc:
            _log.warning("Failed to validate point cloud table %s.%s: %s", schema, table, exc)
            return False

    def execute_query(
        self,
        sql: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Execute a parameterized read query and return a DataFrame."""
        try:
            with self.engine.connect() as conn:
                result = pd.read_sql_query(text(sql), conn, params=params or {})
                return {"status": True, "data": result}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Database query failed: %s", safe_err)
            return {"status": False, "error": safe_err}

    def create_schema(self, schema_name: str) -> Dict[str, Any]:
        try:
            q_schema = quote_identifier(schema_name, label="schema name")
            with self.engine.begin() as conn:
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {q_schema}"))
            return {"status": True}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Failed to create schema '%s': %s", schema_name, safe_err)
            return {"status": False, "error": safe_err}

    def create_pc_table(self, schema_name: str, table_name: str) -> Dict[str, Any]:
        try:
            safe_schema = validate_identifier(schema_name, label="schema name")
            safe_table = validate_identifier(table_name, label="table name")
            q_schema = quote_identifier(safe_schema, label="schema name")
            q_table = quote_identifier(safe_table, label="table name")
            q_func = quote_identifier(f"fn_fill_pcid_{safe_table}", label="function name")
            q_trig = quote_identifier(f"trg_fill_pcid_{safe_table}", label="trigger name")

            create_sql = f"""
            CREATE TABLE {q_schema}.{q_table} (
                id SERIAL PRIMARY KEY,
                pcid INTEGER,
                patch public.PCPATCH,
                source TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
            trigger_func = f"""
            CREATE OR REPLACE FUNCTION {q_schema}.{q_func}()
            RETURNS TRIGGER AS $$
            BEGIN
                NEW.pcid := public.pc_pcid(NEW.patch);
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
            trigger_bind = f"""
            CREATE TRIGGER {q_trig}
            BEFORE INSERT ON {q_schema}.{q_table}
            FOR EACH ROW EXECUTE FUNCTION {q_schema}.{q_func}();
            """

            with self.engine.begin() as conn:
                conn.execute(text(create_sql))
                conn.execute(text(trigger_func))
                conn.execute(text(trigger_bind))
            return {"status": True}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error(
                "Failed to create point cloud table %s.%s: %s",
                schema_name,
                table_name,
                safe_err,
            )
            return {"status": False, "error": safe_err}

    def get_table_srid(self, schema: str, table: str) -> int:
        try:
            q_schema = quote_identifier(schema, label="schema name")
            q_table = quote_identifier(table, label="table name")
            sql = (
                "SELECT srid FROM public.pointcloud_formats "
                f"WHERE pcid = (SELECT pcid FROM {q_schema}.{q_table} "
                "WHERE pcid IS NOT NULL LIMIT 1)"
            )
            res = self.execute_query(sql)
            if res["status"] and not res["data"].empty:
                return int(res["data"].iloc[0]["srid"])
        except Exception as exc:
            _log.warning("Could not detect SRID for %s.%s: %s", schema, table, exc)
        return 4326

    def drop_table(self, schema: str, table: str) -> Dict[str, Any]:
        try:
            q_schema = quote_identifier(schema, label="schema name")
            q_table = quote_identifier(table, label="table name")
            with self.engine.begin() as conn:
                conn.execute(text(f"DROP TABLE {q_schema}.{q_table}"))
            return {"status": True}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Failed to drop table %s.%s: %s", schema, table, safe_err)
            return {"status": False, "error": safe_err}
