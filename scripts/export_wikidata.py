#!/usr/bin/env python3
"""从 Wikidata SPARQL 端点离线拉取高知名度世界历史人物时空轨迹 JSON。

两阶段 ETL 策略：
1. Stage 1：按 wikibase:sitelinks 降序筛选出有明确生卒年的候选人物（wd:Q5）。
2. Stage 2：按批次通过 VALUES 查询人物标签/简介/国籍以及 P19/P20/P551/P937/P69 地点坐标与起止年份。

默认使用高速 QLever Wikidata 端点（https://qlever.dev/api/wikidata），
也兼容官方 WDQS（https://query.wikidata.org/sparql，会自动注入 hint:Prior hint:rangeSafe true）。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

try:
    from opencc import OpenCC

    _cc = OpenCC("t2s")

    def to_s(text: str | None) -> str:
        return _cc.convert(text).strip() if text else ""
except ImportError:
    print("提示：未安装 opencc-python-reimplemented，将保留原始繁简字符。")

    def to_s(text: str | None) -> str:
        return (text or "").strip()


USER_AGENT = "SameSkyMap-ETL/0.1 (https://github.com/oap/samesky-map)"
YEAR_RE = re.compile(r"^(-?\d+)-")
WKT_POINT_RE = re.compile(
    r"POINT\(\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*\)", re.IGNORECASE
)
PAREN_RE = re.compile(r"[（(][^）)]*[）)]")

ERA_NORMALIZE: dict[str, str] = {
    "美利坚合众国": "美国",
    "法兰西王国": "法国",
    "法兰西第一共和国": "法国",
    "法兰西第二共和国": "法国",
    "法兰西第三共和国": "法国",
    "法兰西第四共和国": "法国",
    "法兰西第五共和国": "法国",
    "法兰西第一帝国": "法国",
    "法兰西第二帝国": "法国",
    "波旁复辟": "法国",
    "七月王朝": "法国",
    "大不列颠王国": "英国",
    "大不列颠及爱尔兰联合王国": "英国",
    "大不列颠及北爱尔兰联合王国": "英国",
    "英格兰王国": "英国",
    "苏格兰王国": "英国",
    "德意志帝国": "德国",
    "德意志邦联": "德国",
    "德意志联邦共和国": "德国",
    "普鲁士王国": "德国",
    "魏玛共和国": "德国",
    "纳粹德国": "德国",
    "神圣罗马帝国": "德国",
    "俄罗斯帝国": "俄国",
    "俄罗斯苏维埃联邦社会主义共和国": "俄国",
    "苏联": "俄国",
    "苏维埃社会主义共和国联盟": "俄国",
    "俄罗斯沙皇国": "俄国",
    "俄罗斯": "俄国",
    "意大利王国": "意大利",
    "意大利共和国": "意大利",
    "西班牙帝国": "西班牙",
    "西班牙王国": "西班牙",
    "奥地利帝国": "奥地利",
    "奥匈帝国": "奥地利",
    "奥地利大公国": "奥地利",
    "哈布斯堡君主国": "奥地利",
    "波兰第二共和国": "波兰",
    "波兰立陶宛联邦": "波兰",
    "波兰王国": "波兰",
    "古罗马": "古罗马",
    "罗马共和国": "古罗马",
    "罗马帝国": "古罗马",
    "西罗马帝国": "古罗马",
    "东罗马帝国": "拜占庭",
    "拜占庭帝国": "拜占庭",
    "古典雅典": "古希腊",
    "古希腊": "古希腊",
    "马其顿王国": "古希腊",
    "希腊王国": "希腊",
    "古埃及": "古埃及",
    "托勒密王国": "古埃及",
    "荷兰共和国": "荷兰",
    "荷兰王国": "荷兰",
    "瑞典王国": "瑞典",
    "挪威王国": "挪威",
    "丹麦王国": "丹麦",
    "葡萄牙王国": "葡萄牙",
    "大日本帝国": "日本",
    "日本国": "日本",
    "江户幕府": "日本",
    "大韩民国": "韩国",
    "朝鲜王朝": "朝鲜",
    "大明": "中国",
    "明朝": "中国",
    "大清": "中国",
    "清朝": "中国",
    "唐朝": "中国",
    "宋朝": "中国",
    "北宋": "中国",
    "南宋": "中国",
    "汉朝": "中国",
    "中华人民共和国": "中国",
    "中华民国": "中国",
    "英属印度": "印度",
    "莫卧儿帝国": "印度",
    "奥斯曼帝国": "奥斯曼",
    "波斯帝国": "波斯",
    "阿契美尼德帝国": "波斯",
    "阿拉伯帝国": "阿拉伯",
    "阿拔斯王朝": "阿拉伯",
    "佛罗伦萨共和国": "意大利",
    "威尼斯共和国": "意大利",
    "教皇国": "意大利",
}

PROP_PRIORITY = {
    "work": 0,
    "education": 1,
    "residence": 2,
    "birth": 3,
    "death": 4,
}


def run_sparql(endpoint: str, query: str, retries: int = 3, timeout: int = 45) -> list[dict]:
    """向 SPARQL 端点发起 POST 查询并带指数退避重试。"""
    payload = urllib.parse.urlencode({"query": query}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Accept": "application/sparql-results+json",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("results", {}).get("bindings", [])
        except urllib.error.HTTPError as err:
            last_err = err
            if err.code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = 2 ** attempt
                print(f"  [重试 {attempt}/{retries}] HTTP {err.code}，等待 {wait}s...")
                time.sleep(wait)
                continue
            body = err.read().decode("utf-8", errors="ignore")[:300]
            raise RuntimeError(f"SPARQL HTTP {err.code}: {body}") from err
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            last_err = err
            if attempt < retries:
                wait = 2 ** attempt
                print(f"  [重试 {attempt}/{retries}] {err}，等待 {wait}s...")
                time.sleep(wait)
                continue
            raise RuntimeError(f"SPARQL 请求失败: {err}") from err
    raise RuntimeError(f"SPARQL 请求失败: {last_err}")


def parse_iso_year(binding: dict | None) -> int | None:
    """解析 SPARQL 日期字面量年份，排除 0 年与不合理年份。"""
    if not binding or binding.get("type") != "literal":
        return None
    val = binding.get("value", "")
    match = YEAR_RE.match(val)
    if not match:
        return None
    year = int(match.group(1))
    if year == 0 or year < -3000 or year > 2025:
        return None
    return year


def parse_wkt_point(binding: dict | None) -> tuple[float, float] | None:
    """解析 WKT POINT(lng lat) 返回 (lat, lng)。"""
    if not binding:
        return None
    match = WKT_POINT_RE.search(binding.get("value", ""))
    if not match:
        return None
    lng = float(match.group(1))
    lat = float(match.group(2))
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return round(lat, 4), round(lng, 4)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """计算两点间球面距离（公里）。"""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def pick_label(
    zh_hans: str | None, zh: str | None, en: str | None
) -> tuple[str, bool]:
    """按 zh-hans -> to_s(zh) -> en 顺序选取名称，返回 (名称, 是否为中文)。"""
    if zh_hans and zh_hans.strip():
        return to_s(zh_hans), True
    if zh and zh.strip():
        return to_s(zh), True
    if en and en.strip():
        return en.strip(), False
    return "", False


def make_short(name: str) -> str:
    """提取用于地图头像圆圈的单字。"""
    clean = PAREN_RE.sub("", name).strip()
    if not clean:
        return "?"
    if "·" in clean:
        parts = [seg.strip() for seg in clean.split("·") if seg.strip()]
        if parts:
            return parts[-1][0]
    if all(ord(ch) < 128 for ch in clean):
        words = [w for w in clean.split() if w]
        if words:
            return words[-1][0].upper()
    return clean[0]


def normalize_era(raw_era: str, birth: int) -> str:
    """将冗长的历史国名归一化为适合下拉筛选的简洁地区/朝代名。"""
    cleaned = PAREN_RE.sub("", to_s(raw_era)).strip()
    if cleaned in ERA_NORMALIZE:
        return ERA_NORMALIZE[cleaned]
    if cleaned:
        return cleaned
    return "古代世界" if birth < 500 else "世界"


def fetch_candidates(
    endpoint: str, min_sitelinks: int, limit: int
) -> list[dict]:
    """Stage 1：按 wikibase:sitelinks 拉取有明确生卒年的候选人物 QID。"""
    is_wdqs = "query.wikidata.org" in endpoint
    range_hint = "  hint:Prior hint:rangeSafe true .\n" if is_wdqs else ""
    candidate_limit = max(limit * 4, 500)

    if is_wdqs:
        query = f"""
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX hint: <http://www.bigdata.com/queryHints#>
SELECT ?item ?sitelinks ?birth ?death WHERE {{
  ?item wikibase:sitelinks ?sitelinks .
{range_hint}  FILTER(?sitelinks >= {min_sitelinks})
  ?item wdt:P31 wd:Q5 ;
        wdt:P569 ?birth ;
        wdt:P570 ?death .
}}
ORDER BY DESC(?sitelinks)
LIMIT {candidate_limit}
"""
    else:
        query = f"""
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
SELECT ?item ?sitelinks ?birth ?death WHERE {{
  ?item wdt:P31 wd:Q5 ;
        wikibase:sitelinks ?sitelinks ;
        wdt:P569 ?birth ;
        wdt:P570 ?death .
  FILTER(?sitelinks >= {min_sitelinks})
}}
ORDER BY DESC(?sitelinks)
LIMIT {candidate_limit}
"""

    print(
        f"Stage 1：向 {endpoint} 查询 sitelinks >= {min_sitelinks} 的候选人物（上限 {candidate_limit} 行）..."
    )
    rows = run_sparql(endpoint, query)
    print(f"  收到原始记录 {len(rows)} 行")

    grouped: dict[str, dict] = {}
    for row in rows:
        item_uri = row.get("item", {}).get("value", "")
        if not item_uri.endswith(tuple("0123456789")) or "/Q" not in item_uri:
            continue
        qid = item_uri.rsplit("/", 1)[-1]
        try:
            sitelinks = int(row["sitelinks"]["value"])
        except (KeyError, ValueError):
            continue
        birth = parse_iso_year(row.get("birth"))
        death = parse_iso_year(row.get("death"))
        if birth is None or death is None:
            continue
        entry = grouped.setdefault(
            qid, {"qid": qid, "sitelinks": sitelinks, "births": [], "deaths": []}
        )
        if sitelinks > entry["sitelinks"]:
            entry["sitelinks"] = sitelinks
        entry["births"].append(birth)
        entry["deaths"].append(death)

    candidates = []
    for entry in grouped.values():
        birth = int(round(median(entry["births"])))
        death = int(round(median(entry["deaths"])))
        span = death - birth
        if birth == 0 or death == 0 or span < 15 or span > 115 or death > 2025:
            continue
        candidates.append(
            {
                "qid": entry["qid"],
                "sitelinks": entry["sitelinks"],
                "birth": birth,
                "death": death,
            }
        )

    candidates.sort(key=lambda x: (-x["sitelinks"], x["birth"]))
    target_pool = max(int(limit * 1.4), limit + 20)
    print(f"  清洗去重后有效候选 {len(candidates)} 人，选取前 {min(len(candidates), target_pool)} 人做 Stage 2 富化")
    return candidates[:target_pool]


def enrich_batch(endpoint: str, qids: list[str]) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    """Stage 2：批量获取人物元数据（标签/简介/国籍）与时空地点坐标。"""
    values_str = " ".join(f"wd:{qid}" for qid in qids)

    meta_query = f"""
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX schema: <http://schema.org/>
SELECT ?item ?labelZhHans ?labelZh ?labelEn ?descZhHans ?descZh ?descEn ?countryZhHans ?countryZh ?countryEn WHERE {{
  VALUES ?item {{ {values_str} }}
  OPTIONAL {{ ?item rdfs:label ?labelZhHans . FILTER(LANG(?labelZhHans) = "zh-hans") }}
  OPTIONAL {{ ?item rdfs:label ?labelZh . FILTER(LANG(?labelZh) = "zh") }}
  OPTIONAL {{ ?item rdfs:label ?labelEn . FILTER(LANG(?labelEn) = "en") }}
  OPTIONAL {{ ?item schema:description ?descZhHans . FILTER(LANG(?descZhHans) = "zh-hans") }}
  OPTIONAL {{ ?item schema:description ?descZh . FILTER(LANG(?descZh) = "zh") }}
  OPTIONAL {{ ?item schema:description ?descEn . FILTER(LANG(?descEn) = "en") }}
  OPTIONAL {{
    ?item wdt:P27 ?country .
    OPTIONAL {{ ?country rdfs:label ?countryZhHans . FILTER(LANG(?countryZhHans) = "zh-hans") }}
    OPTIONAL {{ ?country rdfs:label ?countryZh . FILTER(LANG(?countryZh) = "zh") }}
    OPTIONAL {{ ?country rdfs:label ?countryEn . FILTER(LANG(?countryEn) = "en") }}
  }}
}}
"""
    meta_rows = run_sparql(endpoint, meta_query)
    meta_map: dict[str, dict] = defaultdict(
        lambda: {
            "label_zh_hans": None,
            "label_zh": None,
            "label_en": None,
            "desc_zh_hans": None,
            "desc_zh": None,
            "desc_en": None,
            "countries_zh": [],
            "countries_en": [],
        }
    )
    for row in meta_rows:
        qid = row["item"]["value"].rsplit("/", 1)[-1]
        m = meta_map[qid]
        for field, key in (
            ("labelZhHans", "label_zh_hans"),
            ("labelZh", "label_zh"),
            ("labelEn", "label_en"),
            ("descZhHans", "desc_zh_hans"),
            ("descZh", "desc_zh"),
            ("descEn", "desc_en"),
        ):
            if not m[key] and field in row:
                m[key] = row[field]["value"]
        c_zh, is_zh = pick_label(
            row.get("countryZhHans", {}).get("value"),
            row.get("countryZh", {}).get("value"),
            None,
        )
        if is_zh and c_zh and c_zh not in m["countries_zh"]:
            m["countries_zh"].append(c_zh)
        c_en = row.get("countryEn", {}).get("value")
        if c_en and c_en not in m["countries_en"]:
            m["countries_en"].append(c_en)

    place_query = f"""
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX p: <http://www.wikidata.org/prop/>
PREFIX ps: <http://www.wikidata.org/prop/statement/>
PREFIX pq: <http://www.wikidata.org/prop/qualifier/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?item ?prop ?placeLabelZhHans ?placeLabelZh ?placeLabelEn ?coord ?start ?end WHERE {{
  VALUES ?item {{ {values_str} }}
  {{
    ?item p:P19 ?st . ?st ps:P19 ?place . BIND("birth" AS ?prop)
  }} UNION {{
    ?item p:P20 ?st . ?st ps:P20 ?place . BIND("death" AS ?prop)
  }} UNION {{
    ?item p:P551 ?st . ?st ps:P551 ?place . BIND("residence" AS ?prop)
  }} UNION {{
    ?item p:P937 ?st . ?st ps:P937 ?place . BIND("work" AS ?prop)
  }} UNION {{
    ?item p:P69 ?st . ?st ps:P69 ?place . BIND("education" AS ?prop)
  }}
  ?place wdt:P625 ?coord .
  OPTIONAL {{ ?st pq:P580 ?start . }}
  OPTIONAL {{ ?st pq:P582 ?end . }}
  OPTIONAL {{ ?place rdfs:label ?placeLabelZhHans . FILTER(LANG(?placeLabelZhHans) = "zh-hans") }}
  OPTIONAL {{ ?place rdfs:label ?placeLabelZh . FILTER(LANG(?placeLabelZh) = "zh") }}
  OPTIONAL {{ ?place rdfs:label ?placeLabelEn . FILTER(LANG(?placeLabelEn) = "en") }}
}}
"""
    place_rows = run_sparql(endpoint, place_query)
    places_map: dict[str, list[dict]] = defaultdict(list)
    for row in place_rows:
        qid = row["item"]["value"].rsplit("/", 1)[-1]
        coords = parse_wkt_point(row.get("coord"))
        if not coords:
            continue
        place_name, is_zh = pick_label(
            row.get("placeLabelZhHans", {}).get("value"),
            row.get("placeLabelZh", {}).get("value"),
            row.get("placeLabelEn", {}).get("value"),
        )
        if not place_name:
            continue
        places_map[qid].append(
            {
                "prop": row["prop"]["value"],
                "place": place_name,
                "is_zh": is_zh,
                "lat": coords[0],
                "lng": coords[1],
                "start": parse_iso_year(row.get("start")),
                "end": parse_iso_year(row.get("end")),
            }
        )

    return meta_map, places_map


def _note_for_prop(prop: str, place: str) -> str:
    if prop == "work":
        return f"工作于{place}"
    if prop == "education":
        return f"求学于{place}"
    if prop == "residence":
        return f"居于{place}"
    if prop == "death":
        return f"逝世于{place}"
    return f"出生于{place}"


def _pick_best_place(items: list[dict]) -> dict | None:
    if not items:
        return None
    # 优先选择有中文名且名称更具体的记录
    return sorted(
        items,
        key=lambda x: (0 if x["is_zh"] else 1, -len(x["place"]) if x["is_zh"] else 0),
    )[0]


def _append_or_merge(timeline: list[dict], seg: dict) -> None:
    if seg["end"] < seg["start"]:
        return
    if timeline:
        prev = timeline[-1]
        same_place = (
            prev["place"] == seg["place"]
            or haversine_km(prev["lat"], prev["lng"], seg["lat"], seg["lng"]) < 5.0
        )
        if same_place and seg["start"] <= prev["end"] + 1:
            prev["end"] = max(prev["end"], seg["end"])
            return
    timeline.append(seg)


def build_world_timeline(
    places: list[dict], birth: int, death: int, desc: str
) -> list[dict]:
    """将 Wikidata 离散地点记录整理为连续覆盖 [birth, death] 的 timeline。"""
    if not places:
        return []

    births = [p for p in places if p["prop"] == "birth"]
    deaths = [p for p in places if p["prop"] == "death"]
    mids = [p for p in places if p["prop"] in ("work", "education", "residence")]

    birth_place = _pick_best_place(births) or _pick_best_place(mids) or _pick_best_place(deaths)
    death_place = _pick_best_place(deaths)
    if not birth_place:
        return []

    # 筛选有起止年份的中间活动记录
    dated_raw = []
    undated_mids = []
    for p in mids:
        sy = p["start"]
        ey = p["end"]
        if sy is None and ey is not None and birth <= ey <= death:
            sy = ey
        if sy is not None and birth <= sy <= death:
            if ey is None or ey < sy or ey > death:
                ey = sy
            dated_raw.append(
                {
                    "start": sy,
                    "end": ey,
                    "prop": p["prop"],
                    "place": p["place"],
                    "is_zh": p["is_zh"],
                    "lat": p["lat"],
                    "lng": p["lng"],
                }
            )
        else:
            undated_mids.append(p)

    # 过滤掉横跨一生的笼统 residence（当存在其他更具体记录时）
    non_lifespan = [
        r for r in dated_raw if not (r["prop"] == "residence" and r["start"] == birth and r["end"] == death)
    ]
    has_other_location = bool(
        non_lifespan
        or (
            death_place
            and haversine_km(birth_place["lat"], birth_place["lng"], death_place["lat"], death_place["lng"]) > 15.0
        )
        or any(
            haversine_km(birth_place["lat"], birth_place["lng"], u["lat"], u["lng"]) > 15.0
            for u in undated_mids
        )
    )
    dated_mid = non_lifespan if (non_lifespan or has_other_location) else dated_raw

    # 按 start 升序、跨度短、work/education 优先去重
    dated_mid.sort(
        key=lambda r: (
            r["start"],
            r["end"] - r["start"],
            PROP_PRIORITY.get(r["prop"], 9),
            0 if r["is_zh"] else 1,
        )
    )
    dedup_mid: list[dict] = []
    for r in dated_mid:
        if dedup_mid and dedup_mid[-1]["start"] == r["start"]:
            continue
        dedup_mid.append(r)

    # 无带年份中间记录时，尝试插入一个有明显位移的无年份主要工作/居住地
    if not dedup_mid and (death - birth) >= 25:
        candidates_mid = [
            u
            for u in undated_mids
            if u["prop"] in ("work", "residence")
            and haversine_km(birth_place["lat"], birth_place["lng"], u["lat"], u["lng"]) > 15.0
            and (
                not death_place
                or haversine_km(death_place["lat"], death_place["lng"], u["lat"], u["lng"]) > 15.0
            )
        ]
        if candidates_mid:
            candidates_mid.sort(
                key=lambda u: (0 if u["prop"] == "work" else 1, 0 if u["is_zh"] else 1)
            )
            best_mid = candidates_mid[0]
            mid_start = birth + max(18, (death - birth) // 3)
            mid_end = death - 1 if (
                death_place
                and haversine_km(death_place["lat"], death_place["lng"], best_mid["lat"], best_mid["lng"]) > 15.0
            ) else death
            if mid_start <= mid_end:
                dedup_mid.append(
                    {
                        "start": mid_start,
                        "end": mid_end,
                        "prop": best_mid["prop"],
                        "place": best_mid["place"],
                        "lat": best_mid["lat"],
                        "lng": best_mid["lng"],
                        "note_override": "主要工作/活动地（Wikidata 无确切起止年份）",
                    }
                )

    short_desc = desc.strip() if desc else ""
    if len(short_desc) > 22:
        short_desc = short_desc[:22] + "…"
    desc_suffix = f" · {short_desc}" if short_desc else ""

    timeline: list[dict] = []

    if not dedup_mid:
        if death_place and haversine_km(
            birth_place["lat"], birth_place["lng"], death_place["lat"], death_place["lng"]
        ) > 15.0 and death > birth:
            mid_year = birth + (death - birth) // 2
            timeline.append(
                {
                    "start": birth,
                    "end": mid_year,
                    "place": birth_place["place"],
                    "lat": birth_place["lat"],
                    "lng": birth_place["lng"],
                    "note": f"出生于{birth_place['place']}{desc_suffix}",
                }
            )
            timeline.append(
                {
                    "start": mid_year + 1,
                    "end": death,
                    "place": death_place["place"],
                    "lat": death_place["lat"],
                    "lng": death_place["lng"],
                    "note": f"晚年/逝世于{death_place['place']}",
                }
            )
        else:
            timeline.append(
                {
                    "start": birth,
                    "end": death,
                    "place": birth_place["place"],
                    "lat": birth_place["lat"],
                    "lng": birth_place["lng"],
                    "note": f"生平主要关联地：{birth_place['place']}{desc_suffix}",
                }
            )
        return timeline

    # 出生年 -> 第一条有年份记录前一年
    first_start = dedup_mid[0]["start"]
    if first_start > birth:
        _append_or_merge(
            timeline,
            {
                "start": birth,
                "end": first_start - 1,
                "place": birth_place["place"],
                "lat": birth_place["lat"],
                "lng": birth_place["lng"],
                "note": f"出生于{birth_place['place']}{desc_suffix}",
            },
        )

    # 串联所有中间记录
    for idx, seg in enumerate(dedup_mid):
        next_start = dedup_mid[idx + 1]["start"] if idx + 1 < len(dedup_mid) else death + 1
        seg_end = next_start - 1
        if seg_end < seg["start"]:
            continue
        note = seg.get("note_override") or _note_for_prop(seg["prop"], seg["place"])
        if not timeline and desc_suffix:
            note = f"{note}{desc_suffix}"
        _append_or_merge(
            timeline,
            {
                "start": seg["start"],
                "end": seg_end,
                "place": seg["place"],
                "lat": seg["lat"],
                "lng": seg["lng"],
                "note": note,
            },
        )

    # 若逝世地与最后一段地点明显不同，则在结尾锚定逝世地
    if death_place and timeline:
        last = timeline[-1]
        if haversine_km(last["lat"], last["lng"], death_place["lat"], death_place["lng"]) > 15.0:
            last_raw_end = dedup_mid[-1]["end"]
            if last_raw_end < death:
                new_last_end = max(last["start"], last_raw_end)
                if new_last_end < death:
                    last["end"] = new_last_end
                    timeline.append(
                        {
                            "start": new_last_end + 1,
                            "end": death,
                            "place": death_place["place"],
                            "lat": death_place["lat"],
                            "lng": death_place["lng"],
                            "note": f"晚年/逝世于{death_place['place']}",
                        }
                    )
                else:
                    last["end"] = death - 1
                    timeline.append(
                        {
                            "start": death,
                            "end": death,
                            "place": death_place["place"],
                            "lat": death_place["lat"],
                            "lng": death_place["lng"],
                            "note": f"逝世于{death_place['place']}",
                        }
                    )
            elif last["start"] < death:
                last["end"] = death - 1
                timeline.append(
                    {
                        "start": death,
                        "end": death,
                        "place": death_place["place"],
                        "lat": death_place["lat"],
                        "lng": death_place["lng"],
                        "note": f"逝世于{death_place['place']}",
                    }
                )

    return timeline


def main() -> None:
    parser = argparse.ArgumentParser(
        description="从 Wikidata SPARQL 离线导出 samesky-map 世界历史人物 JSON"
    )
    parser.add_argument(
        "--endpoint",
        default="https://qlever.dev/api/wikidata",
        help="SPARQL 端点（默认 QLever；也可填 https://query.wikidata.org/sparql）",
    )
    parser.add_argument(
        "--min-sitelinks",
        type=int,
        default=80,
        help="维基百科语言版本词条数阈值（wikibase:sitelinks）",
    )
    parser.add_argument("--limit", type=int, default=150, help="最终导出人数上限")
    parser.add_argument("--batch-size", type=int, default=35, help="Stage 2 每批查询的 QID 数")
    parser.add_argument("--sleep", type=float, default=0.4, help="批次之间的礼貌间隔（秒）")
    parser.add_argument("--out", default="docs/data/world_people.json", help="输出 JSON 路径")
    args = parser.parse_args()

    candidates = fetch_candidates(args.endpoint, args.min_sitelinks, args.limit)
    if not candidates:
        raise SystemExit("未获取到任何候选人物。")

    results: list[dict] = []
    skipped_no_coords = 0
    skipped_no_name = 0

    total_batches = (len(candidates) + args.batch_size - 1) // args.batch_size
    for i in range(0, len(candidates), args.batch_size):
        if len(results) >= args.limit:
            break
        batch = candidates[i : i + args.batch_size]
        batch_no = i // args.batch_size + 1
        qids = [c["qid"] for c in batch]
        print(f"Stage 2 [{batch_no}/{total_batches}]：富化 {len(qids)} 位人物...")

        meta_map, places_map = enrich_batch(args.endpoint, qids)
        for c in batch:
            if len(results) >= args.limit:
                break
            qid = c["qid"]
            m = meta_map.get(qid, {})
            name, _ = pick_label(m.get("label_zh_hans"), m.get("label_zh"), m.get("label_en"))
            if not name:
                skipped_no_name += 1
                continue
            desc, _ = pick_label(m.get("desc_zh_hans"), m.get("desc_zh"), m.get("desc_en"))
            raw_country = (
                m.get("countries_zh", [None])[0]
                if m.get("countries_zh")
                else (m.get("countries_en", [None])[0] if m.get("countries_en") else "")
            )
            era = normalize_era(raw_country or "", c["birth"])
            timeline = build_world_timeline(places_map.get(qid, []), c["birth"], c["death"], desc)
            if not timeline:
                skipped_no_coords += 1
                continue

            results.append(
                {
                    "id": f"wd_{qid}",
                    "qid": qid,
                    "source": "wikidata",
                    "sitelinks": c["sitelinks"],
                    "name": name,
                    "short": make_short(name),
                    "era": era,
                    "birth": c["birth"],
                    "death": c["death"],
                    "timeline": timeline,
                }
            )

        if batch_no < total_batches and len(results) < args.limit and args.sleep > 0:
            time.sleep(args.sleep)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    sitelink_vals = [p["sitelinks"] for p in results]
    era_top = Counter(p["era"] for p in results).most_common(12)
    print(f"\n导出完成：共 {len(results)} 位世界历史人物 -> {out_path}")
    print(f"  跳过：无名称 {skipped_no_name}，无有效坐标 {skipped_no_coords}")
    if sitelink_vals:
        print(f"  sitelinks 范围：{min(sitelink_vals)} – {max(sitelink_vals)}")
    print(f"  主要地区/朝代：{era_top}")
    print("  示例前 10 位：")
    for p in results[:10]:
        print(
            f"    {p['id']} | {p['name']} ({p['short']}) | {p['era']} | "
            f"{p['birth']}..{p['death']} | sl={p['sitelinks']} | segs={len(p['timeline'])}"
        )


if __name__ == "__main__":
    main()
