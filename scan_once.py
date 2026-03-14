"""一键全扫描 v2.0 - 运行三大策略 + 输出策略建议"""
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from strategies.sniper import SniperStrategy
from strategies.copy_trade import CopyTradeStrategy
from strategies.signals import SignalStrategy
from utils.token_safety import get_position_suggestion
from config import TRADE_CONFIG, CHAINS

print("=" * 70)
print("  全策略扫描 (SOL链)")
print("=" * 70)

all_results = []

# ==================== 策略一: 新币狙击 ====================
print("\n" + "=" * 70)
print("  策略一: 新币狙击")
print("  规则: 新币(MC<$500K) + 安全检查 + 社交媒体")
print("=" * 70)

sniper = SniperStrategy(chains=["sol"])
try:
    sniper_signals = sniper.scan_once()
    if sniper_signals:
        for s in sniper_signals:
            t = s["token"]
            report = s.get("safety_report")
            score = report.score if report else 0
            stage = s.get("stage", "?")
            amount = s.get("suggested_amount", 0)
            reason = s.get("position_reason", "")
            socials = []
            if t.twitter: socials.append("Twitter")
            if t.website: socials.append("Web")
            if t.telegram: socials.append("TG")
            social_str = "+".join(socials) if socials else "无"

            print(
                f"\n  [{stage:8s}] {t.symbol:12s} | "
                f"MC=${t.market_cap:,.0f} | LP=${t.liquidity:,.0f} | "
                f"持币人={t.holder_count} | 评分={score:.0f}"
            )
            print(f"            地址: {t.address}")
            print(f"            链接: {t.gmgn_url}")
            print(
                f"            社交={social_str} | "
                f"Top10={t.top10_percent:.1f}% | 税={t.buy_tax}/{t.sell_tax}"
            )
            print(
                f"            → 建议买入: {amount} SOL ({reason})"
            )
            print(
                f"            → 止盈: +30%卖30% → +50%卖30% → 翻倍卖30% → 3x清仓"
            )
            print(
                f"            → 止损: -30%硬止损 | 涨50%后激活移动止损(回落15%)"
            )
        all_results.extend(sniper_signals)
    else:
        print("  未发现狙击信号")
finally:
    sniper.close()

# ==================== 策略二: 跟单交易 ====================
print("\n" + "=" * 70)
print("  策略二: 跟单交易 (聪明钱监控)")
print("  规则: 胜率>50% + PNL>$10K + 2+钱包共识=强信号")
print("=" * 70)

copier = CopyTradeStrategy(chains=["sol"])
try:
    copy_signals = copier.scan_once()
    if copy_signals:
        for s in copy_signals:
            if s["type"] in ("CONSENSUS_BUY", "COPY_BUY"):
                t = s["token"]
                is_consensus = s["type"] == "CONSENSUS_BUY"
                label = "共识买入" if is_consensus else "跟单买入"
                suggested = s.get("suggested_amount", 0)
                pos_reason = s.get("position_reason", "")

                print(
                    f"\n  [{label}] {t.symbol:12s} | "
                    f"MC=${t.market_cap:,.0f} | "
                    f"买入方={s['buyer_count']}个钱包 | "
                    f"总额=${s['total_amount_usd']:,.0f} | "
                    f"评分={s['score']:.0f}"
                )
                print(f"            地址: {t.address}")
                print(f"            链接: {t.gmgn_url}")
                buyers = s.get("buyers", [])
                for b in buyers[:3]:
                    print(
                        f"    └ {b['name']:12s} [{b['type']}] "
                        f"PNL=${b['pnl']:,.0f} 胜率={b['win_rate']:.0%}"
                    )
                print(
                    f"            → 建议买入: {suggested} SOL ({pos_reason})"
                )
                if is_consensus:
                    print(
                        f"            → 共识信号加仓20% | "
                        f"联动卖出: 跟踪钱包卖出时自动减仓{TRADE_CONFIG['dev_sell_action_pct']}%"
                    )
            elif s["type"] == "WALLET_BUY":
                t = s["token"]
                print(
                    f"\n  [钱包买入] {s['wallet_name']} → {t.symbol} "
                    f"MC=${t.market_cap:,.0f} 评分={s['score']:.0f}"
                )
            elif s["type"] == "WALLET_SELL":
                print(
                    f"\n  [钱包卖出] {s['wallet_name']} → {s['token_address'][:16]}..."
                    f"\n            → 联动减仓 {TRADE_CONFIG['dev_sell_action_pct']}%"
                )
        all_results.extend(copy_signals)
    else:
        print("  未发现跟单信号")
