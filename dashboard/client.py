"""FastAPI only. No browser-facing database credentials."""
from uuid import uuid4

import httpx


class ApiError(Exception):
    def __init__(self, status, detail=""):
        self.status = status
        self.detail = detail
        super().__init__(str(status))


def request(base, token, path, *, body=None, headers=None):
    auth = {"Authorization": "Bearer " + token, **(headers or {})}
    try:
        response = httpx.request("GET" if body is None else "POST", base.rstrip("/") + path,
                                 headers=auth, json=body, timeout=15, trust_env=False)
        if not response.is_success:
            raise ApiError(response.status_code)
        data = response.json()
        route = path.partition("?")[0]
        if route == "/proposals" and isinstance(data, list):
            return data
        required = {
            "/dashboard": {"stats", "user", "proposal", "alerts", "options"},
            "/dashboard/policies": {"paths", "policies"},
        }.get(route, {"action", "final_ea"} if route.endswith("/decision") else {"status"})
        if not isinstance(data, dict) or not required.issubset(data):
            raise ApiError(502)
        if route == "/dashboard" and data["proposal"] is not None:
            if not data.get("context") or not {"forecast", "history"}.issubset(data):
                raise ApiError(502)
        return data
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise ApiError(503) from None


def decision_args(p, action, reason, qty, session):
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise ValueError("결정 사유를 1~500자로 입력하세요.")
    if p["state"] != "PENDING" or action not in ("APPROVE", "EDIT", "REJECT"):
        raise ValueError("현재 처리할 수 없는 권고입니다.")
    body = dict(action=action, reason=reason)
    if action == "EDIT":
        rules = p["report"]["inputs"]["rules"]
        if (type(qty) is not int or qty <= 0 or qty == p["qty_ea"] or qty < rules["moq"]
                or qty % rules["pack"] or qty * rules["unit"] > rules["budget"]):
            raise ValueError("원 권고와 다른 수량으로 포장 단위, 최소 수량과 예산을 확인하세요.")
        body["final_ea"] = qty
    fingerprint = (p["id"], p["version"], action, reason, body.get("final_ea"))
    if session.get("attempt", (None,))[0] != fingerprint:
        session["attempt"] = (fingerprint, str(uuid4()))
    return dict(body=body, headers={"Idempotency-Key": session["attempt"][1],
                                   "If-Match": f'"{p["version"]}"'})


def error_text(status):
    return {401: "인증에 실패했습니다. 토큰을 확인하세요.", 403: "처리 권한이 없습니다.",
            404: "조회 대상을 찾을 수 없습니다.", 409: "권고가 변경되었거나 이미 처리됐습니다. 새로고침하세요.",
            422: "수량이나 사유 등 입력 조건을 확인하세요."}.get(
                status, "API 응답을 확인하지 못했습니다. 새로고침 후 처리 여부를 확인하세요.")
