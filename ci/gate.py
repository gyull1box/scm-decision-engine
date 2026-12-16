"""Fail closed on missing evidence, skipped tests and model or policy regressions."""
import json
import math
import sys
from pathlib import Path
from xml.etree import ElementTree


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(value):
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
            "expected a finite nonnegative metric")
    return value


def check_tests(path):
    tests = ElementTree.parse(path).findall(".//testcase")
    require(tests and not any(t.find(tag) is not None for t in tests
                              for tag in ("skipped", "error", "failure")), "empty or incomplete pytest run")
    return len(tests)


def validate(annual, cqr, policy):
    for report in (annual, cqr, policy):
        require(report["status"] == "ok", "report is not ready")
    require(annual["paired"] == annual["rows"] == cqr["rows"] == cqr["after"]["paired_rows"] == 784,
            "expected 28 origins and 28 horizons")
    require(annual["methods"] == {"lightgbm": 784} and cqr["fallback_rows"] == 0,
            "fallback in acceptance window")
    model, base = annual["lightgbm"], annual["seasonal_naive"]
    require(number(model["wmape"]) < number(base["wmape"]), "WMAPE regression")
    for level in ("0.1", "0.5", "0.9"):
        require(number(model["pinball"][level]) <= number(base["pinball"][level]),
                "pinball regression at " + level)
    coverage = number(cqr["after"]["interval_coverage"])
    require(0.70 <= coverage <= 0.90, "CQR coverage outside 70-90%")
    require(policy["paths"] == 81, "incomplete lead time paths")
    after, periodic = policy["after"], policy["periodic"]
    require(number(after["total"]) <= number(periodic["total"]), "cost regression")
    require(number(periodic["otd"]) <= number(after["otd"]) <= 1, "OTD regression")
    require(all(number(policy[k][m]) == 0 for k in ("before", "after", "periodic")
                for m in ("holds", "fallbacks")), "unresolved simulation")
    return dict(wmape=model["wmape"], coverage=coverage, otd=after["otd"], cost=after["total"])


def main(root):
    def read(path):
        return json.loads((root / path).read_text(encoding="utf-8"))
    count = check_tests(root / "pytest.xml")
    for name in ("annual", "cqr"):
        require(read(name + "/tracking.json")["status"] == "verified", "unverified MLflow export")
    result = validate(read("annual/metrics.json"), read("cqr/metrics.json"),
                      read("replenishment/summary.json"))
    print(json.dumps(dict(tests=count, **result), indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
