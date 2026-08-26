#!/usr/bin/env python3
"""주간 스케줄 변경 공지문 자동화 (SPEC.md 기반, A안).

전주 스케줄 CSV와 금주 스케줄 CSV를 비교해 변경분(신규/취소/일정변경/물량변경)만
뽑아 비교표(.md)와 국문 공지문 초안(.txt)을 생성한다. 발송은 사람이 한다.

사용법:
    python weekly_schedule_notice.py <전주.csv> <금주.csv> [--out-dir DIR]

입력 CSV 필수 컬럼: 선명, 항차, 출항일(YYYY-MM-DD), 도착일(YYYY-MM-DD), 화물톤수
행 매칭 키: 선명 + 항차 (이 조합은 파일 내에서 유일해야 한다)

표준 라이브러리만 사용하며 외부 설치가 필요 없다.
"""

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

REQUIRED_COLUMNS = ["선명", "항차", "출항일", "도착일", "화물톤수"]
DATE_FORMAT = "%Y-%m-%d"


def die(message):
    print(f"오류: {message}", file=sys.stderr)
    sys.exit(1)


def parse_date(value):
    return datetime.strptime(value, DATE_FORMAT)


def load_voyages(path):
    """CSV를 읽어 {(선명, 항차): 행dict} 형태로 반환한다.

    형식이 깨졌거나(컬럼 누락, 중복 키, 날짜/톤수 파싱 실패) 파일이 없으면
    조용히 넘어가지 않고 즉시 에러 메시지와 함께 종료한다.
    """
    if not path.exists():
        die(f"파일을 찾을 수 없습니다: {path}")

    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        missing = [c for c in REQUIRED_COLUMNS if c not in fieldnames]
        if missing:
            die(
                f"'{path.name}' 파일에 필수 컬럼이 없습니다: {', '.join(missing)}\n"
                f"  (실제 컬럼: {', '.join(fieldnames) if fieldnames else '(없음)'})"
            )

        voyages = {}
        for line_no, row in enumerate(reader, start=2):  # 1행은 헤더
            선명 = (row.get("선명") or "").strip()
            항차 = (row.get("항차") or "").strip()
            if not 선명 or not 항차:
                die(f"'{path.name}' {line_no}행: 선명 또는 항차가 비어 있습니다.")

            key = (선명, 항차)
            if key in voyages:
                die(
                    f"'{path.name}' {line_no}행: 선명+항차 키가 중복됩니다 "
                    f"({선명} {항차}). 이 조합이 유일하다는 전제가 깨졌으므로 중단합니다."
                )

            출항일 = (row.get("출항일") or "").strip()
            도착일 = (row.get("도착일") or "").strip()
            for label, value in (("출항일", 출항일), ("도착일", 도착일)):
                try:
                    parse_date(value)
                except ValueError:
                    die(
                        f"'{path.name}' {line_no}행 ({선명} {항차}): {label} 값 "
                        f"'{value}' 이(가) YYYY-MM-DD 형식이 아닙니다."
                    )

            톤수_원본 = (row.get("화물톤수") or "").strip()
            try:
                톤수 = int(톤수_원본.replace(",", ""))
            except ValueError:
                die(
                    f"'{path.name}' {line_no}행 ({선명} {항차}): 화물톤수 값 "
                    f"'{톤수_원본}' 이(가) 숫자가 아닙니다."
                )

            voyages[key] = {
                "선명": 선명,
                "항차": 항차,
                "출항일": 출항일,
                "도착일": 도착일,
                "화물톤수_원본": 톤수_원본,
                "화물톤수": 톤수,
            }

        if not voyages:
            die(f"'{path.name}' 파일에 데이터 행이 없습니다.")

        return voyages


def diff_days(prev_date, curr_date):
    d = (parse_date(curr_date) - parse_date(prev_date)).days
    방향 = "앞당김" if d < 0 else "늦춰짐"
    return abs(d), 방향


def compare_voyages(prev, curr):
    """(신규, 취소, 일정변경, 물량변경) 리스트를 반환한다.

    순서는 각 파일의 원래 행 순서를 유지한다(임의 정렬 없음).
    일정변경과 물량변경은 배타적이지 않다 — 둘 다 바뀐 항차는 양쪽에 나온다.
    """
    신규 = [curr[k] for k in curr if k not in prev]
    취소 = [prev[k] for k in prev if k not in curr]

    일정변경 = []
    물량변경 = []
    for key in curr:
        if key not in prev:
            continue
        p, c = prev[key], curr[key]
        if p["출항일"] != c["출항일"] or p["도착일"] != c["도착일"]:
            일정변경.append((p, c))
        if p["화물톤수"] != c["화물톤수"]:
            물량변경.append((p, c))

    return 신규, 취소, 일정변경, 물량변경


def format_schedule_change(p, c):
    parts = []
    if p["출항일"] != c["출항일"]:
        n, 방향 = diff_days(p["출항일"], c["출항일"])
        parts.append(f"출항일 {p['출항일']} → {c['출항일']} ({n}일 {방향})")
    if p["도착일"] != c["도착일"]:
        n, 방향 = diff_days(p["도착일"], c["도착일"])
        parts.append(f"도착일 {p['도착일']} → {c['도착일']} ({n}일 {방향})")
    return "; ".join(parts)


