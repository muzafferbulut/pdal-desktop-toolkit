"""Local SQLite database manager with user-directory paths, disposal, and schema versioning."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from core.database.credentials import ICredentialStore, make_credential_account
from core.logger import get_logger
from core.paths import get_database_path

from .models import Base

CURRENT_SCHEMA_VERSION = 2

_log = get_logger("database.connection")


class DatabaseManager:
    """Manages the local SQLite engine, schema migrations, and session lifecycle."""

    def __init__(self, db_url: Optional[str] = None) -> None:
        self.db_url = db_url or f"sqlite:///{get_database_path()}"
        self.engine: Engine = create_engine(
            self.db_url,
            echo=False,
            connect_args={"check_same_thread": False},
        )
        self.SessionLocal = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=self.engine,
        )

    def init_db(self, credential_store: Optional[ICredentialStore] = None) -> None:
        """Create tables if missing and migrate legacy schemas safely."""
        Base.metadata.create_all(bind=self.engine)
        self._run_migrations(credential_store=credential_store)

    def get_schema_version(self) -> int:
        with self.engine.connect() as conn:
            row = conn.execute(text("PRAGMA user_version")).fetchone()
            return int(row[0]) if row else 0

    def _run_migrations(self, credential_store: Optional[ICredentialStore]) -> None:
        """Migrate legacy v0/v1 databases that stored plaintext passwords in `db_connections`."""
        version = self.get_schema_version()
        if version >= CURRENT_SCHEMA_VERSION:
            return

        insp = inspect(self.engine)
        if insp.has_table("db_connections"):
            col_names = {col["name"] for col in insp.get_columns("db_connections")}
            if "password" in col_names:
                _log.info("Migrating legacy db_connections table to remove plaintext passwords.")
                with self.engine.begin() as conn:
                    rows = conn.execute(
                        text("SELECT name, password FROM db_connections WHERE password IS NOT NULL AND password != ''")
                    ).fetchall()
                    if credential_store is not None:
                        for conn_name, raw_pw in rows:
                            try:
                                credential_store.set_password(
                                    make_credential_account(str(conn_name)),
                                    str(raw_pw),
                                )
                            except Exception as exc:
                                _log.warning(
                                    "Could not migrate password for connection '%s': %s",
                                    conn_name,
                                    exc,
                                )

                    conn.execute(
                        text(
                            """
                            CREATE TABLE db_connections_new (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                name VARCHAR(100) NOT NULL UNIQUE,
                                db_type VARCHAR(20),
                                host VARCHAR(100),
                                port INTEGER,
                                database_name VARCHAR(100) NOT NULL,
                                username VARCHAR(100),
                                created_at DATETIME
                            )
                            """
                        )
                    )
                    conn.execute(
                        text(
                            """
                            INSERT INTO db_connections_new (id, name, db_type, host, port, database_name, username, created_at)
                            SELECT id, name, db_type, host, port, database_name, username, created_at
                            FROM db_connections
                            """
                        )
                    )
                    conn.execute(text("DROP TABLE db_connections"))
                    conn.execute(text("ALTER TABLE db_connections_new RENAME TO db_connections"))

        with self.engine.begin() as conn:
            conn.execute(text(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}"))

    def get_session(self) -> Session:
        """Open a new SQLAlchemy session."""
        return self.SessionLocal()

    def close(self) -> None:
        """Dispose the SQLAlchemy engine and release all pooled connections."""
        self.engine.dispose()

    def __enter__(self) -> DatabaseManager:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
