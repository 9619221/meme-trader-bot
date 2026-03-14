"""
策略三：技术指标交易 v2.0
基于炒币大师方法论优化:
- 多指标共振 (至少2个信号同时触发)
- 成交量突增检测 (3x均值)
- 动量信号 (5m涨幅+1h涨幅+聪明钱)
- 聪明钱共识 (5+聪明钱同时买入)
- 突破信号 (价格突破前高+持币人增长)
- 买卖压力分析 (买入金额占比)
- 信号强度评分 (综合打分决定仓位)
"""
import time
from typing import List, Dict
from gmgn_api import GmgnAPI, TokenInfo
from utils.token_safety import check_token_safety, get_position_suggestion
from utils.logger import log
from config import SCAN_INTERVALS, FILTER_STANDARDS, TRADE_CONFIG


class SignalStrategy:
    """技术指标策略 v2.0"""

    def __init__(self, chains: List[str] = None, on_signal=None):
        self.chains = chains or ["sol"]
        self.on_signal = on_signal
        self.api = GmgnAPI()
        self.standards = FILTER_STANDARDS.get("signal", FILTER_STANDARDS["trending"])
        # 历史快照
        self.price_history: Dict[str, List[float]] = {}
        self.volume_history: Dict[str, List[float]] = {}
        self.holder_history: Dict[str, List[int]] = {}
        # 信号记录
        self.signal_history: List[Dict] = []

    def _calc_signal_strength(self, signals_found: List[str], token: TokenInfo) -> float:
        """
        计算信号强度 (0-100)
        基于多指标共振: 越多信号同时触发，强度越高
        """
        strength = 0

        # 信号数量基础分
        strength += len(signals_found) * 15

        # 聪明钱加分
        if token.smart_buy_24h >= 5:
            strength += 20
        elif token.smart_buy_24h >= 3:
            strength += 10

        # 买卖比加分
        total_txs = token.buys + token.sells
        if total_txs > 0:
            buy_ratio = token.buys / total_txs
            if buy_ratio > 0.6:
                strength += 10

        # 多时间框架一致性
        if token.change_5m > 0 and token.change_1h > 0:
            strength += 10

        return min(100, strength)

    def scan_volume_surge(self, chain: str = "sol") -> List[Dict]:
        """
        成交量突增检测 v2.0
        规则: 当前成交量 > 平均成交量 * 3
        新增: 区分真实放量 vs 假放量 (看买入金额占比)
        """
        signals = []
        tokens = self.api.get_trending(
            chain=chain, period="5m", orderby="volume", direction="desc",
            filters=["not_honeypot"], limit=50
        )

        for token in tokens:
            addr = token.address

            # 更新成交量历史
            if addr not in self.volume_history:
                self.volume_history[addr] = []
            self.volume_history[addr].append(token.volume_24h)
            self.volume_history[addr] = self.volume_history[addr][-10:]

            history = self.volume_history[addr]
            if len(history) < 3:
                continue

            avg_vol = sum(history[:-1]) / len(history[:-1])
            current_vol = history[-1]

            if avg_vol > 0 and current_vol > avg_vol * 3:
                # 检查是否真实放量: 买入金额占比 > 50%
                if token.buy_volume + token.sell_volume > 0:
                    buy_vol_ratio = token.buy_volume / (token.buy_volume + token.sell_volume)
                    if buy_vol_ratio < 0.4:
                        continue  # 卖压主导的放量，跳过

                report = check_token_safety(token, "signal")
                if report.passed:
                    signal = {
                        "type": "VOLUME_SURGE",
                        "chain": chain,
                        "token": token,
                        "current_volume": current_vol,
                        "avg_volume": avg_vol,
                        "surge_ratio": current_vol / avg_vol,
                        "safety_report": report,
                    }
                    signals.append(signal)
                    log.info(
                        f"[SIGNAL] 成交量暴增! {token.symbol} "
                        f"Vol=${current_vol:,.0f} ({current_vol/avg_vol:.1f}x avg) "
                        f"Score={report.score:.0f}"
                    )

        return signals

    def scan_momentum(self, chain: str = "sol") -> List[Dict]:
        """
        动量信号检测 v2.0
        规则: 短期涨幅大 + 聪明钱买入 + 安全检查通过
        优化: 增加买卖金额比作为辅助判断
        """
        signals = []
        tokens = self.api.get_trending(
            chain=chain, period="1h", orderby="swaps", direction="desc",
            filters=["not_honeypot"], limit=50
        )

        for token in tokens:
            triggers = []

            # 条件1: 5分钟涨幅 > 10% (从20%降至10%, 更早捕捉)
            if token.change_5m >= 10:
                triggers.append("5m涨幅")

            # 条件2: 1小时涨幅 > 30% (从50%降至30%)
            if token.change_1h >= 30:
                triggers.append("1h涨幅")

            # 条件3: 聪明钱买入 >= 2
            if token.smart_buy_24h >= 2:
                triggers.append("聪明钱买入")

            # 条件4: 买入金额 > 卖出金额
            if token.buy_volume > token.sell_volume * 1.2:
                triggers.append("买压强势")

            # 至少3个条件满足 (多指标共振)
            if len(triggers) < 3:
                continue

            report = check_token_safety(token, "signal")
            if not report.passed:
                continue

            strength = self._calc_signal_strength(triggers, token)

            signal = {
                "type": "MOMENTUM",
                "chain": chain,
                "token": token,
                "triggers": triggers,
                "trigger_count": len(triggers),
                "strength": strength,
                "change_5m": token.change_5m,
                "change_1h": token.change_1h,
                "smart_buys": token.smart_buy_24h,
                "safety_report": report,
            }
            signals.append(signal)
            log.info(
                f"[SIGNAL] 动量信号! {token.symbol} "
                f"5m: +{token.change_5m:.0f}% 1h: +{token.change_1h:.0f}% "
                f"SM: {token.smart_buy_24h} 触发: {'+'.join(triggers)} "
                f"强度: {strength:.0f}"
            )

        return signals

    def scan_smart_money_consensus(self, chain: str = "sol") -> List[Dict]:
        """
        聪明钱共识检测 v2.0
        规则: 5+聪明钱同时买入同一代币 = 强共识
        新增: 聪明钱买卖比 (买>卖才有效)
        """
        signals = []
        tokens = self.api.get_trending(
            chain=chain, period="1h", orderby="smartmoney", direction="desc",
            filters=["not_honeypot"], limit=30
        )

        for token in tokens:
            # 聪明钱净买入
            net_sm = token.smart_buy_24h - token.smart_sell_24h

            if token.smart_buy_24h >= 5 and net_sm >= 2:
                report = check_token_safety(token, "signal")
                if report.passed:
                    strength = self._calc_signal_strength(["SM共识"], token)

                    signal = {
                        "type": "SM_CONSENSUS",
                        "chain": chain,
                        "token": token,
                        "smart_buys": token.smart_buy_24h,
                        "smart_sells": token.smart_sell_24h,
                        "net_smart_money": net_sm,
                        "strength": strength,
                        "safety_report": report,
                    }
                    signals.append(signal)
                    log.info(
                        f"[SIGNAL] 聪明钱共识! {token.symbol} "
                        f"SM买入: {token.smart_buy_24h} 卖出: {token.smart_sell_24h} "
                        f"净买: {net_sm} MC: ${token.market_cap:,.0f}"
                    )

        return signals

    def scan_breakout(self, chain: str = "sol") -> List[Dict]:
        """
        突破信号检测 v2.0
        规则: 价格突破前高 + 成交量放大 + 持币人增长
        """
        signals = []
        tokens = self.api.get_trending(
            chain=chain, period="1h", orderby="holder_count", direction="desc",
            filters=["not_honeypot"], limit=30
        )

        for token in tokens:
            addr = token.address
            triggers = []

            # 更新价格历史
            if addr not in self.price_history:
                self.price_history[addr] = []
            self.price_history[addr].append(token.price)
            self.price_history[addr] = self.price_history[addr][-20:]

            # 更新持币人历史
            if addr not in self.holder_history:
                self.holder_history[addr] = []
            self.holder_history[addr].append(token.holder_count)
            self.holder_history[addr] = self.holder_history[addr][-10:]

            prices = self.price_history[addr]
            holders = self.holder_history[addr]

            if len(prices) < 5:
                continue

            # 条件1: 价格突破前高 (超过前高10%)
            recent_high = max(prices[:-1])
            if token.price > recent_high * 1.1:
                triggers.append("突破前高")

            # 条件2: 持币人增长 (最近增长 > 10%)
            if len(holders) >= 3:
                holder_growth = (holders[-1] - holders[0]) / max(holders[0], 1)
                if holder_growth > 0.10:
                    triggers.append("持币人增长")

            # 条件3: 多周期上涨一致
            if token.change_5m > 0 and token.change_1h > 0:
                triggers.append("多周期上涨")

            # 至少2个条件满足
            if len(triggers) < 2:
                continue

            report = check_token_safety(token, "signal")
            if report.passed:
                strength = self._calc_signal_strength(triggers, token)

                signal = {
                    "type": "BREAKOUT",
                    "chain": chain,
                    "token": token,
                    "triggers": triggers,
                    "current_price": token.price,
                    "prev_high": recent_high,
                    "strength": strength,
                    "safety_report": report,
                }
                signals.append(signal)
                log.info(
                    f"[SIGNAL] 突破信号! {token.symbol} "
                    f"${token.price:.8f} > ${recent_high:.8f} "
                    f"触发: {'+'.join(triggers)} 强度: {strength:.0f}"
                )

        return signals

    def scan_buying_pressure(self, chain: str = "sol") -> List[Dict]:
        """
        买压信号检测 (新增)
        规则: 买入金额 >> 卖出金额 + 交易活跃 + 价格上涨
        """
        signals = []
        tokens = self.api.get_trending(
            chain=chain, period="5m", orderby="volume", direction="desc",
            filters=["not_honeypot"], limit=30
        )

        for token in tokens:
            total_vol = token.buy_volume + token.sell_volume
            if total_vol <= 0:
                continue

            buy_ratio = token.buy_volume / total_vol

            # 买入金额占比 > 70% + 价格上涨 + 足够交易量
            if buy_ratio >= 0.70 and token.change_5m > 5 and token.swaps >= 100:
                report = check_token_safety(token, "signal")
                if report.passed:
                    signal = {
                        "type": "BUY_PRESSURE",
                        "chain": chain,
                        "token": token,
                        "buy_ratio": buy_ratio,
                        "change_5m": token.change_5m,
                        "safety_report": report,
                    }
                    signals.append(signal)
                    log.info(
                        f"[SIGNAL] 买压信号! {token.symbol} "
                        f"买入占比: {buy_ratio:.0%} "
                        f"5m: +{token.change_5m:.1f}% "
                        f"MC: ${token.market_cap:,.0f}"
                    )

        return signals

    def scan_once(self) -> List[Dict]:
        """运行所有信号检测"""
        all_signals = []
        for chain in self.chains:
            all_signals.extend(self.scan_volume_surge(chain))
            all_signals.extend(self.scan_momentum(chain))
            all_signals.extend(self.scan_smart_money_consensus(chain))
            all_signals.extend(self.scan_breakout(chain))
            all_signals.extend(self.scan_buying_pressure(chain))

        # 多信号共振检测: 同一代币出现多个信号类型
        token_signals: Dict[str, List[Dict]] = {}
        for s in all_signals:
            addr = s["token"].address
            if addr not in token_signals:
                token_signals[addr] = []
            token_signals[addr].append(s)

        # 标记共振信号
        for addr, sigs in token_signals.items():
            if len(sigs) >= 2:
                for s in sigs:
                    s["resonance"] = True
                    s["resonance_count"] = len(sigs)
                    s["resonance_types"] = [x["type"] for x in sigs]
                log.info(
                    f"[SIGNAL] 多信号共振! {sigs[0]['token'].symbol} "
                    f"信号数: {len(sigs)} 类型: {[x['type'] for x in sigs]}"
                )

        if all_signals and self.on_signal:
            for s in all_signals:
                self.on_signal(s)

        self.signal_history.extend(all_signals)
        return all_signals

    def run_loop(self, interval: int = None):
        """持续扫描"""
        interval = interval or SCAN_INTERVALS.get("signal", 30)
        log.info(f"[SIGNAL] 启动技术指标监控 v2.0, 链: {self.chains}, 间隔: {interval}s")
        log.info(f"[SIGNAL] 扫描项: 成交量突增 + 动量 + 聪明钱共识 + 突破 + 买压")

        try:
            while True:
                signals = self.scan_once()
                if signals:
                    log.info(f"[SIGNAL] 发现 {len(signals)} 个信号:")
                    for s in signals:
                        resonance = f" [共振x{s.get('resonance_count', 1)}]" if s.get("resonance") else ""
                        log.info(
                            f"  - {s['type']}: {s['token'].symbol} "
                            f"MC=${s['token'].market_cap:,.0f} "
                            f"Score={getattr(s.get('safety_report'), 'score', 0):.0f}"
                            f"{resonance}"
                        )

                time.sleep(interval)
        except KeyboardInterrupt:
            log.info("[SIGNAL] 停止监控")
        finally:
            self.api.close()

    def close(self):
        self.api.close()
