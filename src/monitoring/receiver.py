"""On-premises Alertmanager sink. Only allow-listed fields reach Docker logs."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json


class Receiver(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(404) if self.path != "/ready" else self.send_response_only_ok()

    def send_response_only_ok(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.path != "/alerts" or not 0 < size <= 65536:
                raise ValueError
            alerts = json.loads(self.rfile.read(size))["alerts"]
            for alert in alerts:
                labels = alert["labels"]
                print(json.dumps(dict(status=alert["status"], name=labels["alertname"],
                                      job=labels.get("job"), severity=labels.get("severity"),
                                      startsAt=alert["startsAt"], endsAt=alert["endsAt"])), flush=True)
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        self.send_response_only_ok()


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 9095), Receiver).serve_forever()
