"""Exercise only the isolated Streamlit practice desk on a fresh CI stack."""
import os
from pathlib import Path
import re

from playwright.sync_api import expect, sync_playwright


def run():
    folder = Path("reports/workshop")
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 1050}, locale="ko-KR")
        page.set_default_timeout(30000)

        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        try:
            page.goto(f"http://127.0.0.1:{os.environ['UI_PORT']}/", wait_until="domcontentloaded")
            expect(page.get_by_role("checkbox", name="발주 체험 모드")).to_be_checked(timeout=45000)
            expect(button("승인 체험하기")).to_be_visible(timeout=30000)
            page.screenshot(path=folder / "start.png")
            for i, (action, qty, cost) in enumerate([
                ("승인", 312, "156,000"), ("수정", 156, "78,000"), ("반려", 0, "0")
            ]):
                if i:
                    page.get_by_role("button", name=re.compile("^다음 사례")).click()
                if action == "수정":
                    quantity = page.get_by_role("spinbutton", name="수정 수량 (EA)")
                    expect(quantity).to_have_value("156", timeout=15000)
                button(action + " 체험하기").click()
                result = f"{action} 체험 완료 · {qty} EA · {cost}원"
                expect(page.get_by_text(result, exact=True)).to_be_visible(timeout=15000)
                print(result)
            expect(page.get_by_text("세 사례를 모두 검토했습니다.", exact=False)).to_be_visible()
            expect(page.get_by_role("table").get_by_role("row")).to_have_count(4)
            page.screenshot(path=folder / "decisions.png")
            button("처음부터").click()
            expect(button("승인 체험하기")).to_be_visible(timeout=15000)
            expect(button("처음부터")).to_be_disabled()
            expect(page.get_by_text("나의 체험 이력", exact=True)).to_have_count(0)
            print("Streamlit practice reset verified")
        except Exception:
            page.screenshot(path=folder / "failure.png")
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    run()
