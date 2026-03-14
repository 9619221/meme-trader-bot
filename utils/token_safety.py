"""
代币安全检查和评分系统 v2.0
基于炒币大师方法论优化：
- 5维度评分 (基础/安全/筹码/热度/趋势)，每维度20分，总分100
- 硬性红线一票否决 (蜜罐/有税/老鼠仓)
- 通过线80分
- 分策略差异化标准
"""
from typing import Dict, List
from dataclasses import dataclass, field
from gmgn_api import TokenInfo
from config import FILTER_STANDARDS


@dataclass
class SafetyReport:
    """安全检查报告"""
    passed: bool
    score: float  # 0-100
    risk_level: str  # LOW / MEDIUM / HIGH / EXTREME
    red_flags: List[str]  # 一票否决项
    issues: List[str]
    warnings: List[str]
    positives: List[str]
    # 5维度分项
    score_basic: float = 0  # 基础面
    score_safety: float = 0  # 安全性
    score_chip: float = 0  # 筹码分布
    score_heat: float = 0  # 热度
    score_trend: float = 0  # 趋势/聪明钱


def check_token_safety(token: TokenInfo, strategy: str = "trending") -> SafetyReport:
    """
    综合安全检查 v2.0 — 五维度评分制

    Args:
        token: 代币信息
        strategy: 使用哪套筛选标准 (sniper / trending / copy_trade)

    Returns:
        SafetyReport
    """
    standards = FILTER_STANDARDS.get(strategy, FILTER_STANDARDS["trending"])
    red_flags = []
    issues = []
    warnings = []
    positives = []

    # ================================================================
    # 硬性红线检查 — 任一触发直接 FAIL
    # ================================================================

    # 蜜罐 = 一票否决
    if token.is_honeypot:
        red_flags.append("蜜罐合约! 无法卖出")

    # 买卖税 > 0% = 一票否决 (资料要求: 买卖税必须为0%)
    tax_zero_required = standards.get("tax_zero_required", True)
    if tax_zero_required:
        if token.buy_tax > 0:
            red_flags.append(f"买入税 {token.buy_tax:.1f}% (要求0%)")
        if token.sell_tax > 0:
            red_flags.append(f"卖出税 {token.sell_tax:.1f}% (要求0%)")
    else:
        buy_tax_max = standards.get("buy_tax_max", 0)
        sell_tax_max = standards.get("sell_tax_max", 0)
        if token.buy_tax > buy_tax_max:
            red_flags.append(f"买入税 {token.buy_tax:.1f}% > {buy_tax_max}%")
        if token.sell_tax > sell_tax_max:
            red_flags.append(f"卖出税 {token.sell_tax:.1f}% > {sell_tax_max}%")

    # Top10 > 50% = 一票否决 (资料: >50%大概率貔貅/操控)
    if token.top10_percent > 50:
        red_flags.append(f"Top10持仓 {token.top10_percent:.1f}% > 50% (极度集中)")

    # 老鼠仓 > 0% = 一票否决 (风险警示清单: 老鼠仓必须为0%)
    if token.rat_trader_rate > 0.01:  # >1% 算有老鼠仓
        red_flags.append(f"老鼠仓 {token.rat_trader_percent:.1f}% (要求0%)")

    # 刷量检测 = 警告
    if token.is_wash_trading:
        red_flags.append("检测到刷量交易")

    # 图标盗用 = 警告
    if token.image_dup > 0:
        issues.append(f"图标重复/盗用 (image_dup={token.image_dup})")

    # ================================================================
    # 维度一: 基础面 (20分)
    # 市值范围、流动性、流动性/市值比
    # ================================================================
    score_basic = 0.0

    mc_min = standards.get("mc_min", 0)
    mc_max = standards.get("mc_max", float("inf"))

    # 市值范围 (8分)
    if mc_min <= token.market_cap <= mc_max:
        score_basic += 8
        positives.append(f"市值 ${token.market_cap:,.0f} [合格]")
    elif token.market_cap < mc_min:
        issues.append(f"市值 ${token.market_cap:,.0f} < ${mc_min:,} (过低)")
    elif token.market_cap > mc_max:
        score_basic += 4  # 超上限扣半分
        warnings.append(f"市值 ${token.market_cap:,.0f} > ${mc_max:,} (偏高)")

    # 流动性 (8分)
    liq_min = standards.get("liquidity_min", 0)
    if token.liquidity >= liq_min and liq_min > 0:
        score_basic += 8
        positives.append(f"流动性 ${token.liquidity:,.0f} [合格]")
    elif token.liquidity > 0:
        ratio = token.liquidity / liq_min if liq_min > 0 else 1
        score_basic += max(0, 8 * ratio)
        if ratio < 0.5:
            issues.append(f"流动性 ${token.liquidity:,.0f} < ${liq_min:,} (严重不足)")
        else:
            warnings.append(f"流动性 ${token.liquidity:,.0f} < ${liq_min:,} (偏低)")
    else:
        issues.append("无流动性数据")

    # 流动性/市值比 (4分) — 至少5%
    if token.market_cap > 0:
        liq_ratio = token.liquidity / token.market_cap
        if liq_ratio >= 0.10:
            score_basic += 4
        elif liq_ratio >= 0.05:
            score_basic += 2
        else:
            warnings.append(f"流动性/市值比 {liq_ratio:.1%} 过低 (<5%)")

    # ================================================================
    # 维度二: 安全性 (20分)
    # 蜜罐、买卖税、合约弃权、池子状态
    # ================================================================
    score_safety = 0.0

    # 非蜜罐 (6分)
    if not token.is_honeypot:
        score_safety += 6

    # 买卖税为0 (6分)
    if token.buy_tax == 0 and token.sell_tax == 0:
        score_safety += 6
        positives.append("买卖税 0%/0% [安全]")
    elif token.buy_tax <= 1 and token.sell_tax <= 1:
        score_safety += 3
        warnings.append(f"买入税 {token.buy_tax:.1f}% 卖出税 {token.sell_tax:.1f}%")

    # Mint权限弃权 (3分)
    if token.is_renounced:
        score_safety += 3
        positives.append("Mint权限已弃权 [安全]")
    else:
        warnings.append("Mint权限未弃权")

    # 冻结权限弃权 (2分)
    if token.is_freeze_renounced:
        score_safety += 2
        positives.append("冻结权限已弃权")
    else:
        warnings.append("冻结权限未弃权")

    # 池子Burn状态 (3分) — 资料要求池子100%burn
    if token.burn_status == "burn":
        score_safety += 3
        positives.append("池子已Burn [安全]")
    elif token.burn_status:
        score_safety += 1
        warnings.append(f"池子状态: {token.burn_status}")
    else:
        warnings.append("池子未Burn")


    # ================================================================
    # 维度三: 筹码分布 (20分)
    # Top10集中度、持币人数、捆绑检测
    # ================================================================
    score_chip = 0.0

    # Top10 集中度 (10分)
    top10_max = standards.get("top10_max", 20)
    if token.top10_percent > 0:
        if token.top10_percent <= top10_max:
            score_chip += 10
            positives.append(f"Top10 {token.top10_percent:.1f}% <= {top10_max}% [健康]")
        elif token.top10_percent <= 30:
            score_chip += 5
            warnings.append(f"Top10 {token.top10_percent:.1f}% > {top10_max}% (偏高)")
        elif token.top10_percent <= 50:
            score_chip += 2
            issues.append(f"Top10 {token.top10_percent:.1f}% 集中度高")
        else:
            issues.append(f"Top10 {token.top10_percent:.1f}% 极度集中")
    else:
        score_chip += 5  # 无数据给中间分

    # 持币人数 (6分)
    holders_min = standards.get("holders_min", 0)
    if holders_min > 0 and token.holder_count >= holders_min:
        score_chip += 6
        positives.append(f"持币人数 {token.holder_count:,} [合格]")
    elif token.holder_count >= 100:
        score_chip += 4
        warnings.append(f"持币人数 {token.holder_count} (偏少)")
    elif token.holder_count > 0:
        score_chip += 2
        issues.append(f"持币人数 {token.holder_count} < {holders_min} (过少)")

    # 捆绑交易比例 (4分) — 资料要求 <30%, >50%=一票否决
    if token.bundler_rate > 0:
        if token.bundler_percent > 50:
            issues.append(f"捆绑交易 {token.bundler_percent:.0f}% (极度危险)")
        elif token.bundler_percent > 30:
            issues.append(f"捆绑交易 {token.bundler_percent:.0f}% > 30%")
            score_chip += 1
        elif token.bundler_percent > 10:
            score_chip += 2
            warnings.append(f"捆绑交易 {token.bundler_percent:.0f}%")
        else:
            score_chip += 4
            positives.append(f"捆绑交易 {token.bundler_percent:.0f}% [低]")
    else:
        score_chip += 4  # 无捆绑数据默认通过

    # 钓鱼钱包比例 — 资料要求 <5%
    if token.entrapment_percent > 10:
        issues.append(f"钓鱼钱包 {token.entrapment_percent:.1f}% > 10%")
    elif token.entrapment_percent > 5:
        warnings.append(f"钓鱼钱包 {token.entrapment_percent:.1f}%")

    total_txs = token.buys + token.sells

    # ================================================================
    # 维度四: 热度+叙事 (20分)
    # 社交媒体 + KOL/聪明钱关注 + 交易活跃度 + 叙事信号
    # 资料核心: 热度 > 叙事 > 数据 > 庄家
    # ================================================================
    score_heat = 0.0

    # --- 社交媒体存在 (6分) ---
    # Twitter有讨论 + TG群 + 官网 = 基础热度
    social_pts = 0
    social_items = []
    if token.twitter:
        social_pts += 3
        social_items.append("Twitter")
    if token.website:
        social_pts += 1.5
        social_items.append("Website")
    if token.telegram:
        social_pts += 1.5
        social_items.append("TG")
    score_heat += min(6, social_pts)
    if social_items:
        positives.append(f"社交媒体: {'+'.join(social_items)} ({len(social_items)}个)")
    else:
        issues.append("无任何社交媒体 (无热度来源)")

    # --- KOL/聪明钱关注度 (6分) ---
    # 有KOL持有 + 聪明钱买入 = 市场认可
    attention_pts = 0
    if token.renowned_count >= 5:
        attention_pts += 3
        positives.append(f"知名钱包持有 {token.renowned_count} 个 [强热度]")
    elif token.renowned_count >= 2:
        attention_pts += 2
        positives.append(f"知名钱包持有 {token.renowned_count} 个")
    elif token.renowned_count >= 1:
        attention_pts += 1

    if token.smart_buy_24h >= 3:
        attention_pts += 3
        positives.append(f"聪明钱买入 {token.smart_buy_24h} 笔 [有共识]")
    elif token.smart_buy_24h >= 1:
        attention_pts += 1.5
    score_heat += min(6, attention_pts)

    # --- 交易活跃度 (4分) ---
    # 成交量+交易次数 = 市场参与度
    if token.swaps >= 500 and token.volume_24h >= 100000:
        score_heat += 4
        positives.append(f"交易活跃: {token.swaps}笔 Vol=${token.volume_24h:,.0f}")
    elif token.swaps >= 200 or token.volume_24h >= 50000:
        score_heat += 3
    elif token.swaps >= 100 or token.volume_24h >= 10000:
        score_heat += 2
    elif token.swaps >= 30:
        score_heat += 1
    else:
        warnings.append(f"交易不活跃: {token.swaps}笔")

    # --- 买卖情绪 (4分) ---
    # 买盘 > 卖盘 = 正向情绪
    if total_txs > 0:
        buy_ratio = token.buys / total_txs
        if 0.55 <= buy_ratio <= 0.80:
            score_heat += 4
            positives.append(f"买卖比 {buy_ratio:.0%} 偏多 [看涨]")
        elif 0.45 <= buy_ratio <= 0.55:
            score_heat += 3
        elif buy_ratio > 0.80:
            score_heat += 2
            warnings.append(f"买卖比 {buy_ratio:.0%} 过于集中 (可能刷量)")
        elif buy_ratio < 0.30:
            issues.append(f"买卖比 {buy_ratio:.0%} 严重偏空 [抛售中]")
        else:
            score_heat += 1

    # ================================================================
    # 维度五: 趋势与动量 (20分)
    # 价格趋势、买卖金额比、聪明钱净买入
    # ================================================================
    score_trend = 0.0

    # 聪明钱净方向 (4分) — 买>卖=正向信号
    net_sm = token.smart_buy_24h - token.smart_sell_24h
    if net_sm >= 3:
        score_trend += 4
    elif net_sm >= 1:
        score_trend += 2
    elif net_sm < 0 and token.smart_sell_24h >= 3:
        score_trend -= 2
        issues.append(f"聪明钱净卖出 (买{token.smart_buy_24h}/卖{token.smart_sell_24h})")

    # 买卖金额比 (4分) — 真金白银的方向
    if token.buy_volume + token.sell_volume > 0:
        vol_buy_ratio = token.buy_volume / (token.buy_volume + token.sell_volume)
        if vol_buy_ratio >= 0.60:
            score_trend += 4
            positives.append(f"买入金额占比 {vol_buy_ratio:.0%} [资金流入]")
        elif vol_buy_ratio >= 0.50:
            score_trend += 3
        elif vol_buy_ratio >= 0.40:
            score_trend += 1
        else:
            warnings.append(f"买入金额占比 {vol_buy_ratio:.0%} 卖压大")

    # 价格趋势 (8分)
    trend_score = 0

    # 5分钟涨幅 — 短期动量
    if token.change_5m > 5:
        trend_score += 2
    elif token.change_5m > 0:
        trend_score += 1
    elif token.change_5m < -10:
        trend_score -= 1

    # 1小时涨幅 — 中期趋势
    if token.change_1h > 10:
        trend_score += 3
    elif token.change_1h > 0:
        trend_score += 2
    elif token.change_1h > -5:
        trend_score += 1
    elif token.change_1h < -20:
        trend_score -= 1

    # 24小时涨幅 — 日线趋势
    if token.change_24h > 20:
        trend_score += 3
    elif token.change_24h > 0:
        trend_score += 2
    elif token.change_24h > -10:
        trend_score += 1

    score_trend += max(0, min(8, trend_score))

    # 多时间框架一致性加分 (4分)
    if token.change_5m > 0 and token.change_1h > 0 and token.change_24h > 0:
        score_trend += 4
        positives.append("多周期趋势一致向上 [强势]")
    elif token.change_5m > 0 and token.change_1h > 0:
        score_trend += 2
    elif token.change_5m < -5 and token.change_1h < -10:
        issues.append("多周期下跌趋势")

    # ================================================================
    # 汇总
    # ================================================================

    # 确保每个维度不超过20分
    score_basic = max(0, min(20, score_basic))
    score_safety = max(0, min(20, score_safety))
    score_chip = max(0, min(20, score_chip))
    score_heat = max(0, min(20, score_heat))
    score_trend = max(0, min(20, score_trend))

    total_score = score_basic + score_safety + score_chip + score_heat + score_trend

    # 红线触发 → 直接归零
    if red_flags:
        total_score = 0

    # 风险等级
    if total_score >= 80:
        risk_level = "LOW"
    elif total_score >= 60:
        risk_level = "MEDIUM"
    elif total_score >= 40:
        risk_level = "HIGH"
    else:
        risk_level = "EXTREME"

    # 通过条件: >=80分 且 无红线
    pass_score = standards.get("pass_score", 80)
    passed = total_score >= pass_score and len(red_flags) == 0

    return SafetyReport(
        passed=passed,
        score=total_score,
        risk_level=risk_level,
        red_flags=red_flags,
        issues=issues,
        warnings=warnings,
        positives=positives,
        score_basic=score_basic,
        score_safety=score_safety,
        score_chip=score_chip,
        score_heat=score_heat,
        score_trend=score_trend,
    )


