#!/usr/bin/env python3
"""
Meme币自动交易系统 v2.0 - 主入口
支持: Solana + BSC | 策略: 新币狙击 / 跟单交易 / 技术指标

用法:
  python main.py scan          # 扫描热门代币
  python main.py sniper        # 新币狙击模式
  python main.py copy          # 跟单交易模式
  python main.py signal        # 技术指标模式
  python main.py auto          # 全自动模式 (三策略并行)
  python main.py info <地址>   # 查询代币详情
  python main.py portfolio     # 查看当前持仓
"""
import sys
import os
import time
import argparse
import threading
from datetime import datetime
from typing import Dict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    CHAINS, TRADE_CONFIG, DRY_RUN, SCAN_INTERVALS,
    FILTER_STANDARDS,
)
from gmgn_api import GmgnAPI, TokenInfo, scan_trending, get_token_detail
from utils.token_safety import check_token_safety, format_safety_report, get_position_suggestion
from utils.position_manager import position_manager, PositionManager
from utils.logger import log
from utils.notifier import notifier
from chains.solana import SolanaChain
from chains.bsc import BSCChain
from strategies.sniper import SniperStrategy
from strategies.copy_trade import CopyTradeStrategy
from strategies.signals import SignalStrategy


# ==================== 交易执行器 v2.0 ====================
class TradeExecutor:
    """
    交易执行管理 v2.0
    集成 PositionManager: 阶梯止盈 / 移动止损 / 时间止损 / DEV联动
    """

    def __init__(self):
        self.chains = {}
        self.pm = position_manager  # 持仓管理器单例
        self.api = GmgnAPI()

    def get_chain(self, chain: str):
        """获取链实例 (懒加载)"""
        if chain not in self.chains:
            if chain == "sol":
                self.chains[chain] = SolanaChain()
            elif chain == "bsc":
                self.chains[chain] = BSCChain()
        return self.chains.get(chain)

    def _simulate_buy_price(self, token: TokenInfo, amount: float) -> float:
        """
        模拟真实买入价格 — 考虑滑点 + 价格影响 + MEV风险

        真实DEX交易中的成本来源:
        1. DEX协议费 (已在config的buy_fee_pct中计算)
        2. 滑点: AMM曲线导致实际成交价高于报价, 与池子深度和交易量有关
        3. 价格影响(Price Impact): 大额交易对池子的冲击
        4. MEV/夹击: 三明治攻击导致的额外损耗 (即使开了anti_mev也不能完全避免)

        计算公式:
        - 基础滑点 = 0.3% ~ 2% (根据流动性和市值)
        - 价格影响 = 交易金额 / 流动性 * 调节系数
        - MEV损耗 = 0.1% ~ 0.5% (随机波动)
        """
        import random
        price = token.price
        mc = token.market_cap or 50000
        liquidity = getattr(token, 'liquidity', 0) or mc * 0.1  # 估算流动性

        # 1. 基础滑点: 市值越小越大
        if mc < 50000:
            base_slippage = random.uniform(1.0, 3.0)  # 小市值: 1-3%
        elif mc < 200000:
            base_slippage = random.uniform(0.5, 1.5)  # 中市值: 0.5-1.5%
        elif mc < 1000000:
            base_slippage = random.uniform(0.3, 0.8)  # 大市值: 0.3-0.8%
        else:
            base_slippage = random.uniform(0.1, 0.5)  # 蓝筹: 0.1-0.5%

        # 2. 价格影响: 交易额占流动性的比例
        # SOL约$150, BNB约$600
        native_usd = 150 if token.chain == "sol" else 600
        trade_usd = amount * native_usd
        if liquidity > 0:
            price_impact = (trade_usd / liquidity) * 100 * 0.5  # 0.5倍调节
            price_impact = min(price_impact, 5.0)  # 最大5%
        else:
            price_impact = random.uniform(0.5, 2.0)

        # 3. MEV/夹击损耗 (随机, 模拟真实环境)
        if TRADE_CONFIG.get("anti_mev"):
            mev_cost = random.uniform(0.0, 0.3)  # 开了anti_mev: 0-0.3%
        else:
            mev_cost = random.uniform(0.1, 0.8)  # 没开: 0.1-0.8%

        total_cost_pct = base_slippage + price_impact + mev_cost
        simulated_price = price * (1 + total_cost_pct / 100)

        log.info(
            f"[模拟] {token.symbol} 价格模拟: "
            f"滑点{base_slippage:.2f}% + 影响{price_impact:.2f}% + MEV{mev_cost:.2f}% "
            f"= 总成本+{total_cost_pct:.2f}%"
        )
        return simulated_price

    def _simulate_sell_price(self, pos, sell_percent: float) -> float:
        """
        模拟真实卖出价格 — 卖出时价格会比当前价更低

        卖出的额外成本:
        1. 卖出滑点通常比买入更大 (AMM卖出方向流动性较差)
        2. 大量卖出的价格影响
        3. 恐慌卖出时滑点更大
        """
        import random
        price = pos.current_price
        mc_estimate = price * 1e9 if price < 0.001 else price * 1e6  # 粗估MC

        # 卖出滑点比买入大 1.2-1.5倍
        if mc_estimate < 50000:
            base_slippage = random.uniform(1.5, 4.0)
        elif mc_estimate < 200000:
            base_slippage = random.uniform(0.8, 2.0)
        elif mc_estimate < 1000000:
            base_slippage = random.uniform(0.4, 1.2)
        else:
            base_slippage = random.uniform(0.2, 0.6)

        # 卖出占比越大, 价格影响越大
        impact = sell_percent / 100 * random.uniform(0.3, 1.5)
        impact = min(impact, 3.0)

        # MEV
        mev = random.uniform(0.0, 0.3) if TRADE_CONFIG.get("anti_mev") else random.uniform(0.1, 0.6)

        total_cost = base_slippage + impact + mev
        return price * (1 - total_cost / 100)

    def execute_buy(self, token: TokenInfo, amount: float = None,
                    strategy: str = "", score: float = 0):
        """
        执行买入
        - 接入 PositionManager 记录持仓
        - 使用 get_position_suggestion 计算实际仓位
        """
        # 检查是否可以开仓
        can_open, reason = self.pm.can_open_position()
        if not can_open:
            log.warning(f"[交易] 无法开仓: {reason}")
            return None

        # 计算买入金额
        if amount is None:
            if token.chain == "sol":
                amount = TRADE_CONFIG["max_position_sol"]
            else:
                amount = TRADE_CONFIG["max_position_bnb"]

        chain_obj = self.get_chain(token.chain)
        if not chain_obj:
            log.error(f"[交易] 不支持的链: {token.chain}")
            return None

        native = CHAINS[token.chain]["native_token"]

        if DRY_RUN:
            # 模拟真实交易成本: 滑点 + 价格影响
            simulated_price = self._simulate_buy_price(token, amount)
            log.info(
                f"[模拟买入] {token.symbol} | {amount} {native} | "
                f"价格: ${simulated_price:.10f} (名义${token.price:.10f}, "
                f"滑点+价格影响{((simulated_price-token.price)/token.price*100):+.2f}%) | "
                f"MC: ${token.market_cap:,.0f} | 策略: {strategy} | 评分: {score:.0f}"
            )
            # 模拟模式也记录持仓 (用模拟后的真实价格)
            self.pm.open_position(
                token_address=token.address,
                chain=token.chain,
                symbol=token.symbol,
                entry_price=simulated_price,
                entry_amount=amount,
                strategy=strategy,
                score=score,
                tx_hash="DRY_RUN",
            )
            notifier.send_trade("BUY", token.symbol, token.chain, amount, "DRY_RUN")
            return True

        # 实盘执行
        result = chain_obj.buy(token.address, amount, TRADE_CONFIG["slippage"])

        if result.success:
            self.pm.open_position(
                token_address=token.address,
                chain=token.chain,
                symbol=token.symbol,
                entry_price=token.price,
                entry_amount=amount,
                strategy=strategy,
                score=score,
                tx_hash=result.tx_hash,
            )
            notifier.send_trade("BUY", token.symbol, token.chain, amount, result.tx_hash)
            log.info(
                f"[买入成功] {token.symbol} | {amount} {native} | "
                f"TX: {result.tx_hash}"
            )
        else:
            log.error(f"[买入失败] {token.symbol} | {result.error}")

        return result

    def execute_sell(self, token_address: str, chain: str,
                     sell_percent: float = 100, reason: str = ""):
        """
        执行卖出
        - 接入 PositionManager 记录卖出
        """
        chain_obj = self.get_chain(chain)
        if not chain_obj:
            return None

        pos = self.pm.positions.get(token_address)
        symbol = pos.symbol if pos else token_address[:8]

        if DRY_RUN:
            # 模拟卖出滑点: 先用模拟价格更新当前价, 再记录卖出
            if pos:
                sim_sell_price = self._simulate_sell_price(pos, sell_percent)
                price_drop = (pos.current_price - sim_sell_price) / pos.current_price * 100 if pos.current_price > 0 else 0
                log.info(
                    f"[模拟卖出] {symbol} | 卖出 {sell_percent:.0f}% | "
                    f"卖出价: ${sim_sell_price:.10f} (滑点-{price_drop:.2f}%) | 原因: {reason}"
                )
                # 用模拟的卖出价更新当前价格, 让盈亏计算更真实
                self.pm.update_price(token_address, sim_sell_price)
            else:
                log.info(
                    f"[模拟卖出] {symbol} | 卖出 {sell_percent:.0f}% | 原因: {reason}"
                )
            self.pm.record_sell(token_address, sell_percent, reason, "DRY_RUN")
            notifier.send_trade("SELL", symbol, chain, 0, "DRY_RUN")
            return True

        result = chain_obj.sell(token_address, sell_percent, TRADE_CONFIG["slippage"])

        if result.success:
            self.pm.record_sell(token_address, sell_percent, reason, result.tx_hash)
            notifier.send_trade("SELL", symbol, chain, 0, result.tx_hash)
            log.info(
                f"[卖出成功] {symbol} | {sell_percent:.0f}% | "
                f"原因: {reason} | TX: {result.tx_hash}"
            )
        else:
            log.error(f"[卖出失败] {symbol} | {result.error}")

        return result

    def monitor_positions(self):
        """
        持仓监控 - 检查阶梯止盈 / 移动止损 / 时间止损
        由 PositionManager.update_price() 返回需要执行的动作
        """
        if not self.pm.positions:
            return

        # 按链分组获取价格
        chain_addrs: Dict[str, list] = {}
        for addr, pos in self.pm.positions.items():
            chain_addrs.setdefault(pos.chain, []).append(addr)

        all_prices: Dict[str, float] = {}

        for chain, addrs in chain_addrs.items():
            if DRY_RUN:
                # 模拟盘: 用GMGN API批量查价
                try:
                    prices = self.api.get_token_prices(chain, addrs)
                    all_prices.update(prices)
                except Exception as e:
                    log.error(f"[监控] 获取价格失败: {e}")
            else:
                # 实盘: 用链对象逐个查价
                chain_obj = self.get_chain(chain)
                if chain_obj:
                    for addr in addrs:
                        try:
                            price = chain_obj.get_token_price(addr)
                            if price > 0:
                                all_prices[addr] = price
                        except Exception:
                            pass

        for addr, pos in list(self.pm.positions.items()):
            current_price = all_prices.get(addr, 0)
            if current_price <= 0:
                continue

            # 更新价格 → PositionManager 返回操作列表
            actions = self.pm.update_price(addr, current_price)

            # 执行操作
            for action in actions:
                self.execute_sell(
                    token_address=action["token_address"],
                    chain=pos.chain,
                    sell_percent=action["sell_percent"],
                    reason=action["reason"],
                )

                # 通知
                notifier.send_message(
                    f"[{action['action']}] {action['symbol']} | "
                    f"卖出 {action['sell_percent']:.0f}% | "
                    f"盈亏: {action['pnl_percent']:+.1f}% | "
                    f"原因: {action['reason']}"
                )