finally:
    copier.close()

# ==================== 策略三: 技术指标 ====================
print("\n" + "=" * 70)
print("  策略三: 技术指标信号")
print("  规则: 多指标共振(成交量+动量+聪明钱+突破+买压)")
print("=" * 70)

sig = SignalStrategy(chains=["sol"])
try:
    tech_signals = sig.scan_once()
    if tech_signals:
        for s in tech_signals:
            t = s["token"]
            report = s.get("safety_report")
            score = report.score if report else 0
            resonance = f" [多信号共振x{s.get('resonance_count', 1)}]" if s.get("resonance") else ""

            # 仓位建议
            base = TRADE_CONFIG["max_position_sol"]
            pos = get_position_suggestion(report, base) if report else {"amount": 0, "reason": "无"}
            if s.get("resonance") and s.get("resonance_count", 0) >= 2:
                pos["amount"] = round(pos["amount"] * 1.3, 4)
                pos["reason"] += f" + 共振加仓"

            # 信号详情
            extra = ""
            if s["type"] == "MOMENTUM":
                extra = f"触发={'+'.join(s.get('triggers', []))} 强度={s.get('strength', 0):.0f}"
            elif s["type"] == "VOLUME_SURGE":
                extra = f"放量={s.get('surge_ratio', 0):.1f}x均值"
            elif s["type"] == "SM_CONSENSUS":
                extra = f"聪明钱净买入={s.get('net_smart_money', 0)}"
            elif s["type"] == "BREAKOUT":
                extra = f"触发={'+'.join(s.get('triggers', []))}"
            elif s["type"] == "BUY_PRESSURE":
                extra = f"买入金额占比={s.get('buy_ratio', 0):.0%}"

            print(
                f"\n  [{s['type']:15s}] {t.symbol:12s}{resonance}"
            )
            print(f"            地址: {t.address}")
            print(f"            链接: {t.gmgn_url}")
            print(
                f"            MC=${t.market_cap:,.0f} | "
                f"5m={t.change_5m:+.1f}% 1h={t.change_1h:+.1f}% | "
                f"SM={t.smart_buy_24h}买/{t.smart_sell_24h}卖 | "
                f"评分={score:.0f}"
            )
            print(f"            {extra}")
            print(
                f"            → 建议买入: {pos['amount']} SOL ({pos['reason']})"
            )
            print(
                f"            → 止盈: +30%卖30% → +50%卖30% → 翻倍卖30% → 3x清仓"
            )
        all_results.extend(tech_signals)
    else:
        print("  未发现技术信号")
finally:
    sig.close()

# ==================== 汇总 ====================
print("\n" + "=" * 70)
print(f"  扫描完成! 共发现 {len(all_results)} 个信号")
print("=" * 70)

# Top信号排序
scored = [s for s in all_results if s.get("safety_report")]
scored.sort(key=lambda x: x["safety_report"].score, reverse=True)

if scored:
    print("\n  综合排名 Top10:")
    print(f"  {'排名':4s} {'币种':12s} {'策略':16s} {'评分':6s} {'市值':>14s} {'SM':>4s} {'建议'}")
    print("  " + "-" * 80)
    for i, s in enumerate(scored[:10], 1):
        t = s["token"]
        r = s["safety_report"]
        base = TRADE_CONFIG["max_position_sol"]
        pos = get_position_suggestion(r, base)
        status = "PASS" if r.passed else "FAIL"
        print(
            f"  {i:>3}. {t.symbol:12s} {s['type']:16s} "
            f"{r.score:5.0f} {status} "
            f"${t.market_cap:>12,.0f} "
            f"{t.smart_buy_24h:>3} "
            f"{pos['amount']} SOL"
        )
        print(f"       {t.address}")
        print(f"       {t.gmgn_url}")

print(f"""
{'='*70}
  交易规则提醒:
  仓位: 单币<3%总资金, 最多5个持仓, 日限15笔
  止盈: +30%卖30% → +50%卖30% → 翻倍卖30% → 3x清仓
  止损: -30%硬止损 | 涨50%激活移动止损(回落15%)
  时间: 72小时未达3x收益则退出
  DEV联动: 开发者/跟踪钱包卖出>10%自动减仓30%
{'='*70}
""")
