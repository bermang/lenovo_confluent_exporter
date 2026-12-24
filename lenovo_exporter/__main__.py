import argparse
import asyncio
import logging
import sys

import yaml
from prometheus_client import CollectorRegistry, start_http_server

from .config import Loader, resolve
from .runtime import Exporter


def main():
    parser = argparse.ArgumentParser(description="Lenovo Confluent exporter")
    parser.add_argument("-f", "--configfile", default="/etc/confluent/exporter/config.yaml")
    parser.add_argument("--listen", help="Bind address (v2 defaults to 127.0.0.1)")
    parser.add_argument("--check-config", action="store_true")
    args = parser.parse_args()
    try:
        with open(args.configfile, encoding="utf-8") as stream:
            cfg = resolve(yaml.load(stream, Loader=Loader))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    if args.check_config:
        print(yaml.safe_dump(cfg, sort_keys=False))
        return
    sys.path.append("/opt/confluent/lib/python")
    logging.basicConfig(level=logging.INFO)
    exporter = Exporter(cfg)
    registry = CollectorRegistry()
    registry.register(exporter.snapshot)
    address = args.listen or ("127.0.0.1" if cfg["version"] == 2 else "0.0.0.0")
    server, thread = start_http_server(cfg["port"], addr=address, registry=registry)
    logging.info("Serving metrics on %s port %s", address, server.server_port)
    try:
        asyncio.run(exporter.run())
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