# ==================== 信号处理器 ====================
executor = TradeExecutor()


def handle_sniper_signal(signal: dict):
    """处理狙击信号 → 评分建议仓位 → 执行买入"""
    token = signal["token"]
    report = signal["safety_report"]
    suggested = signal.get("suggested_amount", 0)
    pos_reason = signal.get("position_reason", "")

    # 如果没有建议金额，重新计算
    if not suggested:
        base = TRADE_CONFIG["max_position_sol"] if token.chain == "sol" else TRADE_CONFIG["max_position_bnb"]
        position = get_position_suggestion(report, base)
        suggested = position["amount"]
        pos_reason = position["reason"]

    log.info(
        f"[自动] 狙击信号 → {token.symbol} | "
        f"评分={report.score:.0f} | "
        f"建议={suggested} {CHAINS[token.chain]['native_token']} | "
        f"({pos_reason})"
    )

    notifier.send_signal(
        "SNIPER", token.symbol, token.chain,
        token.market_cap, report.score, token.gmgn_url,
        f"阶段: {token.age_minutes:.0f}min | 持币人: {token.holder_count} | "
        f"仓位: {suggested} | {pos_reason}"
    )

    pass_score = FILTER_STANDARDS.get("sniper", {}).get("pass_score", 70)
    if report.score >= pass_score and suggested > 0:
        executor.execute_buy(
            token, amount=suggested,
            strategy="sniper", score=report.score
        )


