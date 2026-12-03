"""行情多样性改造 —— 数据源探测脚本。

目的：在动架构之前，先用最朴素的方式确认三件事
  1. **真实性**：数据源现在真的能取到、数值真的合理（不是占位 0/空串）；
  2. **结构**：字段位序、单位、更新频率、是否有历史；
  3. **成本**：一次轮询要发多少请求、耗时多少。

不写任何 provider/mapper，不改项目代码，只 print + 落一份 JSON 报告。

用法：
    cd backend && uv run python scripts/probe_market_indicators.py

探测分组：
    A. 新浪 hq 全字段（现有源，被砍掉的成交量/持仓量/买卖价都在这）
    B. 跨品种比价（金银比 / 内外溢价 / 期现基差 / 油金比）—— 纯计算，零新增依赖
    C. 上金所官方日线（T+1，权威校验用）
    D. FRED 宏观序列（实际利率 / 通胀预期 / 美元指数，无 Key CSV）
    E. CFTC 持仓报告（周度，机构多空）
"""

import json
import os
import sys
import time
from datetime import timedelta

import requests

from utils.time_utils import now

TIMEOUT = 20
SINA_URL = "https://hq.sinajs.cn/list={symbols}"
SINA_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}
REPORT_PATH = os.path.join(os.path.dirname(__file__), "probe_market_indicators.json")

OZ_TO_GRAM = 31.1035  # 1 金衡盎司 = 31.1035 克


# ==================== 通用 ====================

def sina_raw(symbols: list[str]) -> dict[str, list[str]]:
    """一次性取多个品种，返回 {symbol: [字段...]}"""
    resp = requests.get(
        SINA_URL.format(symbols=",".join(symbols)), headers=SINA_HEADERS, timeout=TIMEOUT
    )
    resp.raise_for_status()
    resp.encoding = "gbk"
    out: dict[str, list[str]] = {}
    for line in resp.text.strip().split("\n"):
        if "=" not in line:
            continue
        key = line.split("=")[0].split("_str_")[-1].strip()
        body = line.split('"')
        out[key] = body[1].split(",") if len(body) > 1 and body[1] else []
    return out


def _f(value: str) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num


