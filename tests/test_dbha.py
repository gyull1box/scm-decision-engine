import hashlib

import pytest

from dbha.run import validate


def sample():
    rows = [dict(channel=c, start=i, end=i + .1, ok=i != 1, key=str(i))
            for i in range(8) for c in ("write", "vip")]
    keys = {str(i): hashlib.md5(str(i).encode()).hexdigest() for i in range(8) if i != 1}
    return rows, keys


def test_recovery_and_success_gap_are_different():
    rows, keys = sample()
    result = validate(rows, 1, keys)
    assert result["acknowledged"] == 7
    assert result["stats"]["vip"] == dict(attempts=8, failures=1, recovery_s=1.1, max_gap_s=2)


@pytest.mark.parametrize("fault", ["missing", "extra", "damaged"])
def test_inconsistent_journal_fails(fault):
    rows, keys = sample()
    if fault == "missing":
        keys.pop("0")
    elif fault == "extra":
        keys["unknown"] = hashlib.md5(b"unknown").hexdigest()
    else:
        keys["0"] = "wrong"
    with pytest.raises(RuntimeError):
        validate(rows, 1, keys)


def test_uncertain_commit_is_reported_separately():
    rows, keys = sample()
    keys["1"] = hashlib.md5(b"1").hexdigest()
    assert validate(rows, 1, keys)["unknown_committed"] == 1


def test_flapping_recovery_fails():
    rows, keys = sample()
    rows[-1]["ok"] = False
    with pytest.raises(RuntimeError):
        validate(rows, 1, keys)
