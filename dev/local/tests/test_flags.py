import pytest

from dev.local import environment, flags
from dev.local.checkout import Checkout
from dev.local.postgres import Failure


def test_switches_come_from_the_code_and_show_what_is_on_here():
    known = flags.known()
    # One of each side, and one that env.local-stack changes.
    assert known["CUSTOM_COMPANY_DISCOVERY_ENABLED"] is False
    assert known["VITE_ACCOUNT_PLAN_CARD_ENABLED"] is False
    assert known["CUSTOM_COMPANY_SOURCES_ENABLED"] is True


def test_a_switch_can_be_set_but_nothing_else_can(tmp_path):
    chosen = flags.chosen(["VITE_ACCOUNT_PLAN_CARD_ENABLED", "CUSTOM_COMPANY_SOURCES_ENABLED=false"])
    assert chosen == {"VITE_ACCOUNT_PLAN_CARD_ENABLED": "true", "CUSTOM_COMPANY_SOURCES_ENABLED": "false"}
    env = environment.stack(Checkout(tmp_path, 0), "node", flags=chosen)
    assert env["CUSTOM_COMPANY_SOURCES_ENABLED"] == "false"

    for refused in (
        "ANTHROPIC_API_KEY=x",
        "DATABASE_URL=elsewhere",
        "NO_SUCH_ENABLED",
        "CUSTOM_COMPANY_SOURCES_ENABLED=1",
        "DEV_RESET_ENABLED",
    ):
        with pytest.raises(Failure):
            flags.chosen([refused])
