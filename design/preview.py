"""Preview a v1 or v2 configuration offline."""
import argparse
from pathlib import Path
import sys
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lenovo_exporter.config import Loader, resolve


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=argparse.FileType("r", encoding="utf-8"))
    args = parser.parse_args()
    try:
        print(yaml.safe_dump(resolve(yaml.load(args.config, Loader=Loader)), sort_keys=False))
    except (ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
