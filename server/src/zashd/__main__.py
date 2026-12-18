"""Entrypoint: python -m zashd --config config.yaml."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from .app import create_app
from .config import ConfigError, load_config
from .logging_setup import configure_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="zashd", description="zashboard backend service")
    parser.add_argument(
        "--config",
        default=os.environ.get("ZASHD_CONFIG") or "config.yaml",
        help="path to config.yaml (default: $ZASHD_CONFIG or ./config.yaml)",
    )
    parser.add_argument("--host", default=None, help="override server.listen host")
    parser.add_argument("--port", type=int, default=None, help="override server.listen port")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"zashd: configuration error: {exc}", file=sys.stderr)
        return 2
    configure_logging(config.logging.level, config.logging.format)
    app = create_app(config)
    host = args.host or config.server.listen_host
    port = args.port or config.server.listen_port
    uvicorn.run(
        app,
        host=host,
        port=port,
        log_config=None,
        access_log=False,
        proxy_headers=False,
        server_header=False,
        ws_max_size=config.proxy.ws_max_message_bytes,
        ws_ping_interval=20,
        ws_ping_timeout=20,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