def format_safety_report(token: TokenInfo, report: SafetyReport) -> str:
    """格式化安全报告 v2.0 — 五维度展示"""
    risk_emoji = {
        "LOW": "[LOW]",
        "MEDIUM": "[MED]",
        "HIGH": "[HIGH]",
        "EXTREME": "[!!!]",
    }

    lines = [
        f"{'='*65}",
        f"{risk_emoji.get(report.risk_level, '?')} {token.name} ({token.symbol}) - {token.chain.upper()}",
        f"{'='*65}",
        f"地址: {token.address}",
        f"价格: ${token.price:.10f}" if token.price < 0.01 else f"价格: ${token.price:.6f}",
        f"市值: ${token.market_cap:,.0f} | 流动性: ${token.liquidity:,.0f}",
        f"持币人: {token.holder_count:,} | Top10: {token.top10_percent:.1f}%",
        f"24h 量: ${token.volume_24h:,.0f} | 交易笔数: {token.swaps}",
        f"聪明钱: 买{token.smart_buy_24h} / 卖{token.smart_sell_24h}",
        f"涨跌: 5m {token.change_5m:+.1f}% | 1h {token.change_1h:+.1f}% | 24h {token.change_24h:+.1f}%",
        f"税率: 买{token.buy_tax:.1f}% / 卖{token.sell_tax:.1f}% | Mint弃权: {'是' if token.is_renounced else '否'} | Burn: {token.burn_status or '未知'}",
        f"捆绑: {token.bundler_percent:.0f}% | 老鼠仓: {token.rat_trader_percent:.1f}% | 钓鱼: {token.entrapment_percent:.1f}% | 知名钱包: {token.renowned_count}",
        "",
        f"--- 五维度评分 (总分: {report.score:.0f}/100) ---",
        f"  基础面: {report.score_basic:.0f}/20  安全性: {report.score_safety:.0f}/20  "
        f"筹码: {report.score_chip:.0f}/20  热度: {report.score_heat:.0f}/20  "
        f"趋势: {report.score_trend:.0f}/20",
        f"  风险: {report.risk_level} | 结果: {'PASS' if report.passed else 'FAIL'}",
    ]

    if report.red_flags:
        lines.append(f"\n[红线] 一票否决:")
        for rf in report.red_flags:
            lines.append(f"  !! {rf}")

    if report.issues:
        lines.append(f"\n[问题]:")
        for issue in report.issues:
            lines.append(f"  x {issue}")

    if report.warnings:
        lines.append(f"\n[警告]:")
        for w in report.warnings:
            lines.append(f"  ! {w}")

    if report.positives:
        lines.append(f"\n[通过]:")
        for p in report.positives:
            lines.append(f"  + {p}")

    lines.append(f"\nGMGN: {token.gmgn_url}")
    return "\n".join(lines)


def get_position_suggestion(report: SafetyReport, base_amount: float) -> dict:
    """
    根据评分建议仓位大小

    基于资料方法论:
    - 80-100分: 100% 基础仓位
    - 70-79分: 60% 基础仓位
    - 60-69分: 30% 基础仓位 (仅copy_trade策略可用)
    - <60分: 不建议

    Returns:
        {"amount": float, "reason": str}
    """
    if not report.passed:
        return {"amount": 0, "reason": "未通过安全检查"}

    if report.score >= 90:
        factor = 1.0
        reason = "高分 (>90), 满仓位"
    elif report.score >= 80:
        factor = 0.8
        reason = "合格 (>80), 80%仓位"
    elif report.score >= 70:
        factor = 0.5
        reason = "中等 (>70), 50%仓位"
    else:
        factor = 0.3
        reason = "偏低 (>60), 轻仓试水"

    return {
        "amount": round(base_amount * factor, 4),
        "reason": reason,
    }
