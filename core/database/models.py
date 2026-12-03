"""SQLAlchemy ORM models for local toolkit metadata and connection profiles."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BatchPreset(Base):
    """Saved batch processing pipeline preset."""

    __tablename__ = "batch_presets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    description = Column(String(255), nullable=True)
    pipeline_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utc_now)

    def __repr__(self) -> str:
        return f"<BatchPreset(name='{self.name}')>"


class DbConnection(Base):
    """Saved database connection profile (passwords are stored in the OS credential store)."""

    __tablename__ = "db_connections"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False, unique=True)
    db_type = Column(String(20), default="postgresql")
    host = Column(String(100), default="localhost")
    port = Column(Integer, default=5432)
    database_name = Column(String(100), nullable=False)
    username = Column(String(100), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utc_now)

    def __repr__(self) -> str:
        return f"<DbConnection(name='{self.name}', host='{self.host}')>"
