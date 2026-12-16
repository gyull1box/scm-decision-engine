"""Host-side deployment for the shared StockPulse demo network."""
import json
import os
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

from ci import release
from ci.verify_release import snapshot

ROOT = release.DIRECTORY / "bluegreen"
CONF = ROOT / "conf"
STATE = ROOT / "state.json"
PORTS = {"api": 8000, "ui": 8501}
SLOTS = ("blue", "green")


def config(primary, backup=None):
    if primary not in SLOTS or backup is not None and (backup not in SLOTS or primary == backup):
        raise ValueError("Invalid Nginx slots")
    template = Path(__file__).with_name("edge.conf.template").read_text()
    result = "map $http_upgrade $connection_upgrade { default upgrade; '' close; }\n"
    for app, port in PORTS.items():
        extra = f"server {backup}-{app}:{port} backup;" if backup else ""
        result += (template.replace("@backup", extra).replace("@primary", primary)
                   .replace("@app", app).replace("@port", str(port)) + "\n")
    return result


def publish_route(text, directory=ROOT / "ha"):
    """Expose only the validated, credential-free proxy settings to the HA guests."""
    directory.mkdir(exist_ok=True)
    directory.chmod(0o755)
    temp = directory / "next.tmp"
    temp.write_text(text)
    temp.chmod(0o644)
    temp.replace(directory / "default.conf")


def summarize(rows):
    ok = [row for row in rows if row["ok"]]
    if len(ok) < 2:
        raise RuntimeError("Insufficient traffic samples")
    gaps = [b["end"] - a["end"] for a, b in zip(ok, ok[1:])]
    return dict(requests=len(rows), failures=len(rows) - len(ok),
                max_success_gap_ms=round(max(gaps) * 1000, 1),
                max_start_gap_ms=round(max(b["start"] - a["start"] for a, b in zip(rows, rows[1:])) * 1000, 1),
                retries=sum("," in r["upstream"] for r in rows),
                seconds=round(rows[-1]["end"] - rows[0]["start"], 2))


def sample(app, token):
    start = time.monotonic()
    row = dict(start=start, ok=False, upstream="", route="")
    url = "http://127.0.0.1:52800/dashboard/policies" if app == "api" else "http://127.0.0.1:52850/"
    headers = {"Authorization": "Bearer " + token} if app == "api" else {}
    try:
        with urlopen(Request(url, headers=headers), timeout=2) as response:
            body = response.read()
            valid = json.loads(body)["source"] == "simulation" if app == "api" else b"<html" in body.lower()
            row.update(ok=response.status == 200 and valid, upstream=response.headers["X-SP-Upstream"] or "",
                       route=response.headers["X-SP-Route"] or "")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        row["error"] = type(exc).__name__
    row["end"] = time.monotonic()
    return row


def collect(stop, rows, app, token):
    while not stop.is_set():
        row = sample(app, token)
        rows.append(row)
        stop.wait(max(0, row["start"] + 0.1 - time.monotonic()))


