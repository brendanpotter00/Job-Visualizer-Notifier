from pathlib import Path

import pytest

from dev.local import checkout
from dev.local.checkout import SECTIONS, Checkout, Registry

ONE, TWO = Path("/repos/one"), Path("/repos/two")


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(checkout, "CACHE", tmp_path)


@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path / "slots.json")


def _all_ports(copy: Checkout) -> list[int]:
    pairs = [copy.ports(), *(copy.ports(section) for section in SECTIONS)]
    return [port for pair in pairs for port in (pair.frontend, pair.backend)]


def test_a_checkout_keeps_its_slot(registry):
    first = registry.checkout(ONE)
    registry.checkout(TWO)
    assert registry.checkout(ONE) == first


def test_two_checkouts_share_no_port_and_no_database(registry):
    one, two = registry.checkout(ONE), registry.checkout(TWO)
    ports = _all_ports(one) + _all_ports(two)
    assert len(set(ports)) == len(ports)
    assert one.database() != two.database()


def test_every_section_has_a_database_the_e2e_guards_accept(registry):
    copy = registry.checkout(ONE)
    names = [copy.database(), copy.tests_database, *map(copy.database, SECTIONS)]
    assert len(set(names)) == len(names)
    assert all(name.startswith("jobscraper_e2e_") and name.isidentifier() for name in names)


def test_a_slot_is_given_out_again_once_its_checkout_is_gone(registry):
    gone = registry.checkout(ONE)
    with registry.edit() as records:
        del records[gone.key]
    assert registry.checkout(TWO).slot == gone.slot


def test_moving_skips_slots_that_are_taken_or_busy(registry):
    one = registry.checkout(ONE)
    two = registry.checkout(TWO)
    busy = Checkout(ONE, two.slot + 1).ports().backend
    moved = registry.move(one, is_free=lambda port: port != busy)
    assert moved.slot == two.slot + 2
    assert registry.checkout(ONE) == moved


def test_a_failed_edit_changes_nothing(registry):
    registry.checkout(ONE)
    before = registry.read()
    with pytest.raises(RuntimeError), registry.edit() as records:
        records.clear()
        raise RuntimeError
    assert registry.read() == before


def test_an_unknown_section_is_an_error(registry):
    with pytest.raises(ValueError, match="unknown section"):
        registry.checkout(ONE).ports("nope")
