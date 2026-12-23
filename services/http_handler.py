# -*- coding: utf-8 -*-
"""Vercel Python HTTP 공통 처리."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.http_calc import CalcHttpError, require_calc_secret


def read_json(handler):
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def send_json(handler, status, data):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class CalcHandler(BaseHTTPRequestHandler):
    action = None

    def log_message(self, format, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def do_GET(self):
        send_json(self, 200, {"ok": True, "endpoint": self.action})

    def do_POST(self):
        try:
            require_calc_secret(self.headers)
            payload = read_json(self)
            if self.action == "analyze":
                from services.http_calc import analyze_payload
                result = analyze_payload(payload)
            elif self.action == "calculate":
                from services.http_calc import calculate_payload
                result = calculate_payload(payload)
            elif self.action == "trade":
                from services.http_calc import fill_trade_payload
                result = fill_trade_payload(payload)
            else:
                raise CalcHttpError("알 수 없는 요청입니다.", 404)
            send_json(self, 200, result)
        except CalcHttpError as exc:
            send_json(self, exc.status, {"ok": False, "error": exc.message})
        except json.JSONDecodeError:
            send_json(self, 400, {"ok": False, "error": "JSON 형식이 아닙니다."})
        except Exception as exc:
            send_json(self, 500, {"ok": False, "error": str(exc)})
