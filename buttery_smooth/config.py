# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration: defaults, TOML loading and validation (spec §4.8).

Pure module: no hardware access. A file is either accepted as a whole or
rejected with a ConfigError; partial files fall back to defaults for any key
they leave out.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ACTIVATIONS = ("toggle", "hold", "both")
RATE_MIN, RATE_MAX = 60, 500
MAX_SPEED_LIMIT = 100_000  # px/s


class ConfigError(ValueError):
    """The config is invalid; the message says which key and why."""


@dataclass(frozen=True)
class AxisConfig:
    enabled: bool = True
    invert: bool = False
    dead_zone: float = 10.0
    range: float = 300.0
    max_speed: float = 15000.0  # px/s (spec §4.5)
    exponent: float = 3.0     # 0 = flat, 1 = linear, >1 = curved

    @property
    def limit(self) -> float:
        """The offset saturates at ±limit (spec §4.5)."""
        return self.dead_zone + self.range


@dataclass(frozen=True)
class Config:
    enabled: bool = True
    activation: str = "toggle"
    pass_through_with_ctrl: bool = False
    rate_hz: int = 120
    sensitivity: float = 1.0
    move_threshold: float = 15.0
    axis_snap: bool = False
    link_axes: bool = True
    devices: tuple[str, ...] = ()
    vertical: AxisConfig = field(default_factory=AxisConfig)
    horizontal: AxisConfig = field(default_factory=AxisConfig)

    @property
    def effective_vertical(self) -> AxisConfig:
        return self.vertical

    @property
    def effective_horizontal(self) -> AxisConfig:
        """With link_axes, [vertical] applies to both axes (spec §4.5)."""
        return self.vertical if self.link_axes else self.horizontal


# ---- validation helpers -------------------------------------------------

def _bool(table: dict, key: str, where: str, default: bool) -> bool:
    if key not in table:
        return default
    value = table[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{where}{key}: expected true or false, got {value!r}")
    return value


def _number(table: dict, key: str, where: str, default: float,
            lo: float, hi: float, lo_open: bool = False) -> float:
    if key not in table:
        return default
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}{key}: expected a number, got {value!r}")
    too_low = value <= lo if lo_open else value < lo
    if too_low or value > hi:
        low = f"> {lo}" if lo_open else f">= {lo}"
        raise ConfigError(f"{where}{key}: must be {low} and <= {hi}, got {value!r}")
    return float(value)


def _check_keys(table: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"{where or 'top level'}: unknown key(s): {', '.join(unknown)}")


_AXIS_KEYS = {"enabled", "invert", "dead_zone", "range", "max_speed", "exponent"}
_TOP_KEYS = {
    "enabled", "activation", "pass_through_with_ctrl", "rate_hz", "sensitivity",
    "move_threshold", "axis_snap", "link_axes", "devices", "vertical", "horizontal",
}


def _parse_axis(table: object, name: str) -> AxisConfig:
    where = f"[{name}] "
    if not isinstance(table, dict):
        raise ConfigError(f"{name}: expected a table")
    _check_keys(table, _AXIS_KEYS, f"[{name}]")
    d = AxisConfig()
    return AxisConfig(
        enabled=_bool(table, "enabled", where, d.enabled),
        invert=_bool(table, "invert", where, d.invert),
        dead_zone=_number(table, "dead_zone", where, d.dead_zone, 0, 10_000),
        range=_number(table, "range", where, d.range, 0, 100_000, lo_open=True),
        max_speed=_number(table, "max_speed", where, d.max_speed, 0, MAX_SPEED_LIMIT),
        exponent=_number(table, "exponent", where, d.exponent, 0, 10),
    )


def parse(data: dict) -> tuple[Config, list[str]]:
    """Validate a parsed TOML document. Returns (config, warnings)."""
    _check_keys(data, _TOP_KEYS, "")
    d = Config()
    warnings: list[str] = []

    activation = data.get("activation", d.activation)
    if activation not in ACTIVATIONS:
        raise ConfigError(f"activation: must be one of {', '.join(ACTIVATIONS)}, got {activation!r}")

    rate = data.get("rate_hz", d.rate_hz)
    if isinstance(rate, bool) or not isinstance(rate, int) or not RATE_MIN <= rate <= RATE_MAX:
        raise ConfigError(f"rate_hz: must be a whole number from {RATE_MIN} to {RATE_MAX}, got {rate!r}")

    devices = data.get("devices", list(d.devices))
    if not isinstance(devices, list) or not all(isinstance(x, str) and x for x in devices):
        raise ConfigError(f"devices: expected a list of non-empty strings, got {devices!r}")

    ctrl = _bool(data, "pass_through_with_ctrl", "", d.pass_through_with_ctrl)
    if ctrl:
        warnings.append("pass_through_with_ctrl is not implemented yet (spec §11); ignoring it")

    cfg = Config(
        enabled=_bool(data, "enabled", "", d.enabled),
        activation=activation,
        pass_through_with_ctrl=ctrl,
        rate_hz=rate,
        sensitivity=_number(data, "sensitivity", "", d.sensitivity, 0, 100, lo_open=True),
        move_threshold=_number(data, "move_threshold", "", d.move_threshold, 0, 10_000),
        axis_snap=_bool(data, "axis_snap", "", d.axis_snap),
        link_axes=_bool(data, "link_axes", "", d.link_axes),
        devices=tuple(devices),
        vertical=_parse_axis(data.get("vertical", {}), "vertical"),
        horizontal=_parse_axis(data.get("horizontal", {}), "horizontal"),
    )
    if cfg.link_axes and cfg.horizontal != cfg.vertical:
        warnings.append("link_axes = true, so [horizontal] is ignored and [vertical] applies to both axes")
    return cfg, warnings


def loads(text: str) -> tuple[Config, list[str]]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"TOML syntax error: {e}") from None
    return parse(data)


def load(path: str | Path) -> tuple[Config, list[str]]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror}") from None
    return loads(text)

