#!/usr/bin/env python3
"""aqua-tailwater：淡水池塘养殖尾水“三池两坝”规模核算 + 湖北/广东/江西尾水排放标准达标判定。

纯 Python 标准库，Python 3.8+。

子命令：
  size    按广东《淡水池塘养殖尾水处理技术规范 三池两坝技术》（征求意见稿）式(1)～(5) 核算站点面积、
          最大日处理水量、水力负荷校核、停留时间，并按 5.3 给出三池面积分配和配套数量。
  slope   按池塘长、宽、深、边坡算放坡系数 a（棱台体积 ÷ 水面面积 × 水深）。
  scope   判断一个养殖单位要不要执行某省标准、执行一级还是二级、从哪天起执行。
  check   读水质检测 CSV，按省标逐项判达标，出 Markdown/CSV 报告。

所有限值和公式出处写在 STANDARDS / 源码注释里；征求意见稿不是正式标准，结果只作初步测算。
"""
import argparse
import csv
import io
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_EVEN

__version__ = "0.1.0"

MU = 2000.0 / 3.0  # 1 亩 = 666.67 m²
HM2 = 10000.0       # 1 hm² = 10000 m²

# ---------------------------------------------------------------------------
# 一、排放标准（逐条对照正式文本录入，见 README“数据来源”）
# ---------------------------------------------------------------------------
# 指标键：ss 悬浮物 mg/L；ph；codmn 高锰酸盐指数（广东叫化学需氧量 CODMn）mg/L；tn 总氮 mg/L；tp 总磷 mg/L
ITEM_NAMES = {
    "ph": "pH",
    "ss": "悬浮物(mg/L)",
    "codmn": "高锰酸盐指数/CODMn(mg/L)",
    "tn": "总氮(以N计,mg/L)",
    "tp": "总磷(以P计,mg/L)",
}
ITEM_ORDER = ["ph", "ss", "codmn", "tn", "tp"]

STANDARDS = {
    "hb": {
        "code": "DB42/2330—2024",
        "name": "湖北省水产养殖尾水污染物排放标准",
        "issued": "2024-12-16 发布，2025-01-01 实施",
        "limits": {  # 表1
            "fresh": {
                1: {"ph": ("6", "9"), "ss": "45", "codmn": "15", "tn": "3.0", "tp": "0.4"},
                2: {"ph": ("6", "9"), "ss": "90", "codmn": "25", "tn": "5.0", "tp": "1.0"},
            },
        },
        # 第 6 章只写“单因子评价”，没写修约规则 → GB/T 8170 4.3.1.2 默认全数值比较法
        "compare": "full",
        "scope_note": "第1章：养殖水面 200 亩及以上的连片池塘和单个池塘，以及工厂化养殖等封闭式养殖",
        "dates": {
            "new": "2025-01-01",
            "existing_three_lakes": "2026-01-01",  # 洪湖、梁子湖、斧头湖流域范围内县（市、区）
            "existing_other": "2027-01-01",
        },
    },
    "gd": {
        "code": "DB44/2462—2024",
        "name": "广东省水产养殖尾水排放标准",
        "issued": "2024-02-19 发布，2024-05-01 实施",
        "limits": {
            "fresh": {  # 表1 淡水
                1: {"ph": ("6.0", "9.0"), "ss": "45", "codmn": "15", "tn": "3.0", "tp": "0.4"},
                2: {"ph": ("6.0", "9.0"), "ss": "90", "codmn": "25", "tn": "5.0", "tp": "1.0"},
            },
            "sea": {  # 表2 海水
                1: {"ph": ("6.5", "9.0"), "ss": "40", "codmn": "10", "tn": "3.5", "tp": "0.5"},
                2: {"ph": ("6.5", "9.0"), "ss": "90", "codmn": "20", "tn": "7.0", "tp": "1.5"},
            },
        },
        # 7.1“超过限值的判定为超标”，没写修约 → 全数值比较法
        "compare": "full",
        "scope_note": "第1章：养殖单位养殖水面 30 亩及以上的池塘养殖，以及工厂化养殖等封闭式养殖；小于 30 亩参照执行",
        "dates": {"new": "2024-05-01", "existing": "2026-05-01"},
    },
    "jx": {
        "code": "DB36/1993—2024",
        "name": "江西省水产养殖尾水排放标准",
        "issued": "2024-08-22 发布，2025-02-01 实施",
        "limits": {
            "fresh": {  # 表1
                1: {"ph": ("6", "9"), "ss": "45", "codmn": "15.0", "tn": "3.0", "tp": "0.4"},
                2: {"ph": ("6", "9"), "ss": "90", "codmn": "25.0", "tn": "5.0", "tp": "0.8"},
            },
        },
        # 7.2：测定值与排放限值比较采用 GB/T 8170 规定的修约值比较法
        "compare": "rounded",
        "scope_note": "3.5：规模化池塘养殖＝连片 3.33 hm² 及以上或单个池塘 2 hm² 及以上；设施渔业（工厂化、集约化）不论规模",
        "dates": {"new": "2025-02-01", "existing": "2026-02-01"},
    },
}

