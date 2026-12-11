from pathlib import Path
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parents[1]
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'schedulo.db'}")
if DATABASE_URL.startswith("postgresql://"):
    # SQLAlchemy otherwise selects the psycopg2 dialect for this shorthand,
    # while the project intentionally installs the psycopg v3 driver.
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    # Reuse a few open connections instead of opening a new one for every
    # request: a fresh TLS connection to a hosted database costs a few hundred
    # milliseconds. Hosted Postgres (Neon) closes idle connections when it
    # sleeps, so every connection is checked before use (pool_pre_ping) and
    # replaced after four minutes (pool_recycle), before Neon's five-minute
    # sleep. prepare_threshold=None keeps psycopg from using server-side
    # prepared statements, which break behind Neon's connection pooler and
    # after the database wakes up.
    engine = create_engine(
        DATABASE_URL,
        pool_size=int(os.getenv("DB_POOL_SIZE", "3")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "5")),
        pool_pre_ping=True,
        pool_recycle=240,
        pool_timeout=20,
        connect_args={"prepare_threshold": None, "connect_timeout": 15},
    )
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
