"""The local stack signs anybody in as an admin. Nothing of that may reach production.

``dev/local`` and ``e2e`` replace the key that sign-in tokens are checked against.
That is safe because neither is part of what we deploy, because production does not
accept what they sign, and because they refuse to run on a hosting platform.
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from api.auth.jwt import validate_token
from api.config import Settings
from dev.local import stack_app
from dev.local.accounts import identity
from dev.local.environment import read_env_file
from e2e.shared.auth import mint

REPO = Path(__file__).resolve().parents[4]

# What the production image is made of. A new source belongs here only once you have
# checked that it holds nothing of the local stack.
SHIPPED_IN_THE_IMAGE = {
    "src/backend/api/requirements.txt",
    "scripts/requirements.txt",
    "src/backend/api/",
    "scripts/",
    "alembic.ini",
    "src/backend/alembic/",
}
ONLY_LOCAL = re.compile(r"e2e\.local\.test|__local|stack_app|dev[./]local")
LOCAL_DATABASE = "postgresql://postgres:postgres@127.0.0.1:55432/jobscraper_e2e_abc"


def _image_sources() -> set[str]:
    dockerfile = (REPO / "src/backend/Dockerfile").read_text().replace("\\\n", " ")
    sources: set[str] = set()
    for words in re.findall(r"^\s*(?:COPY|ADD)\s+(.+)$", dockerfile, re.MULTILINE | re.IGNORECASE):
        paths = [word for word in words.split() if not word.startswith("--")]
        sources.update(paths[:-1])
    return sources


def test_the_image_is_made_of_known_sources():
    assert _image_sources() == SHIPPED_IN_THE_IMAGE


@pytest.mark.parametrize("folder", ["src/backend/api", "src/backend/alembic", "src/frontend/src", "api", "scripts"])
def test_no_shipped_file_mentions_the_local_stack(folder):
    mentions = [
        str(file.relative_to(REPO))
        for file in (REPO / folder).rglob("*")
        if file.suffix in {".py", ".ts", ".tsx", ".js", ".json", ".sh", ".sql"}
        and not {"tests", "__tests__", "node_modules"} & set(file.parts)
        and ONLY_LOCAL.search(file.read_text(errors="ignore"))
    ]
    assert mentions == []


_ASK_THE_SHIPPED_APP = """
import importlib.util
from fastapi.testclient import TestClient
from api.main import app

assert not [name for name in ("dev", "e2e") if importlib.util.find_spec(name)]
paths = app.openapi()["paths"]
assert "/health" in paths
assert not [path for path in paths if "/__local" in path]
answer = TestClient(app).get("/api/__local/token/admin")
assert answer.status_code == 404, answer.text
"""


def test_the_shipped_app_hands_out_no_local_token(tmp_path):
    """Laid out as in the image, where neither ``dev`` nor ``e2e`` can be imported."""
    for shipped in ("src/backend/api", "src/backend/alembic", "scripts", "alembic.ini"):
        (tmp_path / Path(shipped).name).symlink_to(REPO / shipped)
    answer = subprocess.run(
        [sys.executable, "-c", _ASK_THE_SHIPPED_APP],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "PYTHONPATH": str(tmp_path),
            "DATABASE_URL": "postgresql://nobody@127.0.0.1:9/nothing",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert answer.returncode == 0, answer.stderr


@pytest.mark.parametrize("key", ["production's own key", "the local key, if it ever got there"])
def test_production_rejects_a_local_token(key):
    local_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    auth0_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    trusted = auth0_key if key == "production's own key" else local_key
    admin = identity("admin")
    with patch.object(mint, "load_or_create_private_key", return_value=local_key):
        token = mint.mint_token({"sub": admin.subject, "email": admin.email})

    with patch("api.auth.jwt.settings") as settings, patch("api.auth.jwt._get_jwks_client") as jwks:
        settings.auth0_domain = "production.us.auth0.com"
        settings.auth0_audience = mint.AUDIENCE
        signing_key = SimpleNamespace(key=trusted.public_key())
        jwks.return_value.get_signing_key_from_jwt.return_value = signing_key
        with pytest.raises((pyjwt.InvalidSignatureError, pyjwt.InvalidIssuerError)):
            validate_token(token)


@pytest.mark.parametrize("name", ["RAILWAY_ENVIRONMENT", "VERCEL", "VERCEL_ENV"])
def test_the_local_stack_refuses_a_hosting_platform(name):
    with pytest.raises(stack_app.Refused, match=name):
        stack_app.check_hosting({"PATH": "/bin", name: "x"})


def _settings(**overrides) -> Settings:
    """Every credential empty, whatever this machine has in its environment."""
    empty = {
        name: None
        for name, field in Settings.model_fields.items()
        if field.default is None
    }
    values = empty | {"database_url": LOCAL_DATABASE} | stack_app.LOCAL_VALUES | overrides
    return Settings.model_construct(**values)


def test_the_local_stack_accepts_its_own_settings():
    stack_app.check_settings(_settings())


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://u:p@db.example.com:5432/jobscraper_e2e_abc",
        "postgresql://u:p@localhost:5432/jobscraper_e2e_abc?host=db.example.com",
        "postgresql://u:p@localhost:5432/jobscraper",
        "postgresql://u:p@localhost:5432/jobscraper_e2e_abc?dbname=jobscraper",
    ],
)
def test_the_local_stack_refuses_any_other_database(database_url):
    with pytest.raises(stack_app.Refused, match="database"):
        stack_app.check_settings(_settings(database_url=database_url))


@pytest.mark.parametrize(
    "setting",
    sorted(
        name
        for name in Settings.model_fields
        if name.endswith(("_key", "_token", "_secret")) or name == "workday_proxy_url"
    ),
)
def test_the_local_stack_refuses_every_credential(setting):
    with pytest.raises(stack_app.Refused, match=setting.upper()):
        stack_app.check_settings(_settings(**{setting: "a real one"}))


def test_the_allowed_values_are_the_ones_the_stack_starts_with():
    started_with = read_env_file(REPO / "dev/local/env.local-stack")
    assert {name: started_with[name.upper()] for name in stack_app.LOCAL_VALUES} == (
        stack_app.LOCAL_VALUES
    )


def test_only_the_heartbeat_schedules_are_kept():
    schedules = {("t", "heartbeat"): 1, ("t", "enqueue_ashby_fan_out"): 2, ("t", "new one"): 3}
    stack_app.keep_only(schedules, stack_app.KEPT_SCHEDULES)
    assert schedules == {("t", "heartbeat"): 1}
