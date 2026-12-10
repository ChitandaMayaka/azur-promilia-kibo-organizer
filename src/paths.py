"""Unified path resolution for both source execution and PyInstaller portable builds.

Path design for green/portable distribution:
  - Read-only bundled resources (data/, assets/, config/ui_layout.yaml):
    checked next to the executable FIRST (so players/hotfixes can drop in an
    updated kibo_catalog.json without re-downloading the whole app), then fall
    back to PyInstaller's bundled _MEIPASS directory.
  - User-writable state (config/protected_rules.yaml, runs/):
    ALWAYS stored next to the executable (get_app_dir()), never inside _MEIPASS
    or %TEMP%, so deleting the folder cleanly uninstalls everything.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "KiboOrganizer"
APP_VERSION = "0.2.0"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen executable."""
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    """Return the user-facing application directory (writable, next to exe or repo root)."""
    env_override = os.environ.get("KIBO_APP_DIR", "").strip()
    if env_override:
        return Path(env_override).resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def get_bundle_dir() -> Path:
    """Return the directory containing bundled read-only assets (_MEIPASS when frozen)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resolve_asset(*parts: str) -> Path:
    """Resolve a resource path: prefer external app_dir override, fallback to bundle_dir."""
    ext = get_app_dir().joinpath(*parts)
    if ext.exists():
        return ext
    bundled = get_bundle_dir().joinpath(*parts)
    if bundled.exists():
        return bundled
    return ext


def get_config_dir() -> Path:
    return get_app_dir() / "config"


def get_runs_dir() -> Path:
    return get_app_dir() / "runs"


def get_catalog_path() -> Path:
    return resolve_asset("data", "kibo_catalog.json")


def get_default_rules_path() -> Path:
    return resolve_asset("data", "default_rules.yaml")


def get_user_rules_path() -> Path:
    return get_config_dir() / "protected_rules.yaml"


def get_ui_layout_path() -> Path:
    return resolve_asset("config", "ui_layout.yaml")


def get_templates_dir() -> Path:
    return resolve_asset("assets", "templates")


def get_ui_dir() -> Path:
    return resolve_asset("ui")


def get_pixel_icons_dir() -> Path:
    local = resolve_asset("assets", "pixel_icons")
    if local.is_dir():
        return local
    # Dev workspace fallback (when running inside parent AzurPromilia repo)
    parent_icons = get_app_dir().parent / "web" / "public" / "assets" / "ui" / "icon" / "petpixelicon"
    if parent_icons.is_dir():
        return parent_icons
    return local
