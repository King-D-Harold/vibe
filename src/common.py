"""선대 현황판 공통 모듈 - 설정 로딩, 지리 계산, AIS 코드 변환."""

from __future__ import annotations

import csv
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
WEB_DIR = ROOT / "web"

# 데모 모드나 서버 이전 시 경로를 갈아끼울 수 있도록 환경변수로 덮어쓸 수 있다.
DB_PATH = Path(os.environ.get("FLEETBOARD_DB") or (DATA_DIR / "fleet.db"))
FLEET_PATH = Path(os.environ.get("FLEETBOARD_FLEET") or (CONFIG_DIR / "fleet.csv"))
IS_DEMO = os.environ.get("FLEETBOARD_DEMO") == "1"

AIS_WS_URL = "wss://stream.aisstream.io/v0/stream"

# 신호가 이 시간 이상 끊기면 현황판에서 '수신 끊김'으로 표시
STALE_MINUTES = 360          # 6시간
WARN_MINUTES = 90            # 1.5시간 - 주의 표시
MOVING_SOG_THRESHOLD = 0.7   # 이 속도(노트) 미만이면 정지 상태로 간주


# --------------------------------------------------------------------------
# 설정
# --------------------------------------------------------------------------

def load_api_key() -> str:
    """AISSTREAM_API_KEY를 환경변수 또는 config/.env 에서 읽는다."""
    key = os.environ.get("AISSTREAM_API_KEY", "").strip()
    if key:
        return key

    env_file = CONFIG_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            if name.strip() == "AISSTREAM_API_KEY":
                return value.strip().strip('"').strip("'")
    return ""


@dataclass(frozen=True)
class FleetVessel:
    mmsi: str
    imo: str
    vessel_name: str
    service: str
    operator_type: str
    remark: str

    @property
    def operator_label(self) -> str:
        return {
            "OWN": "자사선",
            "CHARTER": "용선",
            "PARTNER": "제휴선",
        }.get(self.operator_type.upper(), self.operator_type or "-")


def load_fleet() -> dict[str, FleetVessel]:
    """선대 목록 CSV를 읽어 MMSI -> FleetVessel 로 반환."""
    path = FLEET_PATH
    if not path.exists():
        raise FileNotFoundError(f"선대 목록 파일이 없습니다: {path}")

    fleet: dict[str, FleetVessel] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            mmsi = _digits((row.get("mmsi") or ""))
            if len(mmsi) != 9:
                continue
            fleet[mmsi] = FleetVessel(
                mmsi=mmsi,
                imo=_digits(row.get("imo") or ""),
                vessel_name=(row.get("vessel_name") or "").strip(),
                service=(row.get("service") or "").strip(),
                operator_type=(row.get("operator_type") or "").strip(),
                remark=(row.get("remark") or "").strip(),
            )
    return fleet


@dataclass(frozen=True)
class Port:
    code: str
    name: str
    lat: float
    lon: float
    country: str