class Stack:
    def __init__(self, images, token):
        self.env = {**os.environ, "BG_CONFIG": str(CONF)}
        for key in ("PULSE_DB_PASS", "PULSE_BUYER", "PULSE_PLANNER"):
            self.env.pop(key, None)
        self.images = images
        self.addresses = {}
        self.token = token
        for slot in SLOTS:
            self.env[slot.upper() + "_IMAGE"] = release.REGISTRY + "@" + release.digest(images[slot])

    def compose(self, *args, **kw):
        return release.run("docker", "compose", "-p", "stockpulse-bg", "--env-file",
                           str(release.DIRECTORY / "demo.env"), "-f", "ci/bluegreen.yml",
                           *args, env=self.env, **kw)

    def inspect(self, service, fmt):
        cid = self.compose("ps", "-aq", service, capture=True)
        return release.run("docker", "inspect", "-f", fmt, cid, capture=True)

    def prepare(self, slot):
        ref = self.images[slot]
        self.compose("pull", "--policy", "always", slot + "-api")
        expected = release.image_id(ref)
        self.compose("up", "-d", "--wait", "--wait-timeout", "180", slot + "-api", slot + "-ui")
        for app, port in PORTS.items():
            details = self.inspect(slot + "-" + app,
                                   "{{.Image}} {{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")
            image, ip = details.split()
            if image != expected:
                raise RuntimeError("Unexpected slot image")
            self.addresses[slot, app] = f"{ip}:{port}"

    def route(self, slot, backup=None, bootstrap=False):
        temp = CONF / "next.tmp"
        temp.write_text(config(slot, backup))
        temp.replace(CONF / "default.conf")
        if bootstrap:
            self.compose("up", "-d", "--wait", "--wait-timeout", "90", "bg-edge")
        self.compose("exec", "-T", "bg-edge", "nginx", "-t")
        self.compose("exec", "-T", "bg-edge", "nginx", "-s", "reload")
        for _ in range(40):
            if all(self.matches(slot, app) for app in PORTS):
                publish_route(config(slot, backup))
                return
            time.sleep(0.1)
        raise RuntimeError("Nginx did not reach expected backend")

    def matches(self, slot, app):
        row = sample(app, self.token)
        return row["ok"] and row["route"] == slot and row["upstream"] == self.addresses[slot, app]

    def observe(self, slot, inject=False):
        time.sleep(1)
        if inject:
            self.compose("stop", "-t", "3", slot + "-api")
        for _ in range(20):
            for app in PORTS:
                if not self.matches(slot, app):
                    if (inject and app == "api" and
                            self.inspect(slot + "-api", "{{.State.Status}}") == "exited"):
                        raise release.InjectedOutage("API stopped and Nginx switched upstream")
                    raise RuntimeError("Primary failed during observation")
            time.sleep(0.25)
        if inject:
            raise RuntimeError("Expected fault not observed")


def promote(stack, old, new, inject=False):
    try:
        stack.route(new, old)
        stack.observe(new, inject)
    except Exception:
        stack.route(old)
        raise


def rollout(candidate, baseline, report):
    with release.locked("status") as legacy:
        current = json.loads(legacy.read_text())["current"]
        state = json.loads(STATE.read_text()) if STATE.exists() else {"slot": "blue", "current": current}
        old = state["slot"]
        new = "green" if old == "blue" else "blue"
        previous = release.digest(state["current"])
        if old not in SLOTS or previous == candidate or baseline and baseline != previous:
            raise ValueError("Require a new candidate and matching drill baseline")
        CONF.mkdir(parents=True, exist_ok=True)
        env = dict(line.split("=", 1) for line in (release.DIRECTORY / "demo.env").read_text().splitlines())
        stack = Stack({old: previous, new: candidate}, env["PULSE_BUYER"])
        stack.prepare(old)
        stack.route(old, bootstrap=True)
        release.save(STATE, state)
        before = snapshot(current) if baseline else None
        stack.prepare(new)
        report.append(f"Prepared {old} {previous} and {new} {candidate}")
        rows = {app: [] for app in PORTS}
        stop = threading.Event()
        threads = [threading.Thread(target=collect, args=(stop, rows[a], a, stack.token)) for a in PORTS]
        for thread in threads:
            thread.start()
        try:
            time.sleep(1)
            if baseline:
                try:
                    promote(stack, old, new, True)
                except release.InjectedOutage:
                    report.append(f"API stop detected, automatic rollback to {old} verified")
                else:
                    raise RuntimeError("No rollback")
                if before != snapshot(current):
                    raise RuntimeError("Database changed during drill")
                stack.prepare(new)
            promote(stack, old, new)
            time.sleep(1)
            stop.set()
            for thread in threads:
                thread.join()
            release.save(ROOT / "traffic.json", rows)
            for app, samples in rows.items():
                stats = summarize(samples)
                report.append(f"{app} {json.dumps(stats)}")
                if stats["failures"] or not all(any(r["upstream"] == stack.addresses[s, app]
                                                   for r in samples) for s in SLOTS):
                    raise RuntimeError("Traffic verification failed")
            if baseline and before != snapshot(current):
                raise RuntimeError("Final database mismatch")
            release.save(STATE, dict(slot=new, current=candidate, previous=previous))
            report.append(f"Active {new} {candidate}")
        except Exception:
            stack.route(old)
            raise
        finally:
            stop.set()
            for thread in threads:
                thread.join()
