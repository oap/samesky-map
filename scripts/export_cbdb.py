import argparse
import gzip
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

try:
    from opencc import OpenCC

    cc = OpenCC("t2s")

    def to_s(text: str | None) -> str:
        return cc.convert(text) if text else ""
except ImportError:
    print("提示：未安装 opencc-python-reimplemented，将保留繁体输出。")

    def to_s(text: str | None) -> str:
        return text or ""


PAREN_RE = re.compile(r"[（(][^）)]*[）)]")


def fetch_candidates(
    conn: sqlite3.Connection,
    min_dated: int,
    min_places: int,
    limit: int,
) -> list[sqlite3.Row]:
    """批量筛选生卒年完整、有明确迁徙轨迹的历史人物候选集"""
    sql = """
    WITH valid_people AS (
        SELECT
            b.c_personid,
            b.c_name_chn,
            b.c_birthyear,
            b.c_deathyear,
            COALESCE(d.c_dynasty_chn, '未知') AS dynasty
        FROM BIOG_MAIN b
        LEFT JOIN DYNASTIES d ON b.c_dy = d.c_dy
        WHERE b.c_birthyear IS NOT NULL AND b.c_birthyear != 0
          AND b.c_deathyear IS NOT NULL AND b.c_deathyear != 0
          AND b.c_deathyear > b.c_birthyear
          AND (b.c_deathyear - b.c_birthyear) BETWEEN 15 AND 110
          AND b.c_name_chn IS NOT NULL AND b.c_name_chn != ''
    ),
    geo_recs AS (
        SELECT
            ba.c_personid,
            ba.c_addr_id,
            CASE WHEN ba.c_firstyear BETWEEN vp.c_birthyear AND vp.c_deathyear THEN 1 ELSE 0 END AS is_dated
        FROM BIOG_ADDR_DATA ba
        JOIN valid_people vp ON ba.c_personid = vp.c_personid
        JOIN ADDR_CODES a ON ba.c_addr_id = a.c_addr_id
        WHERE a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0

        UNION ALL

        SELECT
            po.c_personid,
            pa.c_addr_id,
            CASE WHEN po.c_firstyear BETWEEN vp.c_birthyear AND vp.c_deathyear THEN 1 ELSE 0 END AS is_dated
        FROM POSTED_TO_OFFICE_DATA po
        JOIN valid_people vp ON po.c_personid = vp.c_personid
        JOIN POSTED_TO_ADDR_DATA pa ON po.c_posting_id = pa.c_posting_id
        JOIN ADDR_CODES a ON pa.c_addr_id = a.c_addr_id
        WHERE a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0

        UNION ALL

        SELECT
            e.c_personid,
            ea.c_addr_id,
            CASE WHEN e.c_year BETWEEN vp.c_birthyear AND vp.c_deathyear THEN 1 ELSE 0 END AS is_dated
        FROM EVENTS_DATA e
        JOIN valid_people vp ON e.c_personid = vp.c_personid
        JOIN EVENTS_ADDR ea
          ON e.c_personid = ea.c_personid
         AND e.c_sequence = ea.c_sequence
         AND e.c_event_code = ea.c_event_code
        JOIN ADDR_CODES a ON ea.c_addr_id = a.c_addr_id
        WHERE a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0
    ),
    stats AS (
        SELECT
            c_personid,
            COUNT(*) AS total_geo,
            COUNT(DISTINCT c_addr_id) AS distinct_places,
            SUM(is_dated) AS dated_cnt
        FROM geo_recs
        GROUP BY c_personid
        HAVING distinct_places >= ? AND dated_cnt >= ?
    )
    SELECT
        vp.c_personid,
        vp.c_name_chn,
        vp.c_birthyear,
        vp.c_deathyear,
        vp.dynasty,
        s.total_geo,
        s.distinct_places,
        s.dated_cnt
    FROM valid_people vp
    JOIN stats s ON vp.c_personid = s.c_personid
    ORDER BY s.dated_cnt DESC, s.distinct_places DESC, s.total_geo DESC
    """
    params: list[int] = [min_places, min_dated]
    if limit > 0:
        sql += "\n    LIMIT ?"
        params.append(limit * 2)
    return conn.execute(sql, params).fetchall()