def build_comparison_table(신규, 취소, 일정변경, 물량변경):
    lines = ["# 스케줄 변경 비교표", ""]

    if not (신규 or 취소 or 일정변경 or 물량변경):
        lines.append("이번주 변경사항 없음.")
        return "\n".join(lines) + "\n"

    lines.append("## 신규")
    if 신규:
        lines.append("| 선명 | 항차 | 출항일 | 도착일 | 화물톤수 |")
        lines.append("|---|---|---|---|---|")
        for v in 신규:
            lines.append(
                f"| {v['선명']} | {v['항차']} | {v['출항일']} | {v['도착일']} | {v['화물톤수_원본']} |"
            )
    else:
        lines.append("해당 없음")
    lines.append("")

    lines.append("## 취소")
    if 취소:
        lines.append("| 선명 | 항차 | 출항일(전주) | 도착일(전주) | 화물톤수(전주) |")
        lines.append("|---|---|---|---|---|")
        for v in 취소:
            lines.append(
                f"| {v['선명']} | {v['항차']} | {v['출항일']} | {v['도착일']} | {v['화물톤수_원본']} |"
            )
    else:
        lines.append("해당 없음")
    lines.append("")

    lines.append("## 일정 변경")
    if 일정변경:
        lines.append("| 선명 | 항차 | 전주 출항일 | 금주 출항일 | 전주 도착일 | 금주 도착일 |")
        lines.append("|---|---|---|---|---|---|")
        for p, c in 일정변경:
            lines.append(
                f"| {c['선명']} | {c['항차']} | {p['출항일']} | {c['출항일']} | {p['도착일']} | {c['도착일']} |"
            )
    else:
        lines.append("해당 없음")
    lines.append("")

    lines.append("## 물량 변경")
    if 물량변경:
        lines.append("| 선명 | 항차 | 전주 화물톤수 | 금주 화물톤수 |")
        lines.append("|---|---|---|---|")
        for p, c in 물량변경:
            lines.append(
                f"| {c['선명']} | {c['항차']} | {p['화물톤수_원본']} | {c['화물톤수_원본']} |"
            )
    else:
        lines.append("해당 없음")
    lines.append("")

    return "\n".join(lines) + "\n"


def build_notice_draft(신규, 취소, 일정변경, 물량변경, 오늘):
    제목 = f"[스케줄 변경 안내] {오늘} 기준 주간 항차 변경사항"
    lines = [f"제목: {제목}", "", "안녕하십니까,", "금주 스케줄 변경사항을 안내드립니다.", ""]

    if not (신규 or 취소 or 일정변경 or 물량변경):
        lines.append("이번주 변경사항 없음.")
        lines.append("")
        lines.append("이상입니다. 감사합니다.")
        return "\n".join(lines) + "\n"

    if 신규:
        lines.append("[신규 항차]")
        for v in 신규:
            lines.append(
                f"- {v['선명']} {v['항차']}: 출항 {v['출항일']} / 도착 {v['도착일']} / "
                f"화물 {v['화물톤수_원본']}톤 (변경 사유: __________)"
            )
        lines.append("")

    if 취소:
        lines.append("[취소 항차]")
        for v in 취소:
            lines.append(
                f"- {v['선명']} {v['항차']}: 기존 출항 {v['출항일']} / 도착 {v['도착일']} "
                f"(변경 사유: __________)"
            )
        lines.append("")

    if 일정변경:
        lines.append("[일정 변경]")
        for p, c in 일정변경:
            lines.append(
                f"- {c['선명']} {c['항차']}: {format_schedule_change(p, c)} "
                f"(변경 사유: __________)"
            )
        lines.append("")

    if 물량변경:
        lines.append("[물량 변경]")
        for p, c in 물량변경:
            lines.append(
                f"- {c['선명']} {c['항차']}: 화물톤수 {p['화물톤수_원본']}톤 → "
                f"{c['화물톤수_원본']}톤 (변경 사유: __________)"
            )
        lines.append("")

    lines.append("이상입니다. 확인 부탁드립니다.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(
        description="전주/금주 스케줄 CSV를 비교해 변경 비교표와 국문 공지문 초안을 만든다."
    )
    parser.add_argument("prev_file", type=Path, help="전주 스케줄 CSV 경로")
    parser.add_argument("curr_file", type=Path, help="금주 스케줄 CSV 경로")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path.cwd(),
        help="결과 파일을 저장할 디렉터리 (기본값: 현재 작업 디렉터리)",
    )
    args = parser.parse_args()

    prev = load_voyages(args.prev_file)
    curr = load_voyages(args.curr_file)

    신규, 취소, 일정변경, 물량변경 = compare_voyages(prev, curr)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.curr_file.stem
    오늘 = datetime.now().strftime(DATE_FORMAT)

    table_path = args.out_dir / f"비교표_{stem}.md"
    notice_path = args.out_dir / f"공지문_초안_{stem}.txt"

    table_path.write_text(
        build_comparison_table(신규, 취소, 일정변경, 물량변경), encoding="utf-8-sig"
    )
    notice_path.write_text(
        build_notice_draft(신규, 취소, 일정변경, 물량변경, 오늘), encoding="utf-8-sig"
    )

    print(f"신규 {len(신규)}건 / 취소 {len(취소)}건 / 일정변경 {len(일정변경)}건 / 물량변경 {len(물량변경)}건")
    print(f"비교표: {table_path}")
    print(f"공지문 초안: {notice_path}")


if __name__ == "__main__":
    main()