NOT_BUILTIN = (
    "其他省（江苏 DB32/4043-2021、上海 DB31/1405-2023、福建 DB35/2160-2023、重庆 DB50/1544-2023、"
    "海南 DB46/475-2023 等）本工具未内置：没有逐条核对原文前不录数。可用 --limits 传自定义 JSON。"
)


def _dec(x):
    return Decimal(str(x).strip())


def _round_like(value, limit_str):
    """GB/T 8170 修约值比较法：把测定值修约到与限值相同的位数（四舍六入五成双）。"""
    q = Decimal(1).scaleb(_dec(limit_str).as_tuple().exponent)
    return _dec(value).quantize(q, rounding=ROUND_HALF_EVEN)


def judge_item(item, value, limit, mode):
    """返回 (是否达标, 比较用的值字符串)。limit 对 pH 是 (下限, 上限)，其余是上限字符串。"""
    if value is None or str(value).strip() == "":
        return None, ""
    if item == "ph":
        lo, hi = limit
        v = _round_like(value, hi) if mode == "rounded" else _dec(value)
        return (_dec(lo) <= v <= _dec(hi)), str(v)
    v = _round_like(value, limit) if mode == "rounded" else _dec(value)
    return (v <= _dec(limit)), str(v)


def get_limits(prov, grade, water="fresh", custom=None):
    if custom:
        lim = dict(custom["limits"][water][str(grade)])
        lim["ph"] = tuple(str(x) for x in lim["ph"])
        return {k: (v if k == "ph" else str(v)) for k, v in lim.items()}
    std = STANDARDS[prov]
    if water not in std["limits"]:
        raise ValueError("%s 没有%s限值（只有广东标准有海水表2）" % (std["code"], "海水" if water == "sea" else water))
    return std["limits"][water][grade]


# ---------------------------------------------------------------------------
# 二、适用范围与执行级别
# ---------------------------------------------------------------------------
WATER_CLASSES = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5}


def scope(prov, area_mu, connected=True, single_max_mu=None, water_class=None, existing=True,
          three_lakes=False, near_lake_reserve=False, facility=False, unknown_function=False,
          stricter_by_gov=False):
    """判定是否适用、执行几级、起始日期。返回 dict(applicable, grade, start, notes[])。

    area_mu：养殖单位（或连片区）养殖水面，亩；single_max_mu：其中最大单个池塘水面，亩（江西用）。
    water_class：受纳水体 GB 3838 类别 I～V；unknown_function：未明确环境功能。
    """
    std = STANDARDS[prov]
    notes = []
    applicable = True
    if prov == "hb":
        if not facility and area_mu < 200:
            applicable = False
            notes.append("养殖水面 %.1f 亩 < 200 亩，不在 DB42/2330 第1章适用范围内（地方可另有要求）" % area_mu)
    elif prov == "gd":
        if not facility and area_mu < 30:
            applicable = False
            notes.append("养殖水面 %.1f 亩 < 30 亩：第1章写明“参照本文件执行”，按参照处理" % area_mu)
    elif prov == "jx":
        if not facility:
            big_conn = connected and area_mu * MU >= 3.33 * HM2 - 1e-6
            sm = single_max_mu if single_max_mu is not None else (area_mu if not connected else 0)
            big_single = sm * MU >= 2 * HM2 - 1e-6
            if not (big_conn or big_single):
                applicable = False
                notes.append("不属于规模化池塘养殖（连片≥3.33 hm²≈%.1f 亩 或 单塘≥2 hm²=%.1f 亩），第8.3条：可参照执行"
                             % (3.33 * HM2 / MU, 2 * HM2 / MU))
    # 级别
    grade = None
    wc = WATER_CLASSES.get(str(water_class).upper()) if water_class else None
    if wc is not None and wc <= 2 and prov in ("hb", "jx"):
        notes.append("I、II 类水域：如属禁止设置排污口的特殊保护水域，不得新设排放口（%s 4.2）" % std["code"])
    if wc is not None:
        grade = 1 if wc <= 3 else 2
    elif unknown_function:
        grade = 2
        notes.append("受纳水体未明确环境功能 → 二级")
    if prov == "hb" and near_lake_reserve:
        grade = 1
        notes.append("位于 II、III 类水质目标湖泊（水库）保护区外围 500 米内：不论排放去向一律一级（DB42/2330 4.3.1）")
    if stricter_by_gov and grade == 2:
        grade = 1
        notes.append("地方政府要求加严执行一级（hb 4.3.2 / gd 5.2.2.3 / jx 4.2c、4.3）")
    if grade == 2:
        notes.append("注意：受纳水体未达水质目标、水环境容量小的地区，地方政府可要求执行一级")
    # 日期
    d = std["dates"]
    if not existing:
        start = d["new"]
    elif prov == "hb":
        start = d["existing_three_lakes"] if three_lakes else d["existing_other"]
        if not three_lakes:
            notes.append("湖北：洪湖、梁子湖、斧头湖流域范围内县（市、区）的现有单位是 2026-01-01；其他区域 2027-01-01")
    else:
        start = d["existing"]
    return {"province": prov, "code": std["code"], "applicable": applicable, "grade": grade,
            "start": start, "notes": notes}


