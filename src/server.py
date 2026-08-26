"""선대 현황판 웹 서버 (표준 라이브러리만 사용).

사용법:  python src/server.py            (기본 8080 포트)
         python src/server.py --port 9000
사내 공유:  같은 네트워크에서  http://<이PC의IP>:8080  으로 접속
"""

from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import db
from common import (
    DB_PATH,
    IS_DEMO,
    STALE_MINUTES,
    WARN_MINUTES,
    WEB_DIR,
    describe_location,
    humanize_duration,
    humanize_minutes,
    load_fleet,
    load_ports,
    minutes_since,
    nav_status_ko,
    to_kst_text,
    utcnow_iso,
)

PORTS = load_ports()

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


# --------------------------------------------------------------------------
# 데이터 조립
# --------------------------------------------------------------------------

def build_payload() -> dict:
    fleet = load_fleet()

    states: dict[str, sqlite3.Row] = {}
    collector: dict[str, str] = {}
    db_error = ""
    if DB_PATH.exists():
        try:
            conn = db.connect(readonly=True)
            try:
                states = db.get_all_states(conn)
                collector = db.get_status(conn)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            db_error = str(exc)

    vessels = [_build_vessel(v, states.get(v.mmsi)) for v in fleet.values()]
    vessels.sort(key=lambda v: (v["service"] or "zzz", v["vessel_name"]))

    summary = {
        "total": len(vessels),
        "sailing": sum(1 for v in vessels if v["state"] == "SAILING"),
        "stopped": sum(1 for v in vessels if v["state"] == "STOPPED"),
        "stale": sum(1 for v in vessels if v["state"] == "STALE"),
        "no_data": sum(1 for v in vessels if v["state"] == "NO_DATA"),
    }

    return {
        "demo": IS_DEMO,
        "generated_at_kst": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "collector": _collector_health(collector, db_error),
        "summary": summary,
        "vessels": vessels,
        "ports": [
            {"code": p.code, "name": p.name, "lat": p.lat, "lon": p.lon, "country": p.country}
            for p in PORTS
        ],
    }


def _build_vessel(v, row: sqlite3.Row | None) -> dict:
    out = {
        "mmsi": v.mmsi,
        "vessel_name": v.vessel_name or v.mmsi,
        "imo": v.imo,
        "service": v.service,
        "operator_type": v.operator_type.upper(),
        "operator_label": v.operator_label,
        "remark": v.remark,
        "ais_name": "",
        "lat": None, "lon": None, "sog": None, "cog": None, "heading": None,
        "nav_status_ko": "-",
        "state": "NO_DATA",
        "state_label": "데이터 없음",
        "location": "-",
        "near_port_code": "",
        "near_port_km": None,
        "destination": "",
        "eta_kst": "",
        "duration_label": "",
        "last_seen_kst": "",
        "last_seen_ago": "-",
        "minutes_since": None,
        "draught": None,
    }
    if row is None or row["lat"] is None:
        return out

    mins = minutes_since(row["last_pos_utc"])
    location, port_code, port_km = describe_location(row["lat"], row["lon"], PORTS)

    if mins is None or mins >= STALE_MINUTES:
        state, label = "STALE", "수신 끊김"
    elif row["is_moving"]:
        state, label = "SAILING", "항해 중"
    else:
        state, label = "STOPPED", "정지"

    duration = ""
    if state in ("SAILING", "STOPPED"):
        held = minutes_since(row["moving_since"])
        if held is not None and held >= 30:
            verb = "항해" if state == "SAILING" else ("접안/정박" if port_km <= 25 else "표류/대기")
            duration = f"{verb} {humanize_duration(held)}"

    out.update({
        "ais_name": row["ais_name"] or "",
        "lat": row["lat"], "lon": row["lon"],
        "sog": row["sog"], "cog": row["cog"], "heading": row["heading"],
        "nav_status_ko": nav_status_ko(row["nav_status"]),
        "state": state,
        "state_label": label,
        "location": location,
        "near_port_code": port_code,
        "near_port_km": round(port_km, 1),
        "destination": row["destination"] or "",
        "eta_kst": to_kst_text(row["eta_utc"] or ""),
        "duration_label": duration,
        "last_seen_kst": to_kst_text(row["last_pos_utc"] or ""),
        "last_seen_ago": humanize_minutes(mins),
        "minutes_since": round(mins, 1) if mins is not None else None,
        "draught": row["draught"],
    })
    if not out["imo"] and row["imo"]:
        out["imo"] = row["imo"]
    return out


