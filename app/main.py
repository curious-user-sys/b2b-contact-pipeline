import asyncio

from app.database import check_database_connection, dispose_engine


async def _run() -> None:
    try:
        print(f"B2B Contact Pipeline is ready! DB: {await check_database_connection()}")
    finally:
        await dispose_engine()


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
