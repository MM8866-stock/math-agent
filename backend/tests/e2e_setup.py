import asyncio
import os
import sys

# Ensure we can import app
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.config import settings
from app.database import Base
import app.models  # noqa: F401


def e2e_database_url(url: str) -> str:
    if url.endswith("/questionbank_e2e"):
        return url
    return url.replace("/questionbank", "/questionbank_e2e")


async def main():
    # Use a specific E2E test DB
    import asyncpg

    print("Ensuring questionbank_e2e database exists...")
    try:
        sys_conn = await asyncpg.connect('postgresql://postgres:postgres@localhost:5432/postgres')
        try:
            await sys_conn.execute("CREATE DATABASE questionbank_e2e")
            print("Database created.")
        except asyncpg.exceptions.DuplicateDatabaseError:
            print("Database already exists.")
        finally:
            await sys_conn.close()
    except Exception as e:
        print(f"Warning: could not create database, it might already exist. Error: {e}")

    test_db_url_sync = e2e_database_url(settings.DATABASE_URL_SYNC)

    from sqlalchemy import create_engine
    sync_engine = create_engine(test_db_url_sync, echo=False)

    print(f"Creating tables in {test_db_url_sync}...")
    Base.metadata.drop_all(sync_engine)
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()
    print("Database setup complete.")


if __name__ == "__main__":
    asyncio.run(main())