# ---------------------------------------------------------------------------
# 三、三池两坝规模核算（广东征求意见稿 5.2、5.3）
# ---------------------------------------------------------------------------
SPECIES = {
    # 键: (名称, 比例, 来源)
    "turtle_eel": ("龟鳖类、鳗鲡", 0.10, "征求意见稿 5.2.1 a"),
    "carnivore": ("鳜、鲈、鳢等肉食性鱼类", 0.08, "征求意见稿 5.2.1 b"),
    "general": ("罗非鱼、四大家鱼及其他", 0.06, "征求意见稿 5.2.1 c"),
    "shrimp": ("虾类", 0.05, "征求意见稿 5.2.1 d"),
    "crab": ("蟹类", 0.03, "正文没有；编制说明和粤农农办〔2021〕40号为 3%"),
}
SPECIES_ALIASES = {
    "龟鳖": "turtle_eel", "龟鳖类": "turtle_eel", "鳗鲡": "turtle_eel", "鳗鱼": "turtle_eel", "龟": "turtle_eel",
    "肉食性鱼类": "carnivore", "鳜": "carnivore", "鲈": "carnivore", "鳢": "carnivore", "加州鲈": "carnivore",
    "桂花鱼": "carnivore", "生鱼": "carnivore", "肉食鱼": "carnivore",
    "四大家鱼": "general", "罗非鱼": "general", "其他": "general", "常规鱼": "general",
    "虾": "shrimp", "虾类": "shrimp", "南美白对虾": "shrimp", "罗氏虾": "shrimp",
    "蟹": "crab", "蟹类": "crab", "河蟹": "crab",
}


def species_key(s):
    s = str(s).strip()
    if s in SPECIES:
        return s
    if s in SPECIES_ALIASES:
        return SPECIES_ALIASES[s]
    raise ValueError("不认识的品种类别：%s（可用 %s 或中文别名 %s）" % (s, "/".join(SPECIES), "、".join(SPECIES_ALIASES)))


def slope_coefficient(length, width, depth, slope_m):
    """放坡系数 a：边坡 1:m 的矩形池塘，水面 length×width，水深 depth，
    a = 棱台体积 / (水面面积 × 水深)。棱台体积用拟柱体公式 V = H/6 (A上 + A下 + 4A中)，对矩形棱台是精确的。"""
    if min(length, width, depth) <= 0 or slope_m < 0:
        raise ValueError("长、宽、深必须为正，边坡系数 m ≥ 0")
    dl = 2 * slope_m * depth
    if dl >= min(length, width):
        raise ValueError("边坡太缓或池子太小：池底宽度 ≤ 0")
    a_top = length * width
    a_bot = (length - dl) * (width - dl)
    a_mid = (length - dl / 2) * (width - dl / 2)
    vol = depth / 6.0 * (a_top + a_bot + 4 * a_mid)
    return vol / (a_top * depth)