def handle_copy_signal(signal: dict):
    """处理跟单信号 → 共识加仓 → 联动卖出"""
    signal_type = signal.get("type", "")

    if signal_type in ("CONSENSUS_BUY", "COPY_BUY"):
        token = signal["token"]
        report = signal["safety_report"]
        suggested = signal.get("suggested_amount", 0)

        log.info(
            f"[自动] {'共识' if signal_type == 'CONSENSUS_BUY' else '跟单'}信号 → "
            f"{token.symbol} | 评分={report.score:.0f} | "
            f"买入方={signal['buyer_count']}个 | "
            f"总额=${signal['total_amount_usd']:,.0f} | "
            f"建议仓位={suggested}"
        )

        notifier.send_signal(
            signal_type, token.symbol, token.chain,
            token.market_cap, report.score, token.gmgn_url,
            f"买入方: {signal['buyer_count']}个钱包 | "
            f"总额: ${signal['total_amount_usd']:,.0f} | "
            f"建议: {suggested} | {signal.get('position_reason', '')}"
        )

        pass_score = FILTER_STANDARDS.get("copy_trade", {}).get("pass_score", 70)
        if report.score >= pass_score and suggested > 0:
            executor.execute_buy(
                token, amount=suggested,
                strategy=signal_type.lower(), score=report.score
            )

    elif signal_type == "WALLET_BUY":
        token = signal["token"]
        report = signal["safety_report"]
        base = TRADE_CONFIG["max_position_sol"] if signal["chain"] == "sol" else TRADE_CONFIG["max_position_bnb"]
        position = get_position_suggestion(report, base)

        log.info(
            f"[自动] 钱包买入 → {signal['wallet_name']} 买 {token.symbol} | "
            f"评分={report.score:.0f} | 建议={position['amount']}"
        )

        pass_score = FILTER_STANDARDS.get("copy_trade", {}).get("pass_score", 70)
        if report.score >= pass_score and position["amount"] > 0:
            executor.execute_buy(
                token, amount=position["amount"],
                strategy="wallet_copy", score=report.score
            )

    elif signal_type == "WALLET_SELL":
        # 联动卖出 — 跟单钱包卖出，自己也减仓
        token_addr = signal.get("token_address", "")
        if token_addr in executor.pm.positions:
            dev_action = TRADE_CONFIG.get("dev_sell_action_pct", 30)
            log.info(
                f"[自动] 联动卖出 → {signal['wallet_name']} 卖出 | "
                f"跟卖 {dev_action}%"
            )
            executor.execute_sell(
                token_addr, signal["chain"],
                sell_percent=dev_action,
                reason=f"联动卖出: {signal['wallet_name']}卖出"
            )


