# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line for the Phase 1 prototype: sudo python3 -m buttery_smooth --help"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .config import Config, ConfigError, load
from .devices import matches

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "default.toml"


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python3 -m buttery_smooth",
        description="Buttery-Smooth service prototype: middle-click autoscroll.",
    )
    p.add_argument("--config", type=Path, default=None,
                   help=f"TOML config file (default: {DEFAULT_CONFIG}); reloaded on SIGHUP")
    p.add_argument("--device", metavar="NAME|PATH|VVVV:PPPP",
                   help="only use this mouse (overrides the config's devices list)")
    p.add_argument("--timeout", type=float, metavar="SECONDS",
                   help="exit automatically after this many seconds")
    p.add_argument("--dry-run", action="store_true",
                   help="read and log events and velocities; never grab or emit anything")
    p.add_argument("--passthrough", action="store_true",
                   help="grab the mouse and forward every event untouched (no autoscroll); "
                        "for checking that the virtual mouse feels identical")
    p.add_argument("--wheel", action="store_true",
                   help="always use the wheel fallback, even if the GNOME Shell extension "
                        "is connected; for comparing the two outputs")
    p.add_argument("--list-devices", action="store_true",
                   help="list the mice udev knows about, and which would be used; no sudo needed")
    p.add_argument("-v", "--verbose", action="count", default=0,
                   help="-v: log offset and velocity while scrolling (~10 lines/s); "
                        "-vv: also log every input event")
    args = p.parse_args(argv)
    if args.timeout is not None and args.timeout <= 0:
        p.error("--timeout must be a positive number of seconds")
    return args


def load_config(path: Path | None) -> tuple[Config, Path | None]:
    if path is None:
        if not DEFAULT_CONFIG.exists():
            logging.warning("no config file; using built-in defaults")
            return Config(), None
        path = DEFAULT_CONFIG
    cfg, warnings = load(path)
    for w in warnings:
        logging.warning("config: %s", w)
    logging.info("config: %s", path)
    return cfg, path


def list_devices(cfg: Config, device_override: str | None) -> int:
    import pyudev
    from .devices import scan
    selectors = [device_override] if device_override else list(cfg.devices)
    infos = scan(pyudev.Context())
    if not infos:
        print("No input devices tagged as mice (ID_INPUT_MOUSE=1).")
        return 1
    for info in infos:
        if info.skip_reason:
            status = f"skip: {info.skip_reason}"
        elif not matches(selectors, info):
            status = "skip: not selected by --device/devices"
        else:
            status = "USE"
        print(f"{status:<48} {info.describe()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Under systemd the journal timestamps every line itself.
    under_journal = bool(os.environ.get("JOURNAL_STREAM"))
    logging.basicConfig(
        level=logging.DEBUG if args.verbose >= 2 else logging.INFO,
        format=("%(levelname)-7s %(message)s" if under_journal
                else "%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s"),
        datefmt="%H:%M:%S",
    )
    try:
        cfg, path = load_config(args.config)
    except ConfigError as e:
        logging.error("config: %s", e)
        return 2

    if args.list_devices:
        return list_devices(cfg, args.device)

    from .service import Service
    try:
        service = Service(cfg, path, args.device, args.dry_run, args.timeout,
                          passthrough=args.passthrough, verbose=args.verbose,
                          wheel_only=args.wheel)
        return service.run()
    except PermissionError as e:
        logging.error("%s: permission denied; run with sudo", e.filename or e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