def section(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


# ==================== A. 新浪全字段 ====================

#: 各类前缀的字段位序（本脚本实测确认后写死，供后续 provider 参考）
SINA_LAYOUT = {
    "gds_": {  # 上金所现货/延期
        "0": "现价", "2": "买价", "3": "卖价", "4": "最高", "5": "最低",
        "6": "时间", "7": "昨收", "8": "今开", "9": "成交量(kg或手)",
        "12": "日期", "13": "名称",
    },
    "nf_": {  # 国内期货（上期所/大商所…）—— 含持仓量，这是关键
        "0": "名称", "1": "时间", "2": "今开", "3": "最高", "4": "最低",
        "5": "昨收", "6": "买价", "7": "卖价", "8": "最新", "9": "结算",
        "10": "昨结算", "11": "买量", "12": "卖量",
        "13": "持仓量", "14": "成交量", "15": "交易所", "16": "品种", "17": "日期",
    },
    "hf_": {  # 外盘（伦敦金/纽约金/伦铜/原油…）
        "0": "最新", "1": "昨收(常空)", "2": "买价", "3": "卖价", "4": "最高",
        "5": "最低", "6": "时间", "7": "昨结", "8": "今开", "12": "日期", "13": "名称",
    },
    "znb_": {"0": "名称", "1": "最新", "2": "涨跌", "3": "涨跌幅%"},
    "fx_": {"0": "时间", "1": "最新", "9": "名称"},
}


def probe_sina() -> dict:
    section("A. 新浪 hq 全字段（一次请求拿全部品种）")
    symbols = [
        "gds_AUTD", "gds_AU9999", "gds_AGTD",      # 上金所：延期 + 现货 + 白银
        "nf_AU0", "nf_AG0",                         # 上期所：黄金/白银主力（含持仓量）
        "hf_XAU", "hf_XAG", "hf_GC", "hf_SI",       # 外盘：伦敦金/银、纽约金/银
        "hf_CL", "hf_HG", "hf_CAD",                 # 原油、美铜、伦铜（宏观风险偏好）
        "DINIW", "fx_susdcny", "fx_susdjpy",        # 美元指数、人民币、日元
        "znb_VIX",                                  # 恐慌指数
        "sh518880", "gb_gld", "gb_iau",             # 国内黄金ETF、美国GLD/IAU
    ]
    started = time.time()
    raw = sina_raw(symbols)
    elapsed = time.time() - started
    print(f"请求 1 次，{len(symbols)} 个品种，耗时 {elapsed:.2f}s")
    print(f"{'品种':<14}{'字段数':<7}{'状态':<8}关键值")
    print("-" * 72)

    parsed: dict[str, dict] = {}
    for symbol in symbols:
        fields = raw.get(symbol, [])
        if not fields:
            print(f"{symbol:<14}{0:<7}{'EMPTY':<8}-（该品种无数据）")
            continue
        info: dict = {"fields": fields, "raw_count": len(fields)}
        prefix = next((p for p in SINA_LAYOUT if symbol.startswith(p)), None)
        if prefix:
            layout = SINA_LAYOUT[prefix]
            picked = {
                name: fields[int(idx)]
                for idx, name in layout.items()
                if int(idx) < len(fields)
            }
            info["mapped"] = picked
            brief = " ".join(
                f"{k}={v}" for k, v in list(picked.items())[:6]
            )
        else:
            brief = ",".join(fields[:6])
        print(f"{symbol:<14}{len(fields):<7}{'OK':<8}{brief[:60]}")
        parsed[symbol] = info

    # 字段位序自检：成交量 vs 持仓量的量级关系
    autd = raw.get("gds_AUTD", [])
    au0 = raw.get("nf_AU0", [])
    if len(autd) > 9 and len(au0) > 14:
        print("\n[自检] 上金所 T+D 成交量(gds_AUTD[9]) =", autd[9])
        print("[自检] 上期所持仓量(nf_AU0[13]) =", au0[13],
              " 成交量(nf_AU0[14]) =", au0[14])
        print("[自检] gds_ 尾部两位（含义待确认）:", autd[10], autd[11])
    return {"elapsed_s": round(elapsed, 2), "count": len(symbols), "data": parsed}


# ==================== B. 跨品种比价 ====================

def probe_ratios(raw: dict[str, list[str]]) -> dict:
    section("B. 跨品种比价（纯计算，0 新增依赖）")
    def g(symbol: str, index: int) -> float | None:
        fields = raw.get(symbol, [])
        return _f(fields[index]) if len(fields) > index else None

    xau = g("hf_XAU", 0)          # 伦敦金 USD/oz
    xag = g("hf_XAG", 0)          # 伦敦银 USD/oz
    gc = g("hf_GC", 0)            # 纽约金 USD/oz（期货）
    autd = g("gds_AUTD", 0)       # 上金所 Au(T+D) CNY/g
    usdcny = g("fx_susdcny", 1)   # 美元兑人民币
    dxy = g("DINIW", 1)           # 美元指数
    vix = g("znb_VIX", 1)
    cl = g("hf_CL", 0)
    hg = g("hf_HG", 0)
    au0 = g("nf_AU0", 8)          # 沪金主力
    result: dict = {}

    def show(name: str, value, unit: str, note: str = "") -> None:
        if value is None:
            print(f"{name:<22} {'N/A':>10}  {note}")
            return
        print(f"{name:<22} {value:>10.3f} {unit:<6} {note}")
        result[name] = round(value, 4)

    if xau and xag:
        show("金银比 XAU/XAG", xau / xag, "倍", "避险/工业需求结构；>80 偏避险")
    if xau and usdcny:
        london_cny = xau * usdcny / OZ_TO_GRAM
        show("伦敦金折算 CNY/g", london_cny, "元/克", "")
        if autd:
            show("内外价差", autd - london_cny, "元/克", ">0 内盘溢价")
            show("内外溢价率", (autd - london_cny) / london_cny * 100, "%",
                 "反映国内实物需求/汇率预期")
    if gc and xau:
        show("期现基差 GC-XAU", gc - xau, "美元/oz", ">0 期货升水")
    if au0 and autd:
        show("沪金-TD 价差", au0 - autd, "元/克", "两个市场资金分歧")
    if cl and xau:
        show("油金比 CL/XAU*1000", cl / xau * 1000, "-", "通胀/避险权衡")
    if hg and xau:
        show("铜金比", hg / xau, "-", "增长预期代理指标")
    if dxy:
        show("美元指数", dxy, "", "金价的负相关主变量")
    if vix:
        show("VIX", vix, "", ">20 风险厌恶")
    return result


# ==================== C. 上金所官方日线 ====================

def probe_sge() -> dict:
    section("C. 上金所官方日线（T+1，权威校验）")
    import re

    url = "https://www.sge.com.cn/sjzx/mrhq_data"
    headers = {"User-Agent": SINA_HEADERS["User-Agent"],
               "Referer": "https://www.sge.com.cn/sjzx/mrhq"}
    rows_out: list = []
    for day in ("2026-12-02", "2026-12-01"):
        try:
            resp = requests.post(url, data={"date": day}, headers=headers, timeout=TIMEOUT)
            resp.raise_for_status()
            rows = re.findall(r"<tr[\s\S]*?</tr>", resp.text)
            for row in rows[1:]:
                cells = [re.sub(r"<[^>]+>", "", c).strip()
                         for c in re.findall(r"<td[\s\S]*?</td>", row)]
                if cells:
                    rows_out.append({"date": day, "cells": cells})
            print(f"{day}: 解析到 {len(rows) - 1} 个合约")
        except requests.RequestException as exc:
            print(f"{day}: 失败 {exc}")
    for item in rows_out[:4]:
        print(f"  {item['date']}  {' | '.join(item['cells'])}")
    print("结论：只有 OHLC + 涨跌幅，**没有成交量/持仓量** → 成交量必须走新浪/期货源")
    return {"rows": rows_out[:10]}


# ==================== D. FRED 宏观序列 ====================

FRED_SERIES = {
    "DFII10": ("10年期TIPS实际利率", "%", "黄金持有的机会成本，最强负相关"),
    "T10YIE": ("10年期通胀预期", "%", "盈亏平衡通胀率"),
    "DGS10": ("10年期美债名义利率", "%", ""),
    "DTWEXBGS": ("美元广义贸易加权指数", "idx", "比 DXY 更全的美元口径"),
}


def probe_fred() -> dict:
    section("D. FRED 宏观序列（无需 Key，CSV 直取）")
    out: dict = {}
    for series, (label, unit, note) in FRED_SERIES.items():
        # cosd 限定起始日：全量 CSV 生成慢（实测易超时），近 45 天足够判断「更新到哪天」
        start = (now().date() - timedelta(days=45)).isoformat()
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
        try:
            # 实测坑：FRED 对伪装成 Chrome 的 UA 会挂起/限流（ReadTimeout），
            # 用 requests 默认 UA（或 curl）则毫秒级返回。别共用 SINA_HEADERS。
            resp = requests.get(url, timeout=25)
            resp.raise_for_status()
            lines = [ln for ln in resp.text.strip().split("\n")[1:] if ln]
            last = lines[-1].split(",") if lines else ["", ""]
            prev = lines[-2].split(",") if len(lines) > 1 else ["", ""]
            print(f"{series:<12}{label:<22}最新 {last[0]} = {last[1]:<8} "
                  f"前值 {prev[1]:<8} 共 {len(lines)} 条  {note}")
            out[series] = {"label": label, "unit": unit, "latest_date": last[0],
                           "latest": last[1], "prev": prev[1], "points": len(lines)}
        except requests.RequestException as exc:
            print(f"{series:<12}{label:<22}失败 {exc}")
    return out


# ==================== E. CFTC 持仓报告 ====================

def probe_cot() -> dict:
    section("E. CFTC 持仓报告（周度，机构多空，免费文本）")
    url = "https://www.cftc.gov/dea/newcot/deafut.txt"
    try:
        resp = requests.get(url, headers={"User-Agent": SINA_HEADERS["User-Agent"]},
                            timeout=40)
        resp.raise_for_status()
    except requests.RequestException as exc:
        print(f"下载失败 {exc}")
        return {}
    gold = None
    for line in resp.text.split("\n"):
        if line.startswith('"GOLD - COMMODITY EXCHANGE INC."'):
            gold = line
            break
    # 注意：文件是定宽 + 逗号的混合格式，这里是**位序验证**而非正式解析
    print(f"文件大小 {len(resp.text)} 字符，找到黄金行: {'OK' if gold else 'NO'}")
    if not gold:
        return {}
    cells = [c.strip() for c in gold.split(",")]
    print("黄金行前 20 段：", cells[:20])
    print("结论：字段为定宽格式，正式实现需按 CFTC 官方 layout 解析；"
          "频率=每周五发布上周二数据 → 只适合做「背景」，不能做触发")
    return {"found": True, "sample": cells[:20], "raw_len": len(resp.text)}


# ==================== main ====================

def main() -> int:
    print(f"探测开始 {now():%Y-%m-%d %H:%M:%S}")
    report: dict = {"probed_at": now().isoformat(timespec="seconds")}

    started = time.time()
    sina_a = probe_sina()
    report["A_sina"] = {"elapsed_s": sina_a["elapsed_s"],
                        "symbols_ok": len(sina_a["data"]),
                        "symbols_total": sina_a["count"]}
    # 复用 A 的原始响应做 B，避免二次请求
    raw = {s: d["fields"] for s, d in sina_a["data"].items()}
    report["B_ratios"] = probe_ratios(raw)
    report["C_sge"] = probe_sge()
    report["D_fred"] = probe_fred()
    report["E_cot"] = probe_cot()

    total = time.time() - started
    section(f"总耗时 {total:.2f}s")
    print("落盘：", REPORT_PATH)
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2, default=str)
    except OSError as exc:
        print("落盘失败", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