def handle_signal_strategy(signal: dict):
    """处理技术指标信号 → 强度决定仓位"""
    token = signal.get("token")
    if not token:
        return
    report = signal.get("safety_report")
    if not report:
        return

    # 根据信号强度调整仓位
    base = TRADE_CONFIG["max_position_sol"] if token.chain == "sol" else TRADE_CONFIG["max_position_bnb"]
    position = get_position_suggestion(report, base)

    # 共振信号加仓
    if signal.get("resonance") and signal.get("resonance_count", 0) >= 2:
        position["amount"] = round(position["amount"] * 1.3, 4)
        position["reason"] += f" + 共振x{signal['resonance_count']}"

    strength = signal.get("strength", 0)
    triggers = signal.get("triggers", [])

    log.info(
        f"[自动] {signal['type']}信号 → {token.symbol} | "
        f"评分={report.score:.0f} | 强度={strength:.0f} | "
        f"建议={position['amount']} | {position['reason']}"
    )

    notifier.send_signal(
        signal["type"], token.symbol, token.chain,
        token.market_cap, report.score, token.gmgn_url,
        f"强度: {strength:.0f} | 触发: {'+'.join(triggers) if triggers else signal['type']} | "
        f"建议: {position['amount']} | {position['reason']}"
    )

    pass_score = FILTER_STANDARDS.get("signal", {}).get("pass_score", 80)
    if report.score >= pass_score and position["amount"] > 0:
        executor.execute_buy(
            token, amount=position["amount"],
            strategy=signal["type"].lower(), score=report.score
        )


