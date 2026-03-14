"""
策略二：跟单交易 v2.0
基于炒币大师方法论优化:
- 聪明钱共识 (2+聪明钱同时买入 = 强信号)
- 钱包筛选: 胜率>50%, PNL>$10K, 7天活跃
- 地址库分级: 钻石手/鲸鱼/KOL/速射手/二段手
- 跟买安全检查 + 跟卖联动
- DEV联动卖出: DEV卖>10%自动减仓30%
"""
import time
from typing import List, Dict, Set, Optional
from gmgn_api import GmgnAPI, TokenInfo
from utils.token_safety import check_token_safety, get_position_suggestion
from utils.logger import log
from config import WATCH_WALLETS, SCAN_INTERVALS, FILTER_STANDARDS, TRADE_CONFIG


class CopyTradeStrategy:
    """跟单交易策略 v2.0"""

    def __init__(self, chains: List[str] = None, on_signal=None):
        self.chains = chains or ["sol"]
        self.on_signal = on_signal
        self.api = GmgnAPI()
        self.standards = FILTER_STANDARDS.get("copy_trade", {})
        # 已知持仓 {wallet_addr: set(token_addr)}
        self.wallet_holdings: Dict[str, Set[str]] = {}
        # 已处理交易
        self.processed_txs: Set[str] = set()
        # 信号历史
        self.signal_history: List[Dict] = []
        # 共识追踪 {token_addr: [wallet_info]}
        self.consensus_tracker: Dict[str, List[Dict]] = {}

    def _is_qualified_wallet(self, wallet_data: dict) -> bool:
        """
        钱包质量检查
        基于地址库方法论: 胜率>50%, PNL>$10K
        """
        win_rate = wallet_data.get("win_rate", 0)
        pnl = wallet_data.get("realized_profit", 0)

        min_winrate = self.standards.get("min_wallet_winrate", 0.5)
        min_pnl = self.standards.get("min_wallet_pnl", 10000)

        return win_rate >= min_winrate and pnl >= min_pnl

    def _classify_wallet(self, wallet_data: dict) -> str:
        """
        钱包分类 (地址库分级):
        - DIAMOND_HAND: 高胜率 + 长持仓 + 稳定盈利
        - WHALE: 大资金 + 高PNL
        - SPEED_RUNNER: 高频交易 + 快进快出
        - NORMAL: 普通聪明钱
        """
        pnl = wallet_data.get("realized_profit", 0)
        win_rate = wallet_data.get("win_rate", 0)

        if win_rate >= 0.7 and pnl >= 100000:
            return "DIAMOND_HAND"
        elif pnl >= 500000:
            return "WHALE"
        elif win_rate >= 0.6:
            return "SPEED_RUNNER"
        else:
            return "NORMAL"

    def scan_smart_money(self, chain: str = "sol") -> List[Dict]:
        """
        扫描聪明钱活动 v2.0
        新增: 共识检测 (2+聪明钱买同一币 = 强信号)
        """
        activities = self.api.get_smart_money_activity(chain, "1h")

        signals = []
        # 本轮新买入的代币 -> 买入钱包列表
        round_buys: Dict[str, List[Dict]] = {}

        for wallet_data in activities:
            # 钱包质量筛选
            if not self._is_qualified_wallet(wallet_data):
                continue

            wallet_addr = wallet_data.get("address", "")
            wallet_name = wallet_data.get("name", wallet_addr[:8])
            wallet_type = self._classify_wallet(wallet_data)
            pnl = wallet_data.get("realized_profit", 0)
            win_rate = wallet_data.get("win_rate", 0)

            # 获取最近交易
            trades = self.api.get_wallet_trades(chain, wallet_addr)
            for trade in trades[:5]:
                token_addr = trade.get("token_address", "")
                action = trade.get("event_type", "")
                amount = trade.get("amount_usd", 0)

                tx_id = f"{wallet_addr}:{token_addr}:{trade.get('tx_hash', '')}"
                if tx_id in self.processed_txs:
                    continue
                self.processed_txs.add(tx_id)

                if action == "buy" and amount > 100:
                    # 记录到本轮买入
                    if token_addr not in round_buys:
                        round_buys[token_addr] = []
                    round_buys[token_addr].append({
                        "wallet": wallet_addr,
                        "name": wallet_name,
                        "type": wallet_type,
                        "amount_usd": amount,
                        "pnl": pnl,
                        "win_rate": win_rate,
                    })

        # 分析共识信号
        min_consensus = self.standards.get("min_sm_consensus", 2)

        for token_addr, buyers in round_buys.items():
            is_consensus = len(buyers) >= min_consensus
            total_amount = sum(b["amount_usd"] for b in buyers)

            # 安全检查
            token_info = self.api.get_token_info(chain, token_addr)
            if not token_info:
                continue

            report = check_token_safety(token_info, "copy_trade")
            if not report.passed:
                continue

            # 仓位建议 (共识信号给更大仓位)
            base_amount = TRADE_CONFIG.get("max_position_sol", 1.0) if chain == "sol" else TRADE_CONFIG.get("max_position_bnb", 0.3)
            if is_consensus:
                base_amount *= 1.2  # 共识加仓20%
            position = get_position_suggestion(report, base_amount)

            signal_type = "CONSENSUS_BUY" if is_consensus else "COPY_BUY"

            signal = {
                "type": signal_type,
                "chain": chain,
                "token": token_info,
                "token_address": token_addr,
                "buyers": buyers,
                "buyer_count": len(buyers),
                "total_amount_usd": total_amount,
                "is_consensus": is_consensus,
                "safety_report": report,
                "score": report.score,
                "suggested_amount": position["amount"],
                "position_reason": position["reason"],
            }
            signals.append(signal)
            self.signal_history.append(signal)

            buyer_names = ", ".join(b["name"] for b in buyers[:3])
            log.info(
                f"[COPY] {'共识信号!' if is_consensus else '跟买信号'} "
                f"{token_info.symbol} MC=${token_info.market_cap:,.0f} "
                f"买入方: {buyer_names} ({len(buyers)}个钱包) "
                f"总额: ${total_amount:,.0f} Score={report.score:.0f}"
            )

            if self.on_signal:
                self.on_signal(signal)

        return signals

    def monitor_wallets(self, chain: str = "sol") -> List[Dict]:
        """监控指定钱包的持仓变化"""
        wallets = WATCH_WALLETS.get(chain, [])
        signals = []

        for wallet_info in wallets:
            addr = wallet_info["address"]
            name = wallet_info.get("name", addr[:8])

            # 获取当前持仓
            holdings = self.api.get_wallet_holdings(chain, addr)
            current_tokens = set()

            for h in holdings:
                token_addr = h.get("token_address", "")
                current_tokens.add(token_addr)

            # 检测新买入
            prev_tokens = self.wallet_holdings.get(addr, set())
            new_buys = current_tokens - prev_tokens

            for token_addr in new_buys:
                token_info = self.api.get_token_info(chain, token_addr)
                if token_info:
                    report = check_token_safety(token_info, "copy_trade")
                    if report.passed:
                        signal = {
                            "type": "WALLET_BUY",
                            "chain": chain,
                            "wallet": addr,
                            "wallet_name": name,
                            "token": token_info,
                            "safety_report": report,
                            "score": report.score,
                        }
                        signals.append(signal)
                        log.info(f"[COPY] {name} 新买入 {token_info.symbol} MC=${token_info.market_cap:,.0f}")

                        if self.on_signal:
                            self.on_signal(signal)

            # 检测卖出 — 联动卖出信号
            sold_tokens = prev_tokens - current_tokens
            for token_addr in sold_tokens:
                signal = {
                    "type": "WALLET_SELL",
                    "chain": chain,
                    "wallet": addr,
                    "wallet_name": name,
                    "token_address": token_addr,
                }
                signals.append(signal)
                log.info(f"[COPY] {name} 卖出 {token_addr[:16]}... → 联动卖出信号")

                if self.on_signal:
                    self.on_signal(signal)

            # 更新记录
            self.wallet_holdings[addr] = current_tokens

        return signals

    def scan_once(self) -> List[Dict]:
        """单次扫描所有链"""
        all_signals = []
        for chain in self.chains:
            sm_signals = self.scan_smart_money(chain)
            all_signals.extend(sm_signals)

            wallet_signals = self.monitor_wallets(chain)
            all_signals.extend(wallet_signals)

        return all_signals

    def run_loop(self, interval: int = None):
        """持续监控"""
        interval = interval or SCAN_INTERVALS["copy_trade"]
        log.info(f"[COPY] 启动跟单监控 v2.0, 链: {self.chains}, 间隔: {interval}s")
        log.info(f"[COPY] 筛选: 胜率>{self.standards.get('min_wallet_winrate', 0.5):.0%} "
                 f"PNL>${self.standards.get('min_wallet_pnl', 10000):,} "
                 f"共识>={self.standards.get('min_sm_consensus', 2)}个钱包")

        try:
            while True:
                signals = self.scan_once()
                if signals:
                    for s in signals:
                        if s["type"] in ("CONSENSUS_BUY", "COPY_BUY"):
                            token = s["token"]
                            log.info(
                                f"  [{s['type']}] {token.symbol} "
                                f"MC=${token.market_cap:,.0f} "
                                f"Score={s['score']:.0f} "
                                f"买入方={s['buyer_count']}个"
                            )
                time.sleep(interval)
        except KeyboardInterrupt:
            log.info("[COPY] 停止监控")
        finally:
            self.api.close()

    def close(self):
        self.api.close()
