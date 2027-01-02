"""The feature switches that live in the environment, read from the code that uses them."""

from __future__ import annotations

import re

from .checkout import REPO
from .environment import read_env_file
from .postgres import Failure

_FRONTEND = REPO / "src" / "frontend" / "src"
_SETTINGS = REPO / "src" / "backend" / "api" / "config.py"


def known() -> dict[str, bool]:
    """Every switch, and whether it is on in the local stack."""
    found = {
        name.upper(): default == "True"
        for name, default in re.findall(r"^    (\w+_enabled): bool = (True|False)", _SETTINGS.read_text(), re.M)
    }
    for file in _FRONTEND.rglob("*.ts*"):
        if "__tests__" not in file.parts:
            for name in re.findall(r"import\.meta\.env\??\.(VITE_\w+_ENABLED)\b", file.read_text()):
                found.setdefault(name, False)
    # `./local reset` covers it, and its panel cannot reach this backend.
    found.pop("DEV_RESET_ENABLED", None)
    ours = read_env_file(REPO / "dev" / "local" / "env.local-stack")
    return {name: ours[name] == "true" if name in ours else on for name, on in sorted(found.items())}


def chosen(wanted: list[str]) -> dict[str, str]:
    """``NAME`` or ``NAME=false``, as settings. Only switches: anything else, such as a
    key or the database, stays what env.local-stack and environment.py say."""
    settings = {}
    for one in wanted:
        name, _, value = one.partition("=")
        if name not in known() or value not in ("", "true", "false"):
            raise Failure(f"{one}: not a switch that can be true or false. They are listed by ./local flags")
        settings[name] = value or "true"
    return settings