# ==================== 命令处理 ====================
def cmd_scan(args):
    """扫描热门代币"""
    chains = args.chains.split(",")
    period = args.period

    api = GmgnAPI()
    for chain in chains:
        print(f"\n{'='*70}")
        print(f"[{chain.upper()}] 热门代币 (周期: {period}, 排序: {args.orderby})")
        print(f"{'='*70}")

        tokens = api.get_trending(
            chain=chain, period=period, orderby=args.orderby,
            filters=["not_honeypot"], limit=args.limit
        )

        for i, token in enumerate(tokens, 1):
            report = check_token_safety(token, "trending")
            status = "PASS" if report.passed else "FAIL"

            # 仓位建议
            base = TRADE_CONFIG["max_position_sol"] if chain == "sol" else TRADE_CONFIG["max_position_bnb"]
            pos = get_position_suggestion(report, base)
            native = CHAINS[chain]["native_token"]

            print(
                f"{i:>3}. [{status}] {token.symbol:12s} "
                f"MC=${token.market_cap:>12,.0f} "
                f"Vol=${token.volume_24h:>12,.0f} "
                f"Holders={token.holder_count:>6} "
                f"Top10={token.top10_percent:5.1f}% "
                f"Score={report.score:>3.0f} "
                f"SM={token.smart_buy_24h}b/{token.smart_sell_24h}s"
            )
            if report.passed:
                print(
                    f"     → 建议: {pos['amount']} {native} | "
                    f"止盈: +30%卖30%, +50%卖30%, 翻倍卖30%, 3x清仓 | "
                    f"止损: -30% | 移动止损: 涨50%后激活, 回落15%"
                )

    api.close()


