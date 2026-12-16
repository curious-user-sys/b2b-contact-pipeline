from dataclasses import dataclass
import os
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def _load_dotenv(env_path: Path | None = None) -> None:
    target = env_path or (Path(__file__).resolve().parents[1] / ".env")
    if not target.exists():
        return
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class DatabaseSettings:
    user: str
    password: str
    host: str
    port: int
    database: str

    @classmethod
    def from_env(cls) -> "DatabaseSettings":
        _load_dotenv()
        missing = [k for k in ("DB_USER", "DB_PASSWORD", "DB_NAME") if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"Eksik veritabanı ortam değişkenleri: {', '.join(missing)}")
        return cls(
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            host=os.environ.get("DB_HOST", "localhost"),
            port=int(os.environ.get("DB_PORT", "5432")),
            database=os.environ["DB_NAME"],
        )

    def to_url(self) -> URL:
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database,
        )


DATABASE_URL: URL = DatabaseSettings.from_env().to_url()

async_engine: AsyncEngine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    autoflush=False,
    expire_on_commit=False,
)


def build_async_engine_and_sessionmaker(
    pool_size: int = 2,
    max_overflow: int = 2,
    database_url: URL | None = None,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Her worker thread'in kendi event loop'u için izole engine ve session fabrikası üretir."""
    engine = create_async_engine(
        database_url or DATABASE_URL,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        autoflush=False,
        expire_on_commit=False,
    )
    return engine, factory


async def check_database_connection(engine: AsyncEngine | None = None) -> dict[str, str]:
    target_engine = engine or async_engine
    async with target_engine.connect() as connection:
        database_name, username = (
            await connection.execute(text("SELECT current_database(), current_user"))
        ).one()
        return {"database": database_name, "user": username, "status": "connected"}


async def dispose_engine(engine: AsyncEngine | None = None) -> None:
    await (engine or async_engine).dispose()