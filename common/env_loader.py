"""Minimal zero-dependency .env loader for local AgentVerse processes.

Explicit process environment variables always take precedence (uses setdefault).
"""

from __future__ import annotations

import os
from typing import Optional

DEFAULT_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_dotenv_if_present(base_dir: Optional[str] = None, filename: str = ".env") -> bool:
    """Loads KEY=VALUE entries from <base_dir>/<filename> into os.environ if present."""
    root = base_dir if base_dir is not None else DEFAULT_BASE_DIR
    env_path = os.path.join(root, filename)
    if not os.path.isfile(env_path):
        return False

    try:
        with open(env_path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if not key:
                    continue
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                os.environ.setdefault(key, value)
        return True
    except OSError:
        return False