def size_site(areas_m2, c1, c2, h1, h2, t, a=0.9, b=1.2, e=0.4, h_site=2.0, site_area_m2=None,
              total_area_m2=None, crab_ratio=None):
    """三池两坝核算。areas_m2: {species_key: 养殖水面 m²}。返回 dict。

    式(1) S设施 = Σ Si × ri
    式(2) S水 = Σ Si
    式(3) Q最大 = S水 × (C1×H1 + C2×H2) × a × b / t      ← 征求意见稿 PDF 里这一式是公式图片，
          文字层只剩“×1×1+2×2××”，这里按变量定义和量纲（m²·m/d = m³/d）复原，待原文核对。
    式(4) Q核 = S设施 × e，要求 Q核 ≥ Q最大，e < 0.5 m³/(m²·d)（HJ 2005 水平潜流湿地）
    式(5) T = S设施 × a × h / Q最大，要求 T ≥ 1 d
    """
    warns = []
    if not (0.85 <= a <= 0.95):
        warns.append("a=%.3f 不在征求意见稿推荐的 0.85～0.95 内（编制说明：3 m 深 1:1.5 为 0.84、1:1 为 0.89）" % a)
    if not (1.1 <= b <= 1.3):
        warns.append("b=%.2f 不在推荐的 1.1～1.3 内（收集区越小取越大）" % b)
    if not (0 < e < 0.5):
        warns.append("e=%.3f 不满足 e < 0.5 m³/(m²·d)" % e)
    if t <= 0:
        raise ValueError("养殖天数 t 必须 > 0")
    s_water = sum(areas_m2.values())
    if s_water <= 0:
        raise ValueError("养殖水面面积合计为 0")
    rows = []
    s_fac = 0.0
    for k, s in areas_m2.items():
        name, r, src = SPECIES[k]
        if k == "crab":
            if crab_ratio is not None:
                r = crab_ratio
            warns.append("蟹类比例：征求意见稿正文 5.2.1 没列蟹类，按编制说明/粤农农办〔2021〕40号 %.0f%% 计" % (r * 100))
        share = s / s_water
        rows.append({"key": k, "name": name, "area_m2": s, "share": share, "ratio": r, "need_m2": s * r, "src": src})
        s_fac += s * r
    mixed = [x for x in rows if x["area_m2"] > 0]
    if len(mixed) > 1 and any(x["share"] < 0.10 for x in mixed):
        warns.append("有品种占比 < 10%%：原文只规定“各占比≥10%% 时加权”，<10%% 的怎么算没写；本工具仍按式(1)加权，"
                     "保守做法可按最高比例 %.0f%% 取，约 %.0f m²" % (max(x["ratio"] for x in mixed) * 100,
                                                          s_water * max(x["ratio"] for x in mixed)))
    q_max = s_water * (c1 * h1 + c2 * h2) * a * b / t
    s_use = site_area_m2 if site_area_m2 else s_fac
    q_chk = s_use * e
    T = s_use * a * h_site / q_max if q_max > 0 else float("inf")
    if h_site < 2.0:
        warns.append("站点水深 h=%.2f m：5.3 要求三池平均有效运行水深不宜低于 2.0 m" % h_site)
    # 反算：满足 Q核≥Q最大、T≥1 各需多大面积
    need_by_q = q_max / e if e > 0 else float("inf")
    need_by_t = q_max * 1.0 / (a * h_site)
    s_required = max(s_fac, need_by_q, need_by_t)
    total = total_area_m2 if total_area_m2 else s_water
    result = {
        "s_water_m2": s_water, "s_fac_m2": s_fac, "species": rows,
        "params": {"C1": c1, "C2": c2, "H1": h1, "H2": h2, "t": t, "a": a, "b": b, "e": e, "h": h_site},
        "q_max": q_max, "s_used_m2": s_use, "s_used_is_actual": bool(site_area_m2),
        "q_chk": q_chk, "q_ok": q_chk >= q_max, "T": T, "T_ok": T >= 1.0,
        "need_by_q_m2": need_by_q, "need_by_t_m2": need_by_t, "s_required_m2": s_required,
        "site_ok": (site_area_m2 is None) or (site_area_m2 >= s_required - 1e-9),
        "units": allocate(s_use, q_max, total),
        "warnings": warns,
    }
    return result


def allocate(s_site, q_day, total_area_m2):
    """5.3 工程设计：三池比例与配套（取各区间上下限，给范围）。"""
    sed = (0.30 * s_site, 0.45 * s_site)
    aer = (0.05 * s_site, 0.30 * s_site)
    eco = (0.35 * s_site, 0.50 * s_site)
    big = total_area_m2 / MU > 300
    return {
        "sedimentation_m2": sed,           # 5.3.1.1 30%～45%，水深≥2.0 m
        "sed_float_bed_m2": (0.10 * sed[0], 0.30 * sed[1]),   # 5.3.1.6 浮床 10%～30%
        "sed_filler_min_m2": 0.01 * sed[0],                   # 5.3.1.7 填料床 ≥1%
        "aeration_m2": aer,                # 5.3.2.1 5%～30%
        "aer_heads": (math.ceil(aer[0] / 3.0 * 1), math.ceil(aer[1] / 3.0 * 2)),  # 5.3.2.4 每 3 m² 1～2 个
        "aer_filler_min_m2": 0.05 * aer[0],                   # 5.3.2.5 ≥5%
        "eco_m2": eco,                     # 5.3.3.1 35%～50%
        "eco_float_bed_min_m2": 0.20 * eco[0],                # 5.3.3.5 ≥20%
        "eco_submerged_max_m2": 0.15 * eco[1],                # 5.3.3.7 沉水植物 ≤15%
        "reflux_m3d": (0.7 * q_day, 1.5 * q_day),             # 5.3.3.10 内回流 70%～150% 日处理水量
        "dam": ("长≥6 m、宽≥2 m、过水断面≥4.8 m²" if big else "长≥4 m、宽≥1 m、过水断面≥3.2 m²"),  # 5.3.4.7
        "dam_rule": "S总 > 300 亩" if big else "S总 ≤ 300 亩",
        "cost_yuan": (1204.74 * total_area_m2 / MU, 2661.44 * total_area_m2 / MU, 4592.38 * total_area_m2 / MU),
    }


