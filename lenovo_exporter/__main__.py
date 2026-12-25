import argparse
import asyncio
import logging
import signal
import sys
from importlib.metadata import PackageNotFoundError, version

import yaml
from prometheus_client import start_http_server

from .config import Loader, resolve
from .exposition import registry_for
from .runtime import Exporter


def package_version():
    try:
        return version("lenovo-confluent-exporter")
    except PackageNotFoundError:
        return "source"


async def serve(exporter):
    """Let systemd stop the asyncio workers before the HTTP server is closed."""
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(exporter.run())
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        logging.info("Polling stopped")
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser(description="Lenovo Confluent exporter")
    parser.add_argument("--version", action="version", version="%(prog)s " + package_version())
    parser.add_argument("-f", "--configfile", default="/etc/confluent/exporter/config.yaml")
    parser.add_argument("--listen", help="Bind address (v2 defaults to 127.0.0.1)")
    parser.add_argument("--detailed-metrics", action="store_true",
                        help="Include latency histograms and per-method scheduler statistics")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true")
    mode.add_argument("--diagnose-sensors", action="store_true",
                      help="Read all raw sensors once on eligible nodes and report unmapped names")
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
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.diagnose_sensors:
        from .diagnostics import diagnose
        raise SystemExit(0 if asyncio.run(diagnose(cfg)) else 1)
    exporter = Exporter(cfg)
    registry = registry_for(exporter, detailed=args.detailed_metrics)
    address = args.listen or ("127.0.0.1" if cfg["version"] == 2 else "0.0.0.0")
    server, thread = start_http_server(cfg["port"], addr=address, registry=registry)
    logging.info("Exporter %s serving %s:%s/metrics, config=%s, groups=%d, collective=%s",
                 package_version(), address, server.server_port, args.configfile,
                 len(cfg["groups"]), cfg["collective"])
    try:
        asyncio.run(serve(exporter))
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        logging.info("HTTP server stopped")


if __name__ == "__main__":
    main()
