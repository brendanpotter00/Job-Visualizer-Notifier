from dev.local import accounts


def test_the_last_new_account_can_sign_in_again(tmp_path):
    last = tmp_path / "last-new-account"
    assert accounts.sign_in("again", last) is None
    first = accounts.sign_in("new", last)
    assert accounts.sign_in("user", last) == accounts.identity("user")
    assert accounts.sign_in("again", last) == first
    second = accounts.sign_in("new", last)
    assert second != first
    assert accounts.sign_in("again", last) == second
