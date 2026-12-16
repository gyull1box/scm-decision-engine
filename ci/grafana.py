"""Browser acceptance test on a fresh CI runner, against the actual Grafana datasource."""
import os
from pathlib import Path
import sys
import time

from playwright.sync_api import sync_playwright, expect


def capture(phase):
    base = "http://127.0.0.1:" + os.getenv("GRAFANA_PORT", "53000")
    folder = Path("reports/grafana")
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1340}, timezone_id="Asia/Seoul")
        try:
            dashboard = page.request.get(base + "/api/dashboards/uid/scm").json()["dashboard"]
            panels = [p for p in dashboard["panels"] if p["type"] != "text"]
            assert len(panels) == 18
            endpoint = base + "/api/datasources/proxy/uid/pulse/api/v1/query"
            deadline = time.monotonic() + 150
            while True:
                pending = []
                for panel in panels:
                    response = page.request.get(endpoint, params={"query": panel["targets"][0]["expr"]})
                    assert response.ok, (panel["title"], response.status)
                    values = [float(r["value"][1]) for r in response.json()["data"]["result"]]
                    if panel["id"] in (1, 2, 3, 4):
                        expected = 0 if phase == "outage" and panel["id"] in (2, 3) else 1
                        if values != [expected]:
                            pending.append((panel["title"], values))
                    if phase != "outage" and not values and panel["id"] != 17:
                        pending.append((panel["title"], "no samples"))
                    if phase == "outage" and panel["id"] in (9, 10, 11, 12, 16, 18):
                        assert not values, "stale DB samples"
                    if panel["id"] in (13, 14, 15):
                        assert len(values) == 3, "simulation unavailable"
                if not pending:
                    break
                if time.monotonic() > deadline:
                    raise AssertionError(pending)
                time.sleep(5)
            page.goto(base + "/d/scm/stockpulse?kiosk&from=now-5m&to=now", wait_until="domcontentloaded")
            expect(page.get_by_text("① 장애 확인")).to_be_visible(timeout=60000)
            expect(page.get_by_text("UP", exact=True)).to_have_count(2 if phase == "outage" else 4, timeout=45000)
            expect(page.get_by_text("DOWN", exact=True)).to_have_count(2 if phase == "outage" else 0)
            expect(page.get_by_text("96.43%", exact=True).first).to_be_visible(timeout=30000)
            print(phase, "Grafana dashboard verified", len(panels), "queries")
        finally:
            page.screenshot(path=folder / (phase + ".png"), full_page=True)
            browser.close()


if __name__ == "__main__":
    capture(sys.argv[1])