def load_ports() -> list[Port]:
    path = CONFIG_DIR / "ports.csv"
    ports: list[Port] = []
    if not path.exists():
        return ports
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                ports.append(
                    Port(
                        code=(row["code"] or "").strip(),
                        name=(row["name"] or "").strip(),
                        lat=float(row["lat"]),
                        lon=float(row["lon"]),
                        country=(row.get("country") or "").strip(),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
    return ports


def _digits(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


# --------------------------------------------------------------------------
# 지리 계산
# --------------------------------------------------------------------------

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


_COMPASS_KO = ["북", "북동", "동", "남동", "남", "남서", "서", "북서"]


def compass_ko(deg: float) -> str:
    return _COMPASS_KO[int((deg + 22.5) % 360 // 45)]


def nearest_port(lat: float, lon: float, ports: list[Port]) -> tuple[Port | None, float]:
    best: Port | None = None
    best_km = float("inf")
    for port in ports:
        # 먼 항만은 값비싼 haversine 전에 사각 박스로 걸러낸다.
        if abs(port.lat - lat) > 25 or abs(port.lon - lon) > 25:
            continue
        km = haversine_km(lat, lon, port.lat, port.lon)
        if km < best_km:
            best, best_km = port, km
    if best is None:
        for port in ports:
            km = haversine_km(lat, lon, port.lat, port.lon)
            if km < best_km:
                best, best_km = port, km
    return best, best_km


def describe_location(lat: float, lon: float, ports: list[Port]) -> tuple[str, str, float]:
    """(설명문, 기준항만코드, 거리km) 반환."""
    port, km = nearest_port(lat, lon, ports)
    if port is None:
        return (f"{lat:.2f}, {lon:.2f}", "", 0.0)
    if km <= 6:
        return (f"{port.name} 항내", port.code, km)
    if km <= 25:
        return (f"{port.name} 인근 {km:.0f}km", port.code, km)
    brg = bearing_deg(port.lat, port.lon, lat, lon)
    return (f"{port.name} {compass_ko(brg)}쪽 {km:.0f}km", port.code, km)


# --------------------------------------------------------------------------
# AIS 코드 변환
# --------------------------------------------------------------------------

NAV_STATUS_KO = {
    0: "항해 중",
    1: "묘박(앵커)",
    2: "조종 불능",
    3: "조종 제한",
    4: "흘수 제약",
    5: "계류(접안)",
    6: "좌초",
    7: "어로 작업",
    8: "범주 항해",
    9: "예비(HSC)",
    10: "예비(WIG)",
    11: "예인 중",
    12: "예인 중",
    13: "예비",
    14: "조난신호(SART)",
    15: "미지정",
}


def nav_status_ko(code) -> str:
    try:
        return NAV_STATUS_KO.get(int(code), "미지정")
    except (TypeError, ValueError):
        return "미지정"


def parse_ais_eta(eta: dict | None, now: datetime | None = None) -> str:
    """ShipStaticData 의 Eta(월/일/시/분)를 ISO 문자열로. 불가하면 빈 문자열.

    AIS ETA에는 연도가 없어서 '가장 가까운 연도'로 추정한다.
    이 값은 선원이 손으로 입력하므로 참고용일 뿐이다.
    """
    if not isinstance(eta, dict):
        return ""
    try:
        month = int(eta.get("Month", 0))
        day = int(eta.get("Day", 0))
        hour = int(eta.get("Hour", 24))
        minute = int(eta.get("Minute", 60))
    except (TypeError, ValueError):
        return ""

    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return ""

    now = now or datetime.now(timezone.utc)
    for year in (now.year, now.year + 1, now.year - 1):
        try:
            candidate = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
        except ValueError:
            continue
        # 과거 4개월 ~ 미래 8개월 범위면 타당한 것으로 본다.
        if -timedelta(days=120) <= candidate - now <= timedelta(days=240):
            return candidate.isoformat()
    return ""


def clean_destination(value: str) -> str:
    """AIS destination 필드 정리. 선원 수기 입력이라 잡문자가 흔하다."""
    text = re.sub(r"[^A-Za-z0-9 />\-\.]", " ", str(value or "")).strip()
    text = re.sub(r"\s+", " ", text)
    return text.upper()[:40]


# --------------------------------------------------------------------------
# 시간
# --------------------------------------------------------------------------

KST = timezone(timedelta(hours=9))


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def to_kst_text(iso_utc: str) -> str:
    if not iso_utc:
        return ""
    try:
        dt = datetime.fromisoformat(iso_utc)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%m/%d %H:%M")


def minutes_since(iso_utc: str) -> float | None:
    if not iso_utc:
        return None
    try:
        dt = datetime.fromisoformat(iso_utc)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() / 60.0


def humanize_minutes(minutes: float | None) -> str:
    if minutes is None:
        return "-"
    if minutes < 1:
        return "방금"
    if minutes < 60:
        return f"{int(minutes)}분 전"
    hours = minutes / 60
    if hours < 48:
        return f"{hours:.1f}시간 전"
    return f"{int(hours // 24)}일 전"


def humanize_duration(minutes: float | None) -> str:
    if minutes is None:
        return "-"
    if minutes < 60:
        return f"{int(minutes)}분째"
    hours = minutes / 60
    if hours < 48:
        return f"{hours:.1f}시간째"
    return f"{hours / 24:.1f}일째"