def cmd_info(args):
    """查询代币详情"""
    address = args.address
    chain = args.chain

    api = GmgnAPI()
    token = api.get_token_info(chain, address)

    if token:
        report = check_token_safety(token, "trending")
        print(format_safety_report(token, report))

        # 仓位建议
        base = TRADE_CONFIG["max_position_sol"] if chain == "sol" else TRADE_CONFIG["max_position_bnb"]
        pos = get_position_suggestion(report, base)
        native = CHAINS[chain]["native_token"]

        print(f"\n{'='*50}")
        print(f"交易策略:")
        print(f"  建议仓位: {pos['amount']} {native} ({pos['reason']})")
        print(f"  阶梯止盈:")
        for stage in TRADE_CONFIG["take_profit_stages"]:
            print(f"    涨 {stage['gain_pct']}% → 卖出 {stage['sell_pct']}%")
        print(f"  硬止损: {TRADE_CONFIG['stop_loss_percent']}%")
        print(f"  移动止损: 涨{TRADE_CONFIG['trailing_stop_activate']}%后激活, 从高点回落{TRADE_CONFIG['trailing_stop_percent']}%触发")
        print(f"  时间止损: {TRADE_CONFIG['max_hold_hours']}小时内未达{TRADE_CONFIG['min_profit_for_hold']}%则退出")

        security = api.get_token_security(chain, address)
        if security:
            print(f"\n[链上安全检查]:")
            for k, v in security.items():
                if isinstance(v, (str, int, float, bool)):
                    print(f"  {k}: {v}")
    else:
        print(f"未找到代币: {address}")

    api.close()


def cmd_sniper(args):
    """新币狙击"""
    chains = args.chains.split(",")
    strategy = SniperStrategy(chains=chains, on_signal=handle_sniper_signal)
    strategy.run_loop(interval=args.interval)


def cmd_copy(args):
    """跟单交易"""
    chains = args.chains.split(",")
    strategy = CopyTradeStrategy(chains=chains, on_signal=handle_copy_signal)
    strategy.run_loop(interval=args.interval)


def cmd_signal(args):
    """技术指标"""
    chains = args.chains.split(",")
    strategy = SignalStrategy(chains=chains, on_signal=handle_signal_strategy)
    strategy.run_loop(interval=args.interval)


def cmd_portfolio(args):
    """查看当前持仓"""
    print(position_manager.get_portfolio_summary())


def cmd_auto(args):
    """全自动模式 - 三策略并行 + 持仓监控"""
    chains = args.chains.split(",")
    mode_str = "模拟模式 (DRY RUN)" if DRY_RUN else "实盘模式 (LIVE)"

    print(f"""
{'='*60}
  Meme币自动交易系统 v2.0
  模式: {mode_str}
  链: {', '.join(c.upper() for c in chains)}
  策略: 狙击 + 跟单 + 技术指标
{'='*60}
  仓位管理:
    单笔上限: {TRADE_CONFIG['max_position_sol']} SOL / {TRADE_CONFIG['max_position_bnb']} BNB
    最大持仓: {TRADE_CONFIG['max_open_positions']} 个
    日最大交易: {TRADE_CONFIG['max_daily_trades']} 次
  止盈止损:
    阶梯止盈: +30%卖30% → +50%卖30% → 翻倍卖30% → 3x清仓
    硬止损: {TRADE_CONFIG['stop_loss_percent']}%
    移动止损: 涨{TRADE_CONFIG['trailing_stop_activate']}%激活, 回落{TRADE_CONFIG['trailing_stop_percent']}%
    时间止损: {TRADE_CONFIG['max_hold_hours']}h内未达{TRADE_CONFIG['min_profit_for_hold']}%退出
{'='*60}
""")

    if not DRY_RUN:
        print("!!! 警告: 当前为实盘模式，将执行真实交易 !!!")
        print("    设置 DRY_RUN = True 可切换为模拟模式")
        print()

    # 启动三个策略线程
    threads = []

    sniper = SniperStrategy(chains=chains, on_signal=handle_sniper_signal)
    t1 = threading.Thread(target=sniper.run_loop, name="Sniper", daemon=True)
    threads.append(t1)

    copy = CopyTradeStrategy(chains=chains, on_signal=handle_copy_signal)
    t2 = threading.Thread(target=copy.run_loop, name="CopyTrade", daemon=True)
    threads.append(t2)

    signal = SignalStrategy(chains=chains, on_signal=handle_signal_strategy)
    t3 = threading.Thread(target=signal.run_loop, name="Signal", daemon=True)
    threads.append(t3)

    for t in threads:
        t.start()
        log.info(f"已启动策略线程: {t.name}")

    # 主线程: 持仓监控 (阶梯止盈 + 移动止损 + 时间止损)
    try:
        last_daily_reset = datetime.now().date()

        while True:
            # 持仓监控 → PositionManager 检查止盈止损
            executor.monitor_positions()

            # 每日重置
            today = datetime.now().date()
            if today != last_daily_reset:
                position_manager.reset_daily()
                last_daily_reset = today

            # 状态输出
            pos_count = len(position_manager.positions)
            trade_count = position_manager.daily_trades
            log.info(
                f"[状态] 持仓: {pos_count}/{TRADE_CONFIG['max_open_positions']} | "
                f"今日交易: {trade_count}/{TRADE_CONFIG['max_daily_trades']} | "
                f"今日亏损: {position_manager.daily_loss:.1f}%"
            )

            # 持仓概览
            if pos_count > 0:
                log.info(position_manager.get_portfolio_summary())

            time.sleep(SCAN_INTERVALS["monitor"])

    except KeyboardInterrupt:
        log.info("停止所有策略...")
        sniper.close()
        copy.close()
        signal.close()
        print("\n已停止")


