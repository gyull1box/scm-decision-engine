"""Exercise only the isolated HA mirror while holding the normal release lock."""
import subprocess
import time
from urllib.request import urlopen

from ci import bluegreen, release


def wait_for(slot):
    for _ in range(30):
        with urlopen("http://127.0.0.1:53800/health/ready", timeout=3) as api, \
                urlopen("http://127.0.0.1:53850/_stcore/health", timeout=3) as ui:
            if all(r.headers["X-SP-Route"] == slot for r in (api, ui)):
                code = ("import drill; assert all(drill.probe(8000, 0, port).get('route') == "
                        f"'{slot}' for port in (9011,9012))")
                check = subprocess.run(["docker", "compose", "-f", "ha/compose.yml", "exec", "-T",
                                        "lab", "python3", "-c", code], capture_output=True, timeout=10)
                if check.returncode == 0:
                    print(f"VIP API and UI, both edge APIs: {slot}")
                    return
        time.sleep(.5)
    raise RuntimeError("HA routes did not converge")


def main():
    with release.locked("status"):
        original = (bluegreen.CONF / "default.conf").read_text()
        active = next(s for s in bluegreen.SLOTS if f"X-SP-Route {s} " in original)
        alternate = next(s for s in bluegreen.SLOTS if s != active)
        wait_for(active)
        try:
            bluegreen.publish_route(bluegreen.config(alternate))
            wait_for(alternate)
        finally:
            bluegreen.publish_route(original)
            wait_for(active)


if __name__ == "__main__":
    main()