def fetch_all_records(
    conn: sqlite3.Connection, person_ids: list[int], chunk_size: int = 900
) -> dict[int, list[dict]]:
    """分批提取所有候选人物的居住、任官与事件时空记录（避免 N+1 查询）"""
    records_map: dict[int, list[dict]] = defaultdict(list)

    for i in range(0, len(person_ids), chunk_size):
        chunk = person_ids[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        sql = f"""
        SELECT
            ba.c_personid  AS person_id,
            ba.c_addr_type AS addr_type,
            ba.c_firstyear AS start_year,
            ba.c_lastyear  AS end_year,
            a.c_name_chn   AS place,
            a.x_coord      AS lng,
            a.y_coord      AS lat,
            COALESCE(t.c_addr_desc_chn, '居住') AS note
        FROM BIOG_ADDR_DATA ba
        JOIN ADDR_CODES a ON ba.c_addr_id = a.c_addr_id
        LEFT JOIN BIOG_ADDR_CODES t ON ba.c_addr_type = t.c_addr_type
        WHERE ba.c_personid IN ({placeholders})
          AND a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0

        UNION ALL

        SELECT
            po.c_personid  AS person_id,
            0              AS addr_type,
            po.c_firstyear AS start_year,
            po.c_lastyear  AS end_year,
            a.c_name_chn   AS place,
            a.x_coord      AS lng,
            a.y_coord      AS lat,
            '任官：' || COALESCE(o.c_office_chn, '未知官职') AS note
        FROM POSTED_TO_OFFICE_DATA po
        JOIN POSTED_TO_ADDR_DATA pa ON po.c_posting_id = pa.c_posting_id
        JOIN ADDR_CODES a ON pa.c_addr_id = a.c_addr_id
        LEFT JOIN OFFICE_CODES o ON po.c_office_id = o.c_office_id
        WHERE po.c_personid IN ({placeholders})
          AND a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0

        UNION ALL

        SELECT
            e.c_personid   AS person_id,
            0              AS addr_type,
            e.c_year       AS start_year,
            e.c_year       AS end_year,
            a.c_name_chn   AS place,
            a.x_coord      AS lng,
            a.y_coord      AS lat,
            COALESCE(ec.c_event_name_chn, '生平事件') AS note
        FROM EVENTS_DATA e
        JOIN EVENTS_ADDR ea
          ON e.c_personid = ea.c_personid
         AND e.c_sequence = ea.c_sequence
         AND e.c_event_code = ea.c_event_code
        JOIN ADDR_CODES a ON ea.c_addr_id = a.c_addr_id
        LEFT JOIN EVENT_CODES ec ON e.c_event_code = ec.c_event_code
        WHERE e.c_personid IN ({placeholders})
          AND a.x_coord IS NOT NULL AND a.y_coord IS NOT NULL
          AND a.x_coord != 0 AND a.y_coord != 0
        """
        rows = conn.execute(sql, chunk * 3).fetchall()
        for r in rows:
            records_map[r["person_id"]].append(
                {
                    "addr_type": r["addr_type"],
                    "start_year": r["start_year"],
                    "end_year": r["end_year"],
                    "place": r["place"],
                    "lng": r["lng"],
                    "lat": r["lat"],
                    "note": r["note"],
                }
            )

    return records_map


def build_continuous_timeline(
    records: list[dict], birth: int, death: int
) -> list[dict]:
    """清洗并补全为连续覆盖 [birth, death] 的 timeline 数组"""
    if not records:
        return []

    # 找一个默认锚点（优先籍贯 c_addr_type == 1，否则取第一条有效坐标）
    anchor = next((r for r in records if r["addr_type"] == 1), records[0])

    # 筛选出落在生卒年范围内的有明确年份的记录
    dated = []
    for r in records:
        sy = r["start_year"]
        if sy is None or sy == 0 or sy < birth or sy > death:
            continue
        ey = r["end_year"]
        if ey is None or ey == 0 or ey < sy or ey > death:
            ey = sy
        dated.append(
            {
                "start": int(sy),
                "end": int(ey),
                "place": to_s(r["place"]),
                "lat": round(float(r["lat"]), 4),
                "lng": round(float(r["lng"]), 4),
                "note": to_s(r["note"]),
            }
        )

    # 若完全没有带年份的记录，则用籍贯铺满一生
    if not dated:
        return [
            {
                "start": birth,
                "end": death,
                "place": to_s(anchor["place"]),
                "lat": round(float(anchor["lat"]), 4),
                "lng": round(float(anchor["lng"]), 4),
                "note": to_s(anchor["note"]) or "籍贯/主要活动地",
            }
        ]

    # 按 start 升序去重（同一年只保留第一条，避免时间轴重叠）
    dated.sort(key=lambda x: (x["start"], x["end"]))
    dedup = []
    for item in dated:
        if dedup and dedup[-1]["start"] == item["start"]:
            continue
        dedup.append(item)

    # 补齐出生年到第一条记录之间的空白
    timeline = []
    if dedup[0]["start"] > birth:
        anchor_place = to_s(anchor["place"])
        timeline.append(
            {
                "start": birth,
                "end": dedup[0]["start"] - 1,
                "place": anchor_place,
                "lat": round(float(anchor["lat"]), 4),
                "lng": round(float(anchor["lng"]), 4),
                "note": f"早年居于{anchor_place}",
            }
        )

    # 串联各段并消除断层与重叠
    for i, seg in enumerate(dedup):
        next_start = dedup[i + 1]["start"] if i + 1 < len(dedup) else death + 1
        seg_end = next_start - 1  # 自然延续到下一次迁徙前一年
        if seg_end < seg["start"]:
            continue

        # 如果与上一段地点完全相同，直接合并时间段
        if timeline and timeline[-1]["place"] == seg["place"]:
            timeline[-1]["end"] = seg_end
        else:
            timeline.append(
                {
                    "start": seg["start"],
                    "end": seg_end,
                    "place": seg["place"],
                    "lat": seg["lat"],
                    "lng": seg["lng"],
                    "note": seg["note"],
                }
            )

    return timeline


def main() -> None:
    parser = argparse.ArgumentParser(
        description="从 CBDB SQLite 批量导出 samesky-map 精选轨迹 JSON（方案 A）"
    )
    parser.add_argument("--db", default="cbdb.db", help="CBDB SQLite 数据库路径")
    parser.add_argument("--out", default="docs/data/people.json", help="输出 JSON 路径")
    parser.add_argument(
        "--min-dated",
        type=int,
        default=1,
        help="生卒年内带年份的地理记录最少条数（默认 1）",
    )
    parser.add_argument(
        "--min-places",
        type=int,
        default=2,
        help="有效坐标不同地点最少个数（默认 2）",
    )
    parser.add_argument(
        "--min-stops",
        type=int,
        default=2,
        help="清洗合并后的 timeline 最少站数（默认 2，确保地图上真实会移动）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="导出人数上限（默认 0 表示导出全部符合条件的人物）",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="输出带缩进的 JSON（默认输出紧凑 JSON 减小体积）",
    )
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    candidates = fetch_candidates(conn, args.min_dated, args.min_places, args.limit)
    print(f"筛选出候选人物 {len(candidates):,} 位，正在批量拉取时空记录...")

    person_ids = [int(r["c_personid"]) for r in candidates]
    records_map = fetch_all_records(conn, person_ids)

    result: list[dict] = []
    skipped_stops = 0
    for row in candidates:
        if args.limit > 0 and len(result) >= args.limit:
            break
        pid = int(row["c_personid"])
        name = to_s(row["c_name_chn"])
        birth = int(row["c_birthyear"])
        death = int(row["c_deathyear"])
        era = to_s(row["dynasty"])

        timeline = build_continuous_timeline(records_map.get(pid, []), birth, death)
        if len(timeline) < args.min_stops:
            skipped_stops += 1
            continue

        clean_name = PAREN_RE.sub("", name).strip()
        short_char = clean_name[-1] if clean_name else (name[-1] if name else "?")

        result.append(
            {
                "id": f"cbdb_{pid}",
                "name": name,
                "short": short_char,
                "era": era,
                "birth": birth,
                "death": death,
                "timeline": timeline,
            }
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if args.pretty:
        payload = json.dumps(result, ensure_ascii=False, indent=2)
    else:
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    raw_bytes = payload.encode("utf-8")
    out_path.write_bytes(raw_bytes)

    gz_bytes = gzip.compress(raw_bytes)
    total_segs = sum(len(p["timeline"]) for p in result)
    era_top = Counter(p["era"] for p in result).most_common(10)

    print(f"导出完成：共 {len(result):,} 位历史人物（{total_segs:,} 段轨迹）-> {out_path}")
    print(f"  过滤合并后站数 < {args.min_stops}：{skipped_stops:,} 人")
    print(f"  文件大小：{len(raw_bytes) / 1024:,.1f} KB（gzip 后约 {len(gz_bytes) / 1024:,.1f} KB）")
    print(f"  主要朝代：{era_top}")


if __name__ == "__main__":
    main()