# ---------------------------------------------------------------------------
# 四、输入输出
# ---------------------------------------------------------------------------
def to_m2(v, unit):
    v = float(v)
    unit = (unit or "m2").strip().lower()
    if unit in ("m2", "㎡", "m²", "平方米"):
        return v
    if unit in ("亩", "mu"):
        return v * MU
    if unit in ("hm2", "公顷", "ha"):
        return v * HM2
    raise ValueError("不认识的面积单位：%s（m2/亩/公顷）" % unit)


def read_areas_csv(path, default_unit="亩"):
    """CSV 列：品种,面积[,单位]。同一类别多行会累加。"""
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            sp = row.get("品种") or row.get("species")
            if not sp:
                continue
            k = species_key(sp)
            out[k] = out.get(k, 0.0) + to_m2(row.get("面积") or row.get("area"), row.get("单位") or row.get("unit") or default_unit)
    return out


COLMAP = {
    "ph": ["ph", "pH", "PH", "pH值"],
    "ss": ["ss", "SS", "悬浮物"],
    "codmn": ["codmn", "CODMn", "高锰酸盐指数", "化学需氧量", "COD"],
    "tn": ["tn", "TN", "总氮"],
    "tp": ["tp", "TP", "总磷"],
}


def read_quality_csv(path):
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        heads = [h.strip() for h in rd.fieldnames or []]
        pick = {}
        for item, names in COLMAP.items():
            for h in heads:
                base = h.split("(")[0].split("（")[0].strip()
                if base in names:
                    pick[item] = h
                    break
        for raw in rd:
            raw = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
            rec = {"point": raw.get("采样点") or raw.get("point") or "", "date": raw.get("日期") or raw.get("date") or ""}
            for item, h in pick.items():
                rec[item] = raw.get(h, "")
            rows.append(rec)
    return rows, pick


def check_quality(rows, prov, grade, water="fresh", custom=None):
    lim = get_limits(prov, grade, water, custom)
    mode = custom.get("compare", "full") if custom else STANDARDS[prov]["compare"]
    out = []
    for r in rows:
        res = {"point": r["point"], "date": r["date"], "items": {}, "ok": True, "fails": []}
        for item in ITEM_ORDER:
            if item not in r or str(r[item]).strip() == "":
                continue
            ok, used = judge_item(item, r[item], lim[item], mode)
            res["items"][item] = {"value": r[item], "used": used, "ok": ok}
            if ok is False:
                res["ok"] = False
                res["fails"].append(item)
        out.append(res)
    return out, lim, mode


def fmt_limit(item, lim):
    if item == "ph":
        return "%s～%s" % lim
    return "≤" + lim


def report_check(results, lim, mode, prov, grade, water, custom=None):
    code = custom.get("code", "自定义") if custom else STANDARDS[prov]["code"]
    L = []
    L.append("# 养殖尾水达标判定（%s，%s级，%s）" % (code, "一" if grade == 1 else "二", "海水" if water == "sea" else "淡水"))
    L.append("")
    L.append("比较方法：%s" % ("GB/T 8170 修约值比较法（标准 7.2 明文规定）" if mode == "rounded"
                           else "全数值比较法（标准未规定修约，按 GB/T 8170 4.3.1.2 默认）"))
    L.append("")
    L.append("| 采样点 | 日期 | " + " | ".join(ITEM_NAMES[i] + "<br>" + fmt_limit(i, lim[i]) for i in ITEM_ORDER) + " | 结论 |")
    L.append("|---|---|" + "---|" * len(ITEM_ORDER) + "---|")
    n_ok = 0
    for r in results:
        cells = []
        for i in ITEM_ORDER:
            it = r["items"].get(i)
            if not it:
                cells.append("—")
            else:
                mark = "" if it["ok"] else " ✗"
                shown = it["value"] if it["used"] == it["value"] or mode != "rounded" else "%s(修约 %s)" % (it["value"], it["used"])
                cells.append(shown + mark)
        missing = [ITEM_NAMES[i] for i in ITEM_ORDER if i not in r["items"]]
        verdict = "达标" if r["ok"] else "超标：" + "、".join(ITEM_NAMES[i] for i in r["fails"])
        if r["ok"] and missing:
            verdict = "已测项目达标（缺 %s）" % "、".join(missing)
        n_ok += 1 if r["ok"] else 0
        L.append("| %s | %s | %s | %s |" % (r["point"], r["date"], " | ".join(cells), verdict))
    L.append("")
    L.append("合计 %d 个样，达标 %d 个，超标 %d 个。单因子判定：任一项超标即不符合排放标准。"
             % (len(results), n_ok, len(results) - n_ok))
    L.append("")
    L.append("> 本报告是自查用的初步判定，执法以生态环境部门按监测规范采样的结果为准。")
    return "\n".join(L) + "\n"


