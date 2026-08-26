"""데모 데이터 생성기.

API 키나 실제 MMSI 없이도 현황판이 어떻게 보이는지 확인/시연하기 위한 용도.
실제 운영 DB(data/fleet.db)와 완전히 분리된 data/demo.db 에만 기록한다.

사용법:  4_demo.bat   또는
         set FLEETBOARD_DEMO=1 && python src/seed_demo.py && python src/server.py
"""

from __future__ import annotations

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("FLEETBOARD_DB", str(_ROOT / "data" / "demo.db"))
os.environ.setdefault("FLEETBOARD_FLEET", str(_ROOT / "config" / "fleet.demo.csv"))
os.environ["FLEETBOARD_DEMO"] = "1"

import db  # noqa: E402
from common import DB_PATH, FLEET_PATH, utcnow_iso  # noqa: E402

# (선명, 항로, 구분, 위도, 경도, 속도, 침로, 항해상태, 목적지, 최종수신 분 전)
DEMO = [
    ("DEMO PIONEER",   "KJS", "OWN",     34.62, 129.55, 14.6, 118, 0, "JPHKT",  4),
    ("DEMO HARMONY",   "KJS", "OWN",     33.61, 130.40,  0.1,   0, 5, "HAKATA", 7),
    ("DEMO VOYAGER",   "KJS", "CHARTER", 34.35, 132.40, 12.1, 265, 0, "KRPUS",  3),
    ("DEMO SUNRISE",   "KJS", "OWN",     35.09, 129.06,  0.2,   0, 5, "BUSAN",  5),

    ("DEMO ORIENT",    "KCS", "OWN",     31.24, 121.50,  0.0,   0, 5, "CNSHA", 11),
    ("DEMO MERIDIAN",  "KCS", "OWN",     33.80, 124.20, 13.8,  48, 0, "PUSAN",  2),
    ("DEMO ATLAS",     "KCS", "CHARTER", 36.06, 120.33,  0.3,   0, 1, "QINGDAO", 9),
    ("DEMO CASCADE",   "KCS", "PARTNER", 29.88, 121.86,  0.1,   0, 5, "NINGBO", 14),

    ("DEMO SUMMIT",    "KHS", "OWN",     22.31, 114.15,  0.4,   0, 5, "HKHKG",  6),
    ("DEMO TRADER",    "KHS", "OWN",     15.20, 114.30, 11.2, 210, 0, "VNSGN", 540),
    ("DEMO GLORY",     "KHS", "CHARTER", 10.75, 106.78,  0.0,   0, 5, "CATLAI", 21),
    ("DEMO FRONTIER",  "KHS", "OWN",     20.86, 106.70,  1.8, 140, 1, "HAIPHONG", 8),

    ("DEMO EQUATOR",   "SEA", "PARTNER",  1.27, 103.83,  0.2,   0, 5, "SGSIN", 12),
    ("DEMO MONSOON",   "SEA", "CHARTER", -4.10, 106.50, 12.9, 175, 0, "IDJKT",  6),
]

# 아무 신호도 없는 선박 (현황판의 '데이터 없음' 표시 확인용)
DEMO_NO_SIGNAL = [("DEMO DRYDOCK", "KJS", "OWN")]


def write_fleet_csv() -> None:
    lines = ["mmsi,imo,vessel_name,service,operator_type,remark"]
    for i, (name, svc, oper, *_rest) in enumerate(DEMO):
        lines.append(f"44{i:07d},91{i:05d},{name},{svc},{oper},데모 데이터")
    base = len(DEMO)
    for j, (name, svc, oper) in enumerate(DEMO_NO_SIGNAL):
        lines.append(f"44{base + j:07d},,{name},{svc},{oper},데모 데이터 (신호 없음)")
    FLEET_PATH.parent.mkdir(parents=True, exist_ok=True)
    FLEET_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def seed_db() -> None:
    from datetime import datetime, timedelta, timezone

    for suffix in ("", "-wal", "-shm"):
        Path(str(DB_PATH) + suffix).unlink(missing_ok=True)
    db.init_db()

    now = datetime.now(timezone.utc)
    conn = db.connect()
    try:
        for i, (name, _svc, _oper, lat, lon, sog, cog, nav, dest, ago) in enumerate(DEMO):
            mmsi = f"44{i:07d}"
            seen = (now - timedelta(minutes=ago)).replace(microsecond=0).isoformat()

            # 이동/정지 상태가 유지된 시간을 그럴듯하게 만들어 준다.
            held_min = 95 + (i * 37) % 900
            started = (now - timedelta(minutes=ago + held_min)).replace(microsecond=0).isoformat()

            conn.execute(
                """INSERT INTO vessel_state
                   (mmsi, ais_name, imo, lat, lon, sog, cog, heading, nav_status,
                    destination, eta_utc, draught, last_pos_utc, last_static_utc,
                    is_moving, moving_since, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mmsi, name, f"91{i:05d}", lat, lon, sog, cog, cog, nav, dest,
                 (now + timedelta(hours=8 + i * 5)).replace(microsecond=0).isoformat(),
                 round(6.0 + (i % 5) * 0.8, 1), seen, seen,
                 1 if sog >= 0.7 else 0, started, utcnow_iso()),
            )

            # 짧은 항적 이력
            for step in range(6):
                t = (now - timedelta(minutes=ago + step * 45)).replace(microsecond=0).isoformat()
                conn.execute(
                    "INSERT OR IGNORE INTO position_history (mmsi, ts_utc, lat, lon, sog, cog, nav_status) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (mmsi, t, lat - step * 0.05 * (sog / 14 or 0.02),
                     lon - step * 0.07 * (sog / 14 or 0.02), sog, cog, nav),
                )

        db.set_status(conn, "state", "running")
        db.set_status(conn, "detail", "데모 데이터 (실제 수집 아님)")
        db.set_status(conn, "last_message_utc", utcnow_iso())
        db.set_status(conn, "matched_total", str(len(DEMO) * 40))
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    write_fleet_csv()
    seed_db()
    print("데모 데이터 생성 완료")
    print(f"  선대 목록 : {FLEET_PATH}")
    print(f"  DB        : {DB_PATH}")
    print(f"  선박       : {len(DEMO) + len(DEMO_NO_SIGNAL)}척")
    print()
    print("현황판을 보려면 4_demo.bat 을 쓰거나, 아래를 실행하세요:")
    print("  set FLEETBOARD_DEMO=1")
    print("  set FLEETBOARD_DB=data\\demo.db")
    print("  set FLEETBOARD_FLEET=config\\fleet.demo.csv")
    print("  python src\\server.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
