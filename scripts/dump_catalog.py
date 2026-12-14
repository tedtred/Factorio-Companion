"""Dump the running game's full prototype catalog to a JSON fixture.

The dump is exactly what the planner sees: every recipe, machine, item,
fluid, placeable entity and resource of whatever mods are loaded, plus the
mod list. Planner tests can then run against that mod set offline, with no
Factorio process.

Start the game or a dedicated server with the companion mod and RCON
enabled, then run:

    python scripts/dump_catalog.py --output tests/fixtures/catalogs/my-pack.json

Connection settings come from the same environment variables the service
uses (FACTORIO_RCON_HOST, FACTORIO_RCON_PORT, FACTORIO_RCON_PASSWORD,
FC_BRIDGE_SECRET) and can be overridden on the command line.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import FactorioBridge
from factorio_companion.config import Settings
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.pack_report import pack_report
from factorio_companion.rcon import RconClient


def main() -> int:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host", default=settings.rcon_host)
    parser.add_argument("--port", type=int, default=settings.rcon_port)
    parser.add_argument("--password", default=settings.rcon_password)
    parser.add_argument("--secret", default=settings.bridge_secret)
    parser.add_argument("--force", default="player")
    parser.add_argument(
        "--unlock-all",
        action="store_true",
        help="mark every recipe and entity as unlocked in the dump, to test "
        "the whole pack and not only what the force has researched",
    )
    args = parser.parse_args()

    bridge = FactorioBridge(
        RconClient(args.host, args.port, args.password, timeout=30),
        secret=args.secret,
    )
    catalog = bridge.prototype_catalog(args.force, page_size=200)
    if args.unlock_all:
        for recipe in catalog["recipes"]:
            recipe["enabled"] = True
        for group in ("machines", "items", "entities"):
            for value in catalog[group]:
                value["available"] = True
    catalog["source"] = {
        "kind": "live-dump",
        "force": args.force,
        "unlock_all": bool(args.unlock_all),
        "mods": bridge.active_mods(),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(catalog, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    report = pack_report(PrototypeCatalog.from_dict(catalog))
    print(f"wrote {args.output}")
    print(report.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