def write_check_csv(results, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["采样点", "日期"] + [ITEM_NAMES[i] for i in ITEM_ORDER] + ["结论", "超标项"])
        for r in results:
            w.writerow([r["point"], r["date"]] + [r["items"].get(i, {}).get("value", "") for i in ITEM_ORDER]
                       + ["达标" if r["ok"] else "超标", "、".join(ITEM_NAMES[i] for i in r["fails"])])


def _mu(m2):
    return m2 / MU


def report_size(res):
    p = res["params"]
    u = res["units"]
    L = ["# 三池两坝规模核算", ""]
    L.append("依据：广东省地方标准《淡水池塘养殖尾水处理技术规范 三池两坝技术》（征求意见稿）5.2、5.3。"
             "征求意见稿不是正式标准，数值以正式发布稿为准。")
    L.append("")
    L.append("## 1. 站点面积（式1、式2）")
    L.append("")
    L.append("| 品种类别 | 养殖水面(亩) | 占比 | 比例 | 需站点面积(m²) |")
    L.append("|---|---:|---:|---:|---:|")
    for r in res["species"]:
        L.append("| %s | %.2f | %.1f%% | %.0f%% | %.1f |" % (r["name"], _mu(r["area_m2"]), r["share"] * 100,
                                                       r["ratio"] * 100, r["need_m2"]))
    L.append("| **合计** | **%.2f** | | | **%.1f（%.2f 亩）** |" % (_mu(res["s_water_m2"]), res["s_fac_m2"], _mu(res["s_fac_m2"])))
    L.append("")
    L.append("## 2. 水量与停留时间（式3～式5）")
    L.append("")
    L.append("参数：C1=%s 次，H1=%s m，C2=%s 次，H2=%s m，t=%s d，a=%s，b=%s，e=%s m³/(m²·d)，站点水深 h=%s m"
             % (p["C1"], p["H1"], p["C2"], p["H2"], p["t"], p["a"], p["b"], p["e"], p["h"]))
    L.append("")
    L.append("- 式(3) 最大日处理水量 Q最大 = S水×(C1×H1+C2×H2)×a×b/t = **%.1f m³/d**"
             "（式3 在征求意见稿里是公式图片，本式按变量定义和量纲复原，待原文核对）" % res["q_max"])
    src = "实际站点面积" if res["s_used_is_actual"] else "式(1) 最小站点面积"
    L.append("- 按%s %.1f m² 校核：" % (src, res["s_used_m2"]))
    L.append("  - 式(4) Q核 = S设施×e = %.1f m³/d，%s Q最大 → **%s**" % (res["q_chk"], "≥" if res["q_ok"] else "<",
                                                                 "合格" if res["q_ok"] else "不合格"))
    L.append("  - 式(5) 停留时间 T = S设施×a×h/Q最大 = %.2f d → **%s**（要求 ≥1 d，HJ 2005 水平潜流 1～3 d）"
             % (res["T"], "合格" if res["T_ok"] else "不合格"))
    L.append("- 反算：满足 Q核≥Q最大 需 ≥ %.1f m²；满足 T≥1 d 需 ≥ %.1f m²；三者取大 **%.1f m²（%.2f 亩）**"
             % (res["need_by_q_m2"], res["need_by_t_m2"], res["s_required_m2"], _mu(res["s_required_m2"])))
    if res["s_used_is_actual"]:
        L.append("- 现有站点面积 %.1f m² → **%s**" % (res["s_used_m2"], "够用" if res["site_ok"] else "不够，差 %.1f m²" %
                                                    (res["s_required_m2"] - res["s_used_m2"])))
    L.append("")
    L.append("## 3. 三池分配与配套（5.3，按 %.1f m² 站点）" % res["s_used_m2"])
    L.append("")
    rg = lambda t: "%.0f～%.0f" % t
    L.append("| 单元 | 面积/数量 | 依据 |")
    L.append("|---|---|---|")
    L.append("| 沉淀池 | %s m²，平均有效水深 ≥2.0 m | 5.3.1.1 占 30%%～45%% |" % rg(u["sedimentation_m2"]))
    L.append("| 沉淀池生态浮床 | %s m² | 5.3.1.6 占沉淀池 10%%～30%% |" % rg(u["sed_float_bed_m2"]))
    L.append("| 沉淀池填料床 | ≥%.0f m² | 5.3.1.7 ≥1%% |" % u["sed_filler_min_m2"])
    L.append("| 曝气池 | %s m² | 5.3.2.1 占 5%%～30%% |" % rg(u["aeration_m2"]))
    L.append("| 曝气头 | %d～%d 个（每 3 kW 风机配 ≥100 个） | 5.3.2.4 每 3 m² 1～2 个 |" % u["aer_heads"])
    L.append("| 曝气池填料床 | ≥%.0f m² | 5.3.2.5 ≥5%% |" % u["aer_filler_min_m2"])
    L.append("| 生态净化池 | %s m² | 5.3.3.1 占 35%%～50%% |" % rg(u["eco_m2"]))
    L.append("| 生态净化池浮床 | ≥%.0f m² | 5.3.3.5 ≥20%% |" % u["eco_float_bed_min_m2"])
    L.append("| 沉水植物 | ≤%.0f m² | 5.3.3.7 ≤15%% |" % u["eco_submerged_max_m2"])
    L.append("| 内回流量 | %s m³/d | 5.3.3.10 日处理水量 70%%～150%% |" % rg(u["reflux_m3d"]))
    L.append("| 过滤坝（2 道） | %s | 5.3.4.7（%s） |" % (u["dam"], u["dam_rule"]))
    L.append("")
    L.append("三池比例上下限之和不一定等于 100%，设计时在区间内取值使三者合计 = 站点面积。")
    L.append("")
    c = u["cost_yuan"]
    L.append("投资粗估（编制说明 53 个项目，按项目养殖规模计）：%.0f～%.0f 元，均价口径约 %.0f 元。只作量级参考。"
             % (c[0], c[2], c[1]))
    if res["warnings"]:
        L.append("")
        L.append("## 提醒")
        L.append("")
        for w in res["warnings"]:
            L.append("- " + w)
    return "\n".join(L) + "\n"


