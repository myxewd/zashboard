"""Run database migrations: python -m zashd.migrate --config config.yaml."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .config import ConfigError, load_config


def run_migrations(config_path: str) -> int:
    from alembic import command
    from alembic.config import Config as AlembicConfig

    config = load_config(config_path)
    server_dir = Path(__file__).resolve().parent.parent.parent
    src_dir = server_dir / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    alembic_ini = server_dir / "alembic.ini"
    if not alembic_ini.exists():
        raise ConfigError(f"alembic.ini not found at {alembic_ini}")
    alembic_cfg = AlembicConfig(str(alembic_ini))
    alembic_cfg.set_main_option("script_location", str(server_dir / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", config.database.url)
    alembic_cfg.attributes["sqlalchemy_url"] = config.database.url
    command.upgrade(alembic_cfg, "head")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zashd.migrate", description="Apply zashd database migrations")
    parser.add_argument("--config", default=os.environ.get("ZASHD_CONFIG") or "config.yaml")
    args = parser.parse_args(argv)
    try:
        return run_migrations(args.config)
    except ConfigError as exc:
        print(f"zashd.migrate: configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
