"""综合验证脚本 - 测试评分系统 + GMGN API 字段映射"""
from gmgn_api import GmgnAPI
from utils.token_safety import check_token_safety

api = GmgnAPI()

tests = [
    ("swaps", "desc", "交易量排序"),
    ("volume", "desc", "成交额排序"),
    ("smartmoney", "desc", "聪明钱排序"),
]

for orderby, direction, label in tests:
    print(f"\n===== {label} ({orderby}) =====")
    tokens = api.get_trending(
        chain="sol", period="1h", orderby=orderby,
        direction=direction, filters=["not_honeypot"], limit=5
    )
    for t in tokens:
        report = check_token_safety(t, "trending")
        status = "PASS" if report.passed else "FAIL"
        flags = ", ".join(report.red_flags) if report.red_flags else ""
        issues = ", ".join(report.issues[:2]) if report.issues else ""
        print(
            f"{t.symbol:12s} MC=${t.market_cap:>12,.0f} | "
            f"5m={t.change_5m:+6.1f}% 1h={t.change_1h:+6.1f}% | "
            f"SM={t.smart_buy_24h}/{t.smart_sell_24h} | "
            f"Top10={t.top10_percent:.1f}% | "
            f"Tax={t.buy_tax}/{t.sell_tax} | "
            f"Score={report.score:.0f} {status}"
        )
        print(
            f"             基础={report.score_basic:.0f} "
            f"安全={report.score_safety:.0f} "
            f"筹码={report.score_chip:.0f} "
            f"热度={report.score_heat:.0f} "
            f"趋势={report.score_trend:.0f}"
            + (f" | 红旗: {flags}" if flags else "")
            + (f" | 问题: {issues}" if issues else "")
        )

# 新币狙击
print("\n===== 新币狙击 (new_pairs) =====")
new_tokens = api.get_new_pairs(chain="sol", limit=5)
for t in new_tokens:
    report = check_token_safety(t, "sniper")
    status = "PASS" if report.passed else "FAIL"
    flags = ", ".join(report.red_flags) if report.red_flags else ""
    print(
        f"{t.symbol:12s} MC=${t.market_cap:>12,.0f} | "
        f"Holders={t.holder_count} | "
        f"LP=${t.liquidity:,.0f} | "
        f"Score={report.score:.0f} {status}"
    )
    print(
        f"             基础={report.score_basic:.0f} "
        f"安全={report.score_safety:.0f} "
        f"筹码={report.score_chip:.0f} "
        f"热度={report.score_heat:.0f} "
        f"趋势={report.score_trend:.0f}"
        + (f" | 红旗: {flags}" if flags else "")
    )

api.close()
print("\n===== 验证完成 =====")