# ==================== CLI ====================
def main():
    parser = argparse.ArgumentParser(
        description="Meme币自动交易系统 v2.0",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py scan                           # 扫描 SOL 热门
  python main.py scan -c sol,bsc -p 5m          # 扫描 SOL+BSC 5分钟热门
  python main.py scan -o smartmoney             # 按聪明钱排序
  python main.py info <代币地址>                 # 查询代币详情 + 交易策略
  python main.py sniper                          # 启动狙击模式
  python main.py copy                            # 启动跟单模式
  python main.py signal                          # 启动指标模式
  python main.py auto                            # 全自动模式
  python main.py auto -c sol,bsc                 # 双链全自动
  python main.py portfolio                       # 查看当前持仓
        """
    )

    sub = parser.add_subparsers(dest="command")

    # scan
    p_scan = sub.add_parser("scan", help="扫描热门代币")
    p_scan.add_argument("-c", "--chains", default="sol", help="链 (sol,bsc)")
    p_scan.add_argument("-p", "--period", default="1h", help="周期 (1m/5m/1h/6h/24h)")
    p_scan.add_argument("-o", "--orderby", default="swaps", help="排序 (swaps/volume/marketcap/smartmoney/holder_count)")
    p_scan.add_argument("-l", "--limit", type=int, default=20, help="数量")
    p_scan.set_defaults(func=cmd_scan)

    # info
    p_info = sub.add_parser("info", help="查询代币详情")
    p_info.add_argument("address", help="代币合约地址")
    p_info.add_argument("-c", "--chain", default="sol", help="链")
    p_info.set_defaults(func=cmd_info)

    # sniper
    p_sniper = sub.add_parser("sniper", help="新币狙击模式")
    p_sniper.add_argument("-c", "--chains", default="sol", help="链")
    p_sniper.add_argument("-i", "--interval", type=int, default=10, help="扫描间隔(秒)")
    p_sniper.set_defaults(func=cmd_sniper)

    # copy
    p_copy = sub.add_parser("copy", help="跟单交易模式")
    p_copy.add_argument("-c", "--chains", default="sol", help="链")
    p_copy.add_argument("-i", "--interval", type=int, default=15, help="扫描间隔(秒)")
    p_copy.set_defaults(func=cmd_copy)

    # signal
    p_signal = sub.add_parser("signal", help="技术指标模式")
    p_signal.add_argument("-c", "--chains", default="sol", help="链")
    p_signal.add_argument("-i", "--interval", type=int, default=60, help="扫描间隔(秒)")
    p_signal.set_defaults(func=cmd_signal)

    # portfolio
    p_port = sub.add_parser("portfolio", help="查看当前持仓")
    p_port.set_defaults(func=cmd_portfolio)

    # auto
    p_auto = sub.add_parser("auto", help="全自动模式")
    p_auto.add_argument("-c", "--chains", default="sol", help="链")
    p_auto.set_defaults(func=cmd_auto)

    args = parser.parse_args()

    if args.command:
        args.func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
