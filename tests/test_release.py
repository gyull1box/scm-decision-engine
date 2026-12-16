import json

import pytest

from ci import release


A, B = ("sha256:" + letter * 64 for letter in ("a", "b"))


@pytest.mark.parametrize("ref", [None, "", "latest", "sha256:abc", A + " ", "elsewhere@" + A])
def test_reject_non_digest(ref):
    with pytest.raises(ValueError):
        release.digest(ref)


@pytest.fixture
def desk(monkeypatch, tmp_path):
    actions = []
    monkeypatch.setattr(release, "compose", lambda ref, *args: actions.append((args[0], ref)))
    monkeypatch.setattr(release, "image_id", release.digest)
    monkeypatch.setattr(release, "activate", lambda ref: actions.append(("start", ref)))
    return tmp_path / "state.json", actions


def test_rollback_offline_and_idempotent(desk):
    path, actions = desk
    with pytest.raises(ValueError):
        release.switch(path)
    release.switch(path, A)
    release.switch(path, B)
    release.switch(path, B)
    actions.clear()
    assert release.switch(path) == {"current": A, "previous": B}
    assert actions == [("start", A)]


def test_pull_failure_does_not_touch_running_services(desk, monkeypatch):
    path, actions = desk
    release.switch(path, A)
    actions.clear()
    def offline(*args):
        raise ConnectionError
    monkeypatch.setattr(release, "compose", offline)
    with pytest.raises(ConnectionError):
        release.switch(path, B)
    assert not actions
    assert json.loads(path.read_text())["current"] == A


def test_automatically_recover_and_return_failure(desk, monkeypatch):
    path, actions = desk
    release.switch(path, A)
    actions.clear()
    def start(ref):
        actions.append(("start", ref))
        if ref == B:
            raise RuntimeError("unhealthy")
    monkeypatch.setattr(release, "activate", start)
    with pytest.raises(RuntimeError, match="unhealthy"):
        release.switch(path, B)
    assert actions == [("pull", B), ("start", B), ("start", A)]
    assert json.loads(path.read_text()) == {"current": A, "previous": None}


def test_wrong_image_blocks_smoke_tests(monkeypatch):
    monkeypatch.setattr(release, "image_id", lambda ref: A)
    monkeypatch.setattr(release, "compose", lambda *args, **kwargs: "container")
    monkeypatch.setattr(release, "run", lambda *args, **kwargs: B + " healthy")
    with pytest.raises(RuntimeError, match="identity"):
        release.activate(A)
