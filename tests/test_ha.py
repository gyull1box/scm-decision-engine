import pytest

from ci.bluegreen import config, publish_route
from ha.cluster import render
from ha.drill import PATHS, summarize


def test_export_and_resolve_slots(tmp_path):
    directory = tmp_path / "ha"
    publish_route(config("blue"), directory)
    publish_route(config("green", "blue"), directory)
    text = render((directory / "default.conf").read_text(), lambda name: {
        "blue-api": "10.0.0.2", "blue-ui": "10.0.0.3",
        "green-api": "10.0.0.4", "green-ui": "10.0.0.5"}[name])
    assert text.count("X-HA-Node @NODE") == 2
    assert "server 10.0.0.4:8000;" in text and "server 10.0.0.3:8501 backup;" in text
    assert text.count("proxy_next_upstream off;") == 2
    assert not (directory / "next.tmp").exists()


def test_missing_config_rejected():
    with pytest.raises(ValueError):
        render("")


def samples():
    return [dict(port=p, start=i, end=i + .1, ok=i != 2, node="edge-11" if i < 3 else "edge-12")
            for i in range(9) for p in PATHS]


def test_measure_from_fault_and_distinguish_success_gap():
    result = summarize(samples(), "edge-11", 2)
    assert result[8000] == dict(requests=9, failures=1, recovery_s=1.1, max_success_gap_s=2)


@pytest.mark.parametrize("index", [0, -1])
def test_require_healthy_baseline_and_stable_takeover(index):
    rows = samples()
    rows[index]["ok"] = False
    with pytest.raises(RuntimeError):
        summarize(rows, "edge-11", 2)
