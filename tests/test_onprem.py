import json
from contextlib import nullcontext

import pytest

from ci import onprem, release

A, B = ("sha256:" + letter * 64 for letter in ("a", "b"))


@pytest.mark.parametrize("requested,previous", [(A, ""), (B, A), ("latest", ""), (B, "bad")])
def test_runner_cannot_change_host_plan(requested, previous):
    with pytest.raises(ValueError):
        onprem.authorize(f"{requested}\n{previous}\nbuyer\nkey", B, "")


def test_matching_plan():
    assert onprem.authorize(f"{B}\n\nbuyer\nkey\n", B, "") == ("buyer", "key")


@pytest.mark.parametrize("failed", [False, True])
def test_rehearsal_only_retries_expected_outage(tmp_path, monkeypatch, failed):
    events = []
    monkeypatch.setattr(release, "locked", lambda operation: nullcontext(tmp_path / "state.json"))
    monkeypatch.setattr(release, "image_id", release.digest)
    monkeypatch.setattr(release, "compose", lambda *args: None)
    monkeypatch.setattr(onprem, "snapshot", lambda ref: ("container", "hash"))

    def activate(ref, stop_api=False):
        events.append(ref)
        if stop_api:
            if failed:
                raise RuntimeError("unrelated")
            raise release.InjectedOutage()

    monkeypatch.setattr(release, "activate", activate)
    if failed:
        with pytest.raises(RuntimeError, match="unrelated"):
            onprem.deploy(B, A, [])
        assert events == [A, B, A]
    else:
        onprem.deploy(B, A, [])
        assert events == [A, B, A, B]
    assert json.loads((tmp_path / "state.json").read_text())["current"] == (A if failed else B)


def test_no_fault_on_first_deploy(tmp_path):
    with pytest.raises(ValueError):
        release.switch(tmp_path / "state.json", A, stop_api=True)
