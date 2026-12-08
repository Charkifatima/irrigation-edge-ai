import os
from collections.abc import Mapping

from sqlalchemy.engine import URL


def get_database_url(environ: Mapping[str, str] | None = None) -> URL:
    environment = os.environ if environ is None else environ
    required = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    missing = [key for key in required if not environment.get(key, "").strip()]
    if missing:
        raise ValueError(
            "Missing required PostgreSQL configuration: "
            + ", ".join(missing)
        )

    host = environment.get("POSTGRES_HOST", "postgres")
    if not host.strip():
        raise ValueError("POSTGRES_HOST must not be empty")

    try:
        port = int(environment.get("POSTGRES_PORT", "5432"))
    except ValueError as error:
        raise ValueError("POSTGRES_PORT must be an integer") from error
    if not 1 <= port <= 65535:
        raise ValueError("POSTGRES_PORT must be between 1 and 65535")

    return URL.create(
        drivername="postgresql+psycopg",
        username=environment["POSTGRES_USER"],
        password=environment["POSTGRES_PASSWORD"],
        host=host,
        port=port,
        database=environment["POSTGRES_DB"],
    )
