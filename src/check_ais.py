"""AIS 수신 가능 여부 검증 스크립트 (본 개발 전 확인용).

지정한 시간 동안 aisstream.io 에 접속해 우리 선대 신호가 실제로 잡히는지 본다.
사용법:  python src/check_ais.py            (기본 5분)
         python src/check_ais.py --minutes 15
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime

from common import (
    AIS_WS_URL,
    clean_destination,
    describe_location,
    load_api_key,
    load_fleet,
    load_ports,
    nav_status_ko,
)

try:
    import websockets
except ImportError:
    print("[오류] websockets 패키지가 없습니다.  pip install -r requirements.txt", file=sys.stderr)
    raise SystemExit(2)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


async def run(minutes: float) -> int:
    api_key = load_api_key()
    if not api_key:
        print("[오류] AISSTREAM_API_KEY 가 설정되지 않았습니다.")
        print("       config/.env 파일에 아래 한 줄을 넣어주세요:")
        print("       AISSTREAM_API_KEY=발급받은키")
        print("       키 발급: https://aisstream.io  (무료, 가입 후 즉시 발급)")
        return 2

    fleet = load_fleet()
    if not fleet:
        print("[오류] config/fleet.csv 에 유효한 MMSI(9자리)가 없습니다.")
        return 2

    if any(v.vessel_name.startswith("HEUNG-A SAMPLE") or v.vessel_name.startswith("SAMPLE") for v in fleet.values()):
        print("[주의] fleet.csv 가 아직 예시 데이터입니다. 실제 선박 MMSI로 바꿔야 의미 있는 결과가 나옵니다.\n")

    ports = load_ports()
    mmsi_list = sorted(fleet)

    print(f"대상 선박 {len(mmsi_list)}척, {minutes:g}분간 수신 대기합니다.")
    print(f"접속: {AIS_WS_URL}")
    print("-" * 78)

    seen: dict[str, int] = defaultdict(int)
    first_detail: dict[str, str] = {}
    deadline = asyncio.get_running_loop().time() + minutes * 60

    subscribe = {
        "APIKey": api_key,
        "BoundingBoxes": [[[-90, -180], [90, 180]]],
        "FiltersShipMMSI": mmsi_list,
        "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
    }

    try:
        async with websockets.connect(AIS_WS_URL, ping_interval=20, ping_timeout=60) as ws:
            await ws.send(json.dumps(subscribe))
            print(f"[{_now()}] 접속 성공. 구독 요청 전송.\n")

            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    break

                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    print(f"[{_now()}] (파싱 불가) {str(raw)[:120]}")
                    continue

                if "error" in msg or "Error" in msg:
                    print(f"[{_now()}] [서버 오류] {msg}")
                    if "APIKey" in str(msg) or "api key" in str(msg).lower():
                        return 3
                    continue

                mtype = msg.get("MessageType", "")
                meta = msg.get("MetaData") or {}
                body = (msg.get("Message") or {}).get(mtype) or {}
                mmsi = str(meta.get("MMSI") or body.get("UserID") or "")

                if mmsi not in fleet:
                    continue
                seen[mmsi] += 1

                if mtype == "PositionReport":
                    lat = body.get("Latitude", meta.get("latitude"))
                    lon = body.get("Longitude", meta.get("longitude"))
                    sog = body.get("Sog")
                    where = describe_location(lat, lon, ports)[0] if lat is not None else "?"
                    detail = (f"{where} / {nav_status_ko(body.get('NavigationalStatus'))} "
                              f"/ {sog if sog is not None else '?'}kn")
                elif mtype == "ShipStaticData":
                    detail = (f"목적지={clean_destination(body.get('Destination')) or '(없음)'} "
                              f"IMO={body.get('ImoNumber') or '-'}")
                else:
                    detail = mtype

                name = fleet[mmsi].vessel_name or meta.get("ShipName", "").strip()
                line = f"[{_now()}] {name:<22} {mtype:<16} {detail}"
                if mmsi not in first_detail:
                    first_detail[mmsi] = detail
                    print(line + "   <-- 최초 수신")
                elif seen[mmsi] % 10 == 0:
                    print(line)

    except OSError as exc:
        print(f"\n[오류] 네트워크 접속 실패: {exc}")
        print("       사내 방화벽이 wss(443) 아웃바운드를 막고 있을 수 있습니다. IT팀에 확인하세요.")
        return 4
    except Exception as exc:  # noqa: BLE001 - 검증 스크립트이므로 원인을 그대로 보여준다
        print(f"\n[오류] {type(exc).__name__}: {exc}")
        return 1

    # ---------------- 결과 요약 ----------------
    print("\n" + "=" * 78)
    print(f"검증 결과 ({minutes:g}분간)")
    print("=" * 78)

    received = [m for m in mmsi_list if seen.get(m)]
    missing = [m for m in mmsi_list if not seen.get(m)]

    print(f"\n수신됨 {len(received)}/{len(mmsi_list)}척")
    for m in received:
        print(f"  O {fleet[m].vessel_name or m:<22} 메시지 {seen[m]:>4}건  {first_detail.get(m,'')}")

    if missing:
        print(f"\n미수신 {len(missing)}척")
        for m in missing:
            print(f"  X {fleet[m].vessel_name or m:<22} (MMSI {m})")
        print("\n  미수신 원인 후보:")
        print("   - MMSI 오기입  (가장 흔합니다. 먼저 확인하세요)")
        print("   - 원양 항해 중 → 지상 AIS 수신 범위 밖 (위성 AIS 유료 소스 필요)")
        print("   - 해당 해역에 aisstream 수신국이 없음")
        print(f"   - 대기 시간 부족 → --minutes 를 늘려서 재시도")

    ratio = len(received) / len(mmsi_list) if mmsi_list else 0
    print("\n판정: ", end="")
    if ratio >= 0.8:
        print("양호. 무료 소스(aisstream.io)로 현황판을 만들어도 됩니다.")
    elif ratio >= 0.4:
        print("절반 수준. MMSI 오기입부터 확인하고, 그래도 낮으면 유료 소스 검토가 필요합니다.")
    else:
        print("부족. MMSI 확인 후에도 낮으면 위성 AIS 유료 소스로 가야 합니다.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AIS 수신 검증")
    parser.add_argument("--minutes", type=float, default=5, help="수신 대기 시간(분), 기본 5")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.minutes))
    except KeyboardInterrupt:
        print("\n중단되었습니다.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