def _collector_health(status: dict[str, str], db_error: str) -> dict:
    if db_error:
        return {"level": "error", "message": f"DB 읽기 실패: {db_error}", "state": "unknown"}
    if not status:
        return {"level": "error", "message": "수집기가 아직 한 번도 실행되지 않았습니다.", "state": "never"}

    state = status.get("state", "unknown")
    detail = status.get("detail", "")
    last_msg = status.get("last_message_utc", "")
    mins = minutes_since(last_msg)

    if state == "error":
        return {"level": "error", "message": f"수집기 오류: {detail}", "state": state}
    if state == "stopped":
        return {"level": "warn", "message": "수집기가 중지되어 있습니다.", "state": state}
    if state == "reconnecting":
        return {"level": "warn", "message": f"재접속 중: {detail}", "state": state}
    if mins is None:
        return {"level": "warn", "message": "수집기 상태 확인 불가", "state": state}
    if mins > 15:
        return {"level": "warn",
                "message": f"{humanize_minutes(mins)} 이후 신규 수신 없음 (수집기 확인 필요)",
                "state": state}
    return {"level": "ok",
            "message": f"정상 수신 중 · 최근 갱신 {humanize_minutes(mins)} · 누적 {status.get('matched_total','0')}건",
            "state": state}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "FleetBoard/1.0"

    def log_message(self, fmt, *args):  # 접속 로그는 소음이므로 끈다
        pass

    def _send(self, code: int, body: bytes, ctype: str, cache: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=300" if cache else "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/fleet":
                self._send_json(build_payload())
                return

            if path == "/api/track":
                mmsi = (parse_qs(parsed.query).get("mmsi") or [""])[0]
                if not mmsi.isdigit():
                    self._send_json({"error": "mmsi 파라미터가 필요합니다."}, 400)
                    return
                if not DB_PATH.exists():
                    self._send_json({"mmsi": mmsi, "track": []})
                    return
                conn = db.connect(readonly=True)
                try:
                    self._send_json({"mmsi": mmsi, "track": db.get_track(conn, mmsi)})
                finally:
                    conn.close()
                return

            if path == "/api/health":
                self._send_json({"ok": True, "time": utcnow_iso()})
                return

            self._serve_static(path)

        except Exception as exc:  # noqa: BLE001 - 서버가 죽으면 안 된다
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _serve_static(self, path: str) -> None:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if not target.is_file() or WEB_DIR.resolve() not in target.parents:
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return
        ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), ctype, cache=target.suffix != ".html")


class DualStackServer(ThreadingHTTPServer):
    """IPv6 소켓에 IPv4를 함께 받도록 한다.

    브라우저는 localhost 를 ::1(IPv6)로 먼저 해석하는 경우가 많아서,
    IPv4에만 바인딩하면 http://localhost:8080 이 열리지 않는다.
    """

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except OSError:
            pass  # 듀얼스택 미지원 환경 - IPv6 전용으로 동작
        super().server_bind()


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    """가능하면 듀얼스택(IPv4+IPv6), 안 되면 IPv4로 연다."""
    if host in ("0.0.0.0", "::", ""):
        try:
            return DualStackServer(("::", port), Handler)
        except OSError:
            pass  # IPv6 미사용 환경 → IPv4 로 폴백
        return ThreadingHTTPServer(("0.0.0.0", port), Handler)
    return ThreadingHTTPServer((host, port), Handler)


def lan_ip() -> str:
    """사내 공유용 IP 추정 (실제 패킷을 보내지는 않는다)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        sock.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="선대 현황판 서버")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="0.0.0.0", help="기본 0.0.0.0 (사내 공유). 혼자 볼 땐 127.0.0.1")
    args = parser.parse_args()

    try:
        httpd = make_server(args.host, args.port)
    except OSError as exc:
        print(f"[오류] {args.port} 포트를 열 수 없습니다: {exc}")
        print("       다른 프로그램이 쓰고 있으면  --port 8081  처럼 바꿔주세요.")
        return 1

    ip = lan_ip()
    print("=" * 62)
    print("  선대 현황판 서버 시작" + ("   [데모 모드 - 가짜 데이터]" if IS_DEMO else ""))
    print("=" * 62)
    print(f"  내 PC에서   :  http://localhost:{args.port}")
    if args.host == "0.0.0.0":
        print(f"  사내 공유   :  http://{ip}:{args.port}     <-- 이 주소를 팀에 공유")
    print(f"  중지        :  Ctrl+C")
    print("=" * 62)

    if not DB_PATH.exists():
        print("\n[안내] 아직 수집 데이터가 없습니다. 다른 창에서 collector 를 먼저 실행하세요:")
        print("       python src/collector.py\n")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
