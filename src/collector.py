"""AIS 상시 수집기.

aisstream.io 에 WebSocket 으로 접속해 선대 목록의 선박 위치를 SQLite 에 계속 저장한다.
끊기면 자동 재접속하며, fleet.csv 가 바뀌면 자동으로 다시 구독한다.

사용법:  python src/collector.py
중지:    Ctrl+C
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

import db
from common import (
    AIS_WS_URL,
    DATA_DIR,
    FLEET_PATH,
    clean_destination,
    load_api_key,
    load_fleet,
    parse_ais_eta,
    utcnow_iso,
)

try:
    import websockets
except ImportError:
    print("[오류] websockets 패키지가 없습니다.  pip install -r requirements.txt", file=sys.stderr)
    raise SystemExit(2)

FLEET_FILE = FLEET_PATH
COMMIT_INTERVAL_SEC = 3.0
FLEET_CHECK_INTERVAL_SEC = 60.0
PRUNE_INTERVAL_SEC = 6 * 3600
MAX_BACKOFF_SEC = 120

log = logging.getLogger("collector")


def setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)

    file_handler = logging.FileHandler(DATA_DIR / "collector.log", encoding="utf-8")
    file_handler.setFormatter(fmt)

    log.setLevel(logging.INFO)
    log.addHandler(stream)
    log.addHandler(file_handler)


class Collector:
    def __init__(self) -> None:
        self.api_key = load_api_key()
        self.fleet = load_fleet()
        self.fleet_mtime = FLEET_FILE.stat().st_mtime if FLEET_FILE.exists() else 0.0
        self.conn = db.connect()
        self.stop_event = asyncio.Event()
        self.message_count = 0
        self.matched_count = 0
        self.last_commit = 0.0
        self.last_prune = 0.0

    # ------------------------------------------------------------------
    def _mark(self, state: str, detail: str = "") -> None:
        db.set_status(self.conn, "state", state)
        if detail:
            db.set_status(self.conn, "detail", detail)
        db.set_status(self.conn, "fleet_size", str(len(self.fleet)))
        db.set_status(self.conn, "matched_total", str(self.matched_count))
        self.conn.commit()

    def _fleet_changed(self) -> bool:
        if not FLEET_FILE.exists():
            return False
        mtime = FLEET_FILE.stat().st_mtime
        if mtime == self.fleet_mtime:
            return False
        self.fleet_mtime = mtime
        try:
            new_fleet = load_fleet()
        except Exception as exc:  # noqa: BLE001
            log.warning("fleet.csv 재읽기 실패 (기존 목록 유지): %s", exc)
            return False
        if set(new_fleet) == set(self.fleet):
            self.fleet = new_fleet   # 이름/항로 등 메타만 갱신
            return False
        log.info("선대 목록 변경 감지: %d척 -> %d척. 재구독합니다.", len(self.fleet), len(new_fleet))
        self.fleet = new_fleet
        return True

    # ------------------------------------------------------------------
    def handle(self, msg: dict) -> None:
        mtype = msg.get("MessageType", "")
        meta = msg.get("MetaData") or {}
        body = (msg.get("Message") or {}).get(mtype) or {}

        mmsi = str(meta.get("MMSI") or meta.get("MMSI_String") or body.get("UserID") or "")
        if mmsi not in self.fleet:
            return

        ts_utc = _parse_meta_time(meta.get("time_utc"))
        ais_name = str(meta.get("ShipName") or body.get("Name") or "").strip()
        self.matched_count += 1

        if mtype == "PositionReport":
            lat = _num(body.get("Latitude", meta.get("latitude")))
            lon = _num(body.get("Longitude", meta.get("longitude")))
            if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                return
            db.upsert_position(
                self.conn,
                mmsi=mmsi,
                ais_name=ais_name,
                lat=lat,
                lon=lon,
                sog=_num(body.get("Sog")),
                cog=_num(body.get("Cog")),
                heading=_num(body.get("TrueHeading")),
                nav_status=_int(body.get("NavigationalStatus")),
                ts_utc=ts_utc,
            )

        elif mtype == "ShipStaticData":
            db.upsert_static(
                self.conn,
                mmsi=mmsi,
                ais_name=ais_name,
                imo=str(body.get("ImoNumber") or "").strip(),
                destination=clean_destination(body.get("Destination")),
                eta_utc=parse_ais_eta(body.get("Eta")),
                draught=_num(body.get("MaximumStaticDraught")),
                ts_utc=ts_utc,
            )

    # ------------------------------------------------------------------
    async def session(self) -> None:
        """한 번의 WebSocket 세션. 정상 종료되면 재접속 루프가 다시 부른다."""
        mmsi_list = sorted(self.fleet)
        subscribe = {
            "APIKey": self.api_key,
            "BoundingBoxes": [[[-90, -180], [90, 180]]],
            "FiltersShipMMSI": mmsi_list,
            "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
        }

        async with websockets.connect(AIS_WS_URL, ping_interval=20, ping_timeout=60) as ws:
            await ws.send(json.dumps(subscribe))
            log.info("접속 성공. %d척 구독 중.", len(mmsi_list))
            db.set_status(self.conn, "connected_since", utcnow_iso())
            self._mark("running", f"{len(mmsi_list)}척 구독 중")

            loop = asyncio.get_running_loop()
            self.last_commit = loop.time()
            last_fleet_check = loop.time()

            while not self.stop_event.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=FLEET_CHECK_INTERVAL_SEC)
                except asyncio.TimeoutError:
                    raw = None

                now = loop.time()

                if raw is not None:
                    self.message_count += 1
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if "error" in msg or "Error" in msg:
                        log.error("서버 오류 응답: %s", str(msg)[:300])
                        self._mark("error", str(msg)[:200])
                        if "api" in str(msg).lower() and "key" in str(msg).lower():
                            self.stop_event.set()
                        return
                    self.handle(msg)

                if now - self.last_commit >= COMMIT_INTERVAL_SEC:
                    db.set_status(self.conn, "last_message_utc", utcnow_iso())
                    db.set_status(self.conn, "matched_total", str(self.matched_count))
                    self.conn.commit()
                    self.last_commit = now

                if now - last_fleet_check >= FLEET_CHECK_INTERVAL_SEC:
                    last_fleet_check = now
                    if self._fleet_changed():
                        await ws.close()
                        return

                if self.last_prune and now - self.last_prune >= PRUNE_INTERVAL_SEC or not self.last_prune:
                    self.last_prune = now
                    removed = db.prune_history(self.conn)
                    self.conn.commit()
                    if removed > 0:
                        log.info("오래된 이력 %d건 정리", removed)

    # ------------------------------------------------------------------
    async def run(self) -> int:
        if not self.api_key:
            log.error("AISSTREAM_API_KEY 가 없습니다. config/.env 를 확인하세요.")
            self._mark("error", "API 키 없음")
            return 2
        if not self.fleet:
            log.error("config/fleet.csv 에 유효한 MMSI가 없습니다.")
            self._mark("error", "선대 목록 비어 있음")
            return 2

        backoff = 2
        while not self.stop_event.is_set():
            try:
                await self.session()
                backoff = 2
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - 어떤 예외든 재접속으로 살려야 한다
                log.warning("접속 끊김 (%s: %s). %d초 후 재시도.", type(exc).__name__, exc, backoff)
                self._mark("reconnecting", f"{type(exc).__name__}: {exc}"[:200])
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, MAX_BACKOFF_SEC)

        self.conn.commit()
        self._mark("stopped", "정상 종료")
        self.conn.close()
        log.info("종료. 총 수신 %d건 / 선대 매칭 %d건", self.message_count, self.matched_count)
        return 0


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    # AIS 미지정 값들
    if out in (511.0, 360.0) or out >= 1e6:
        return None
    return out


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_meta_time(value) -> str:
    """aisstream 의 time_utc('2024-01-01 12:00:00.000000000 +0000 UTC')를 ISO로."""
    if isinstance(value, str) and value:
        text = value.replace(" +0000 UTC", "").replace(" UTC", "").strip()
        text = text.split(".")[0]
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            pass
    return utcnow_iso()


async def amain() -> int:
    setup_logging()
    db.init_db()
    collector = Collector()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, collector.stop_event.set)
        except NotImplementedError:
            pass  # Windows 에서는 KeyboardInterrupt 로 처리

    log.info("선대 현황판 수집기 시작 - 선대 %d척", len(collector.fleet))
    return await collector.run()


def main() -> int:
    try:
        return asyncio.run(amain())
    except KeyboardInterrupt:
        log.info("사용자 중단 (Ctrl+C)")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
