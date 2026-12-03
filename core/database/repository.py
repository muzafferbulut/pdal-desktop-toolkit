"""Local SQLite repository for batch presets and database connection profiles."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from core.database.credentials import (
    ICredentialStore,
    OSCredentialStore,
    make_credential_account,
)
from core.logger import get_logger

from .connection import DatabaseManager
from .models import BatchPreset, DbConnection

PRESET_SCHEMA_VERSION = 1

_log = get_logger("database.repository")


class Repository:
    """Manages CRUD operations for local presets and database connection profiles."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        credential_store: Optional[ICredentialStore] = None,
    ) -> None:
        self.credential_store: ICredentialStore = credential_store or OSCredentialStore()
        self.db_manager: DatabaseManager = db_manager or DatabaseManager()
        self.db_manager.init_db(credential_store=self.credential_store)

    def save_batch_preset(
        self,
        name: str,
        pipeline_config: List[Dict[str, Any]],
        description: str = "",
    ) -> bool:
        """Save a new versioned batch preset."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Preset name cannot be empty.")

        session = self.db_manager.get_session()
        try:
            payload = {
                "schema_version": PRESET_SCHEMA_VERSION,
                "stages": pipeline_config,
            }
            preset = BatchPreset(
                name=clean_name,
                description=description.strip(),
                pipeline_json=json.dumps(payload),
            )
            session.add(preset)
            session.commit()
            return True
        except Exception as exc:
            _log.error("Failed to save batch preset '%s': %s", clean_name, exc)
            session.rollback()
            return False
        finally:
            session.close()

    def get_all_presets(self) -> List[Dict[str, Any]]:
        """Return all saved batch presets, maintaining compatibility with unversioned lists."""
        session = self.db_manager.get_session()
        try:
            presets = (
                session.query(BatchPreset)
                .order_by(BatchPreset.created_at.desc())
                .all()
            )
            results: List[Dict[str, Any]] = []
            for p in presets:
                parsed = json.loads(p.pipeline_json)
                if isinstance(parsed, dict) and isinstance(parsed.get("stages"), list):
                    stages = parsed["stages"]
                elif isinstance(parsed, list):
                    stages = parsed
                else:
                    continue
                results.append(
                    {
                        "id": p.id,
                        "name": p.name,
                        "description": p.description or "",
                        "config": stages,
                        "date": p.created_at.strftime("%Y-%m-%d %H:%M") if p.created_at else "",
                    }
                )
            return results
        except Exception as exc:
            _log.error("Failed to load batch presets: %s", exc)
            return []
        finally:
            session.close()

    def delete_preset(self, preset_id: int) -> bool:
        """Delete a batch preset by ID."""
        session = self.db_manager.get_session()
        try:
            preset = session.query(BatchPreset).filter(BatchPreset.id == preset_id).first()
            if preset:
                session.delete(preset)
                session.commit()
                return True
            return False
        except Exception as exc:
            _log.error("Failed to delete preset id=%s: %s", preset_id, exc)
            session.rollback()
            return False
        finally:
            session.close()

    def save_connection(self, conn_data: Dict[str, Any]) -> bool:
        """Validate and persist a connection profile; store secret in OS credential manager."""
        name = str(conn_data.get("name", "")).strip()
        host = str(conn_data.get("host", "localhost")).strip()
        dbname = str(conn_data.get("database_name") or conn_data.get("dbname") or "").strip()
        if not name or not host or not dbname:
            _log.warning("Rejected incomplete connection profile (name/host/dbname required).")
            return False

        try:
            port = int(conn_data.get("port", 5432))
            if not (1 <= port <= 65535):
                raise ValueError("Port out of range")
        except (TypeError, ValueError) as exc:
            _log.warning("Invalid port for connection '%s': %s", name, exc)
            return False

        username = str(conn_data.get("username") or conn_data.get("user") or "").strip() or None
        password = conn_data.get("password")

        session = self.db_manager.get_session()
        try:
            conn = DbConnection(
                name=name,
                db_type=str(conn_data.get("db_type", "postgresql")),
                host=host,
                port=port,
                database_name=dbname,
                username=username,
            )
            session.add(conn)
            session.flush()

            if password:
                self.credential_store.set_password(
                    make_credential_account(name), str(password)
                )

            session.commit()
            return True
        except Exception as exc:
            _log.error("Failed to save connection '%s': %s", name, exc)
            session.rollback()
            return False
        finally:
            session.close()

    def get_connections(self) -> List[Dict[str, Any]]:
        """Return saved connection metadata WITHOUT plaintext passwords."""
        session = self.db_manager.get_session()
        try:
            conns = session.query(DbConnection).order_by(DbConnection.name.asc()).all()
            return [
                {
                    "id": c.id,
                    "name": c.name,
                    "type": c.db_type,
                    "host": c.host,
                    "port": c.port,
                    "dbname": c.database_name,
                    "user": c.username or "",
                }
                for c in conns
            ]
        except Exception as exc:
            _log.error("Failed to fetch saved connections: %s", exc)
            return []
        finally:
            session.close()

    def resolve_connection(self, conn_meta: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve a connection metadata dict into an executable dict with secret from OS store."""
        resolved = dict(conn_meta)
        if resolved.get("password"):
            return resolved
        name = str(resolved.get("name", "")).strip()
        if name:
            secret = self.credential_store.get_password(make_credential_account(name))
            resolved["password"] = secret or ""
        else:
            resolved["password"] = ""
        return resolved

    def delete_connection(self, conn_id: int) -> bool:
        """Delete connection profile from SQLite and remove its secret from the OS store."""
        session = self.db_manager.get_session()
        try:
            conn = session.query(DbConnection).filter(DbConnection.id == conn_id).first()
            if not conn:
                return False
            conn_name = conn.name
            session.delete(conn)
            session.commit()
            try:
                self.credential_store.delete_password(make_credential_account(conn_name))
            except Exception as exc:
                _log.warning("Could not delete stored credential for '%s': %s", conn_name, exc)
            return True
        except Exception as exc:
            _log.error("Failed to delete connection id=%s: %s", conn_id, exc)
            session.rollback()
            return False
        finally:
            session.close()

    def close(self) -> None:
        self.db_manager.close()

    def __enter__(self) -> Repository:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
