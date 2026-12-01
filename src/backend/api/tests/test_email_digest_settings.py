"""Email digest settings (PLAN §2): env names, defaults, and the D7 gate.

``extra="ignore"`` drops an env var whose name is wrong without a word, so the
names are pinned here by setting each one and reading it back.
"""

from __future__ import annotations

import pytest

from api.config import Settings

_ENV_NAMES = (
    "EMAIL_DIGEST_ENABLED",
    "EMAIL_DIGEST_TEST_RECIPIENTS",
    "RESEND_API_KEY",
    "RESEND_WEBHOOK_SECRET",
    "EMAIL_FROM",
    "EMAIL_LINK_SECRET",
    "EMAIL_DIGEST_MIN_CONFIDENCE",
    "EMAIL_DIGEST_MIN_JOBS",
    "EMAIL_DIGEST_MAX_JOBS",
    "EMAIL_DIGEST_MAX_SENDS_PER_RUN",
    "PUBLIC_SITE_URL",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_defaults_keep_the_digest_off_and_unconfigured(clean_env):
    s = Settings(_env_file=None)
    assert s.email_digest_enabled is False
    assert s.email_digest_test_recipients == ""
    assert s.email_digest_test_recipient_set == frozenset()
    assert s.resend_api_key is None
    assert s.resend_webhook_secret is None
    assert s.email_link_secret is None
    assert s.email_from == "onesecondswe <jobs@onesecondswe.dev>"
    assert s.email_digest_min_confidence == 0.9
    assert s.email_digest_min_jobs == 2
    assert s.email_digest_max_jobs == 10
    assert s.email_digest_max_sends_per_run == 90
    assert s.public_site_url == "https://onesecondswe.dev"
    assert s.email_sending_configured is False
    assert s.email_webhook_configured is False


def test_every_setting_is_read_from_its_env_var(clean_env):
    values = {
        "EMAIL_DIGEST_ENABLED": "true",
        "EMAIL_DIGEST_TEST_RECIPIENTS": "a@example.com",
        "RESEND_API_KEY": "re_test_key",
        "RESEND_WEBHOOK_SECRET": "whsec_test",
        "EMAIL_FROM": "Jobs <no-reply@example.com>",
        "EMAIL_LINK_SECRET": "link-secret",
        "EMAIL_DIGEST_MIN_CONFIDENCE": "0.75",
        "EMAIL_DIGEST_MIN_JOBS": "3",
        "EMAIL_DIGEST_MAX_JOBS": "12",
        "EMAIL_DIGEST_MAX_SENDS_PER_RUN": "40",
        "PUBLIC_SITE_URL": "https://staging.example.com",
    }
    for name, value in values.items():
        clean_env.setenv(name, value)
    s = Settings(_env_file=None)
    assert s.email_digest_enabled is True
    assert s.email_digest_test_recipients == "a@example.com"
    assert s.resend_api_key == "re_test_key"
    assert s.resend_webhook_secret == "whsec_test"
    assert s.email_from == "Jobs <no-reply@example.com>"
    assert s.email_link_secret == "link-secret"
    assert s.email_digest_min_confidence == 0.75
    assert s.email_digest_min_jobs == 3
    assert s.email_digest_max_jobs == 12
    assert s.email_digest_max_sends_per_run == 40
    assert s.public_site_url == "https://staging.example.com"


def test_test_recipients_are_trimmed_lower_cased_and_blank_entries_dropped(clean_env):
    clean_env.setenv("EMAIL_DIGEST_TEST_RECIPIENTS", " Owner@Example.com, ,second@example.com,")
    s = Settings(_env_file=None)
    assert s.email_digest_test_recipient_set == frozenset(
        {"owner@example.com", "second@example.com"}
    )


def test_flag_off_with_no_test_recipients_reaches_nobody(clean_env):
    s = Settings(_env_file=None)
    assert s.email_digest_may_send_to("anyone@example.com") is False


def test_flag_off_reaches_only_the_test_recipients(clean_env):
    clean_env.setenv("EMAIL_DIGEST_TEST_RECIPIENTS", "owner@example.com")
    s = Settings(_env_file=None)
    assert s.email_digest_may_send_to("owner@example.com") is True
    assert s.email_digest_may_send_to(" OWNER@example.com ") is True
    assert s.email_digest_may_send_to("someone-else@example.com") is False


def test_flag_on_reaches_everyone(clean_env):
    clean_env.setenv("EMAIL_DIGEST_ENABLED", "true")
    clean_env.setenv("EMAIL_DIGEST_TEST_RECIPIENTS", "owner@example.com")
    s = Settings(_env_file=None)
    assert s.email_digest_may_send_to("someone-else@example.com") is True


@pytest.mark.parametrize(
    ("api_key", "link_secret", "configured"),
    [
        ("re_test_key", "link-secret", True),
        ("re_test_key", None, False),
        (None, "link-secret", False),
    ],
)
def test_sending_needs_both_the_resend_key_and_the_link_secret(
    clean_env, api_key, link_secret, configured
):
    s = Settings(_env_file=None, resend_api_key=api_key, email_link_secret=link_secret)
    assert s.email_sending_configured is configured


def test_webhook_is_configured_by_its_secret(clean_env):
    assert Settings(_env_file=None, resend_webhook_secret="whsec_test").email_webhook_configured


def test_public_site_url_trailing_slash_is_stripped(clean_env):
    clean_env.setenv("PUBLIC_SITE_URL", "https://onesecondswe.dev/")
    assert Settings(_env_file=None).public_site_url == "https://onesecondswe.dev"


@pytest.mark.parametrize(
    "overrides",
    [
        {"email_digest_min_confidence": 1.5},
        {"email_digest_min_confidence": -0.1},
        {"email_digest_min_jobs": 0},
        {"email_digest_max_jobs": 0},
        {"email_digest_max_sends_per_run": -1},
    ],
)
def test_out_of_range_values_are_refused(clean_env, overrides):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **overrides)


def test_zero_max_sends_is_a_kill_switch_not_an_error(clean_env):
    assert Settings(_env_file=None, email_digest_max_sends_per_run=0).email_digest_max_sends_per_run == 0
