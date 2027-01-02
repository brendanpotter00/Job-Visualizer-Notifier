from pathlib import Path

from dev.local import environment
from dev.local.checkout import Checkout

COPY = Checkout(Path("/repos/one"), 3)


def test_nothing_of_the_calling_shell_gets_through(monkeypatch):
    for name in ("STRIPE_SECRET_KEY", "PERPLEXITY_API_KEY", "VITE_POSTHOG_TOKEN", "BRAND_NEW_KEY"):
        monkeypatch.setenv(name, "from the shell")
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod.example.com/jobs")
    monkeypatch.setenv("RESEND_API_KEY", "from the shell")

    env = environment.stack(COPY)

    assert "from the shell" not in env.values()
    assert env["DATABASE_URL"] == environment.database_url(COPY.database())


def test_everything_points_at_this_checkout():
    env = environment.stack(COPY)
    ports = COPY.ports()
    assert env["PUBLIC_SITE_URL"] == f"http://127.0.0.1:{ports.frontend}"
    assert env["LOCAL_BACKEND_URL"] == f"http://127.0.0.1:{ports.backend}"
    assert env["E2E_EXPECTED_DB"] == COPY.database()


def test_an_unpacked_copy_of_the_code_comes_before_this_one():
    path = environment.python(Path("/unpacked/main"), "db")["PYTHONPATH"].split(":")
    assert path[:2] == ["/unpacked/main/src/backend", "/unpacked/main"]


def test_env_files_allow_comments_and_empty_values(tmp_path):
    file = tmp_path / "env"
    file.write_text("# a comment\n\nA=1\nB=\nC=x=y\n")
    assert environment.read_env_file(file) == {"A": "1", "B": "", "C": "x=y"}
