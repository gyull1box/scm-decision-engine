import pytest

from ci.gate import check_tests, validate


def reports():
    def model(error):
        return dict(wmape=error, pinball=dict.fromkeys(("0.1", "0.5", "0.9"), error))
    annual = dict(status="ok", rows=784, paired=784, methods={"lightgbm": 784},
                  lightgbm=model(0.08), seasonal_naive=model(0.22))
    cqr = dict(status="ok", rows=784, fallback_rows=0, after=dict(paired_rows=784, interval_coverage=0.8))
    policy = {k: dict(otd=0.95, total=100, holds=0, fallbacks=0) for k in ("before", "after", "periodic")}
    return annual, cqr, dict(policy, status="ok", paths=81)


def test_pass():
    assert validate(*reports())["coverage"] == 0.8


@pytest.mark.parametrize("idx,keys,value", [
    (0, "paired", 783), (0, "lightgbm wmape", 0.23), (0, "lightgbm wmape", float("nan")),
    (0, "lightgbm pinball 0.9", 1), (1, "fallback_rows", 1), (1, "after interval_coverage", 0.95),
    (2, "after total", 101), (2, "after otd", 0.9), (2, "after holds", 1), (2, "paths", 80)])
def test_block(idx, keys, value):
    data = reports()
    node = data[idx]
    *path, key = keys.split()
    for step in path:
        node = node[step]
    node[key] = value
    with pytest.raises(ValueError):
        validate(*data)


@pytest.mark.parametrize("case", ["", "<testcase><skipped/></testcase>", "<testcase><error/></testcase>"])
def test_missing_test_evidence(tmp_path, case):
    xml = tmp_path / "report.xml"
    xml.write_text("<testsuite>" + case + "</testsuite>")
    with pytest.raises(ValueError):
        check_tests(xml)
