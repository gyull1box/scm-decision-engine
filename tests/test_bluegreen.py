from unittest.mock import Mock, call

import pytest

from ci import bluegreen as bg, onprem, release


def test_host_must_authorize_mode():
    digest = "sha256:" + "a" * 64
    payload = digest + "\n\nbuyer\nkey"
    with pytest.raises(ValueError):
        onprem.authorize(payload, digest, "", True)
    with pytest.raises(ValueError):
        onprem.authorize("blue-green/" + payload, digest, "")
    assert onprem.authorize("blue-green/" + payload, digest, "", True) == ("buyer", "key")


def test_only_retry_reads_and_forward_websocket():
    conf = bg.config("green", "blue")
    assert "server blue-api:8000 backup;" in conf
    assert "GET|HEAD" in conf and "Upgrade $http_upgrade" in conf
    assert conf.count("proxy_next_upstream off;") == 2
    assert "green" not in bg.config("blue")
    with pytest.raises(ValueError):
        bg.config("blue", "blue")


@pytest.mark.parametrize("failure", [RuntimeError, release.InjectedOutage])
def test_rollback_without_masking_failure(failure):
    stack = Mock()
    stack.observe.side_effect = failure
    with pytest.raises(failure):
        bg.promote(stack, "blue", "green")
    assert stack.route.call_args_list == [call("green", "blue"), call("blue")]


def test_bad_reload_restores_old_route():
    stack = Mock()
    stack.route.side_effect = [RuntimeError, None]
    with pytest.raises(RuntimeError):
        bg.promote(stack, "green", "blue")
    stack.route.assert_called_with("green")
    stack.observe.assert_not_called()


def test_traffic_metrics_count_failed_and_retried_requests():
    rows = [dict(start=i/10, end=i/10 + .01, ok=i != 1, upstream="a,b" if i == 2 else "a")
            for i in range(3)]
    metrics = bg.summarize(rows)
    assert metrics["failures"] == metrics["retries"] == 1
    assert metrics["max_success_gap_ms"] == 200
    with pytest.raises(RuntimeError):
        bg.summarize([])