def _write(text, out):
    if out:
        d = os.path.dirname(os.path.abspath(out))
        os.makedirs(d, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        print("已写出 " + out)
    else:
        sys.stdout.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="aqua_tailwater", description=__doc__.split("\n")[0])
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("size", help="三池两坝规模核算")
    s.add_argument("--areas", help="品种面积 CSV（列：品种,面积[,单位]）")
    s.add_argument("--area", action="append", default=[], metavar="品种=面积",
                   help="也可直接写，如 --area 四大家鱼=120 --area 加州鲈=60（单位见 --unit）")
    s.add_argument("--unit", default="亩", help="面积单位，默认 亩（可 m2、公顷）")
    s.add_argument("--c1", type=float, required=True, help="养殖期换水次数")
    s.add_argument("--h1", type=float, required=True, help="换水深度 m")
    s.add_argument("--c2", type=float, required=True, help="干塘次数")
    s.add_argument("--h2", type=float, required=True, help="池塘水深 m")
    s.add_argument("--t", type=float, required=True, help="养殖天数")
    s.add_argument("--a", type=float, default=0.9, help="池塘放坡系数，推荐 0.85～0.95，默认 0.9（可用 slope 子命令算）")
    s.add_argument("--b", type=float, default=1.2, help="变化系数 1.1～1.3，默认 1.2")
    s.add_argument("--e", type=float, default=0.4, help="水平潜流湿地水力负荷 <0.5，默认 0.4 m³/(m²·d)")
    s.add_argument("--h", type=float, default=2.0, help="尾水处理站点水深 m，默认 2.0")
    s.add_argument("--site-area", type=float, help="已有/拟建站点水面面积（单位同 --unit），给了就校核它")
    s.add_argument("--crab-ratio", type=float, help="蟹类比例（小数），默认 0.03")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.add_argument("-o", "--out")

    sl = sub.add_parser("slope", help="算放坡系数 a")
    sl.add_argument("--length", type=float, required=True, help="水面长 m")
    sl.add_argument("--width", type=float, help="水面宽 m（不填=正方形）")
    sl.add_argument("--depth", type=float, required=True, help="水深 m")
    sl.add_argument("--m", type=float, required=True, help="边坡 1:m 的 m，如 1.5")

    sc = sub.add_parser("scope", help="是否适用、几级、何时执行")
    sc.add_argument("--prov", choices=list(STANDARDS), required=True, help="hb 湖北 / gd 广东 / jx 江西")
    sc.add_argument("--area", type=float, required=True, help="养殖水面，亩")
    sc.add_argument("--single", type=float, help="最大单个池塘水面，亩（江西判单塘≥2 hm² 用）")
    sc.add_argument("--not-connected", action="store_true", help="不是连片池塘（单塘）")
    sc.add_argument("--water-class", help="受纳水体 GB 3838 类别：I/II/III/IV/V")
    sc.add_argument("--unknown-function", action="store_true", help="受纳水体未明确环境功能")
    sc.add_argument("--new", action="store_true", help="新（改、扩）建项目")
    sc.add_argument("--three-lakes", action="store_true", help="湖北：位于洪湖、梁子湖、斧头湖流域范围内县（市、区）")
    sc.add_argument("--near-lake-reserve", action="store_true", help="湖北：II/III 类湖库保护区外围 500 m 内")
    sc.add_argument("--facility", action="store_true", help="工厂化/集约化等设施养殖")
    sc.add_argument("--stricter", action="store_true", help="地方政府已要求加严执行一级")

    ck = sub.add_parser("check", help="水质检测 CSV 逐项判达标")
    ck.add_argument("csv", help="列：采样点,日期,pH,悬浮物,高锰酸盐指数,总氮,总磷（列名可用英文 ph/ss/codmn/tn/tp）")
    ck.add_argument("--prov", choices=list(STANDARDS), help="hb / gd / jx")
    ck.add_argument("--grade", type=int, choices=[1, 2], required=True)
    ck.add_argument("--sea", action="store_true", help="海水养殖（仅广东表2）")
    ck.add_argument("--limits", help="自定义限值 JSON（未内置的省份），格式见 README")
    ck.add_argument("-o", "--out", help="Markdown 报告路径")
    ck.add_argument("--csv-out", help="逐样结论 CSV 路径")

    sub.add_parser("standards", help="列出内置标准和出处")

    args = ap.parse_args(argv)
    if args.cmd == "size":
        areas = read_areas_csv(args.areas, args.unit) if args.areas else {}
        for kv in args.area:
            k, v = kv.split("=", 1)
            key = species_key(k)
            areas[key] = areas.get(key, 0.0) + to_m2(v, args.unit)
        if not areas:
            ap.error("size 需要 --areas 或 --area")
        res = size_site(areas, args.c1, args.c2, args.h1, args.h2, args.t, a=args.a, b=args.b, e=args.e,
                        h_site=args.h, site_area_m2=to_m2(args.site_area, args.unit) if args.site_area else None,
                        crab_ratio=args.crab_ratio)
        _write(json.dumps(res, ensure_ascii=False, indent=2) + "\n" if args.json else report_size(res), args.out)
    elif args.cmd == "slope":
        w = args.width or args.length
        a = slope_coefficient(args.length, w, args.depth, args.m)
        print("放坡系数 a = %.4f（水面 %.1f×%.1f m，水深 %.2f m，边坡 1:%s）" % (a, args.length, w, args.depth, args.m))
    elif args.cmd == "scope":
        r = scope(args.prov, args.area, connected=not args.not_connected, single_max_mu=args.single,
                  water_class=args.water_class, existing=not args.new, three_lakes=args.three_lakes,
                  near_lake_reserve=args.near_lake_reserve, facility=args.facility,
                  unknown_function=args.unknown_function, stricter_by_gov=args.stricter)
        print("%s：%s" % (r["code"], "适用" if r["applicable"] else "不在强制范围内"))
        print("执行级别：%s" % ({1: "一级", 2: "二级"}.get(r["grade"]) or "未给受纳水体类别，无法判定"))
        print("执行起始：%s" % r["start"])
        for n in r["notes"]:
            print("- " + n)
    elif args.cmd == "check":
        custom = None
        if args.limits:
            with open(args.limits, encoding="utf-8") as f:
                custom = json.load(f)
        elif not args.prov:
            ap.error("check 需要 --prov 或 --limits")
        rows, _ = read_quality_csv(args.csv)
        water = "sea" if args.sea else "fresh"
        res, lim, mode = check_quality(rows, args.prov, args.grade, water, custom)
        _write(report_check(res, lim, mode, args.prov, args.grade, water, custom), args.out)
        if args.csv_out:
            write_check_csv(res, args.csv_out)
            print("已写出 " + args.csv_out)
        return 0 if all(r["ok"] for r in res) else 2
    elif args.cmd == "standards":
        for k, v in STANDARDS.items():
            print("%s  %s《%s》%s" % (k, v["code"], v["name"], v["issued"]))
            print("    适用：" + v["scope_note"])
            print("    执行：" + "，".join("%s %s" % kv for kv in v["dates"].items()))
            print("    比较：" + ("修约值比较法" if v["compare"] == "rounded" else "全数值比较法"))
        print(NOT_BUILTIN)
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
