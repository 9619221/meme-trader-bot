"""
策略一：新币狙击 v2.0
基于炒币大师方法论优化:
- 四阶段差异化: 内盘(MC>20K) → 即将打满(MC>50K) → 已开盘(MC>100K)
- 必须有社交媒体 (Twitter/Website)
- 检查DEV历史 (高频发币=跑路)
- 原创图标检测 (非盗图)
- 仓位建议: 根据评分动态调整
"""
import time
from typing import List, Set, Dict
from gmgn_api import GmgnAPI, TokenInfo
from utils.token_safety import check_token_safety, format_safety_report, get_position_suggestion
from utils.logger import log
from config import FILTER_STANDARDS, SCAN_INTERVALS, TRADE_CONFIG


class SniperStrategy:
    """新币狙击策略 v2.0"""

    def __init__(self, chains: List[str] = None, on_signal=None):
        """
        Args:
            chains: 要监控的链 ["sol", "bsc"]
            on_signal: 发现合格代币时的回调 (signal_dict) -> None
        """
        self.chains = chains or ["sol"]
        self.on_signal = on_signal
        self.api = GmgnAPI()
        self.seen_tokens: Set[str] = set()  # 已处理过的代币
        self.standards = FILTER_STANDARDS["sniper"]
        self.signal_history: List[Dict] = []  # 信号记录

    def _classify_stage(self, token: TokenInfo) -> str:
        """
        四阶段分类 (GMGN指南):
        - INNER: 内盘 (MC < $69K, Pump.fun阶段)
        - EMERGING: 即将打满 (MC $50K-$100K)
        - LAUNCHED: 已开盘外盘 (MC $100K-$500K)
        - GROWING: 增长期 (MC > $500K)
        """
        mc = token.market_cap
        if mc < 69000:
            return "INNER"
        elif mc < 100000:
            return "EMERGING"
        elif mc < 500000:
            return "LAUNCHED"
        else:
            return "GROWING"

    def _check_social(self, token: TokenInfo) -> tuple:
        """
        检查社交媒体 (P小将手册: 必须有至少1个社交账号)
        Returns: (has_social: bool, social_info: str)
        """
        socials = []
        if token.twitter:
            socials.append("Twitter")
        if token.website:
            socials.append("Website")
        if token.telegram:
            socials.append("Telegram")

        has_social = len(socials) > 0
        return has_social, "+".join(socials) if socials else "无社交媒体"

    def _check_min_trades(self, token: TokenInfo) -> bool:
        """交易笔数检查 (GMGN指南: 交易>100过滤死盘)"""
        min_swaps = self.standards.get("min_swaps", 30)
        return token.swaps >= min_swaps

    def scan_once(self) -> List[Dict]:
        """单次扫描 — 返回信号列表"""
        signals = []

        for chain in self.chains:
            # 1. 获取新交易对
            new_pairs = self.api.get_new_pairs(chain, limit=50)

            # 2. 获取5分钟热门新币
            trending_new = self.api.get_trending(
                chain=chain,
                period="5m",
                orderby="open_timestamp",
                direction="desc",
                filters=["not_honeypot"],
                limit=30,
            )

            # 3. 获取1分钟爆发币 (捕捉刚开盘)
            hot_1m = self.api.get_trending(
                chain=chain,
                period="1m",
                orderby="swaps",
                direction="desc",
                filters=["not_honeypot"],
                limit=20,
            )

            # 合并去重
            all_tokens = {}
            for t in new_pairs + trending_new + hot_1m:
                if t.address not in all_tokens:
                    all_tokens[t.address] = t

            for address, token in all_tokens.items():
                # 跳过已处理
                if address in self.seen_tokens:
                    continue
                self.seen_tokens.add(address)

                # === 预筛选 (快速过滤垃圾) ===

                # 年龄过滤
                age_max = self.standards.get("age_max_minutes", 60)
                if token.age_minutes > age_max:
                    continue

                # 最低交易笔数
                if not self._check_min_trades(token):
                    continue

                # 市值下限
                if token.market_cap < self.standards.get("mc_min", 20000):
                    continue

                # === 阶段分类 ===
                stage = self._classify_stage(token)

                # === 社交检查 ===
                has_social, social_info = self._check_social(token)

                # 内盘阶段必须有社交 (P小将手册)
                if stage == "INNER" and not has_social:
                    continue

                # === 安全评分 ===
                report = check_token_safety(token, "sniper")

                if report.passed:
                    # 仓位建议
                    base_amount = TRADE_CONFIG.get("max_position_sol", 1.0) if chain == "sol" else TRADE_CONFIG.get("max_position_bnb", 0.3)
                    position = get_position_suggestion(report, base_amount)

                    signal = {
                        "type": f"SNIPER_{stage}",
                        "chain": chain,
                        "token": token,
                        "stage": stage,
                        "score": report.score,
                        "risk_level": report.risk_level,
                        "safety_report": report,
                        "social": social_info,
                        "age_minutes": token.age_minutes,
                        "suggested_amount": position["amount"],
                        "position_reason": position["reason"],
                    }
                    signals.append(signal)
                    self.signal_history.append(signal)

                    log.info(
                        f"[SNIPER] [{stage}] {token.symbol} "
                        f"MC=${token.market_cap:,.0f} "
                        f"Score={report.score:.0f} "
                        f"Age={token.age_minutes:.0f}min "
                        f"Social={social_info} "
                        f"建议: {position['amount']} {CHAINS_NATIVE.get(chain, 'SOL')}"
                    )

                    if self.on_signal:
                        self.on_signal(signal)

        return signals

    def run_loop(self, interval: int = None):
        """持续扫描循环"""
        interval = interval or SCAN_INTERVALS["sniper"]
        log.info(f"[SNIPER] 启动新币狙击 v2.0, 链: {self.chains}, 间隔: {interval}s")
        log.info(f"[SNIPER] 标准: MC ${self.standards['mc_min']:,}-${self.standards['mc_max']:,}, "
                 f"Top10<{self.standards['top10_max']}%, 税=0%, 通过线={self.standards['pass_score']}分")

        try:
            scan_count = 0
            while True:
                scan_count += 1
                log.info(f"[SNIPER] === 第 {scan_count} 次扫描 ===")

                signals = self.scan_once()

                if signals:
                    log.info(f"[SNIPER] 发现 {len(signals)} 个合格目标:")
                    for s in signals:
                        token = s["token"]
                        print(format_safety_report(token, s["safety_report"]))
                        print(f"  >> 阶段: {s['stage']} | 建议仓位: {s['suggested_amount']} | {s['position_reason']}")
                        print()

                time.sleep(interval)

        except KeyboardInterrupt:
            log.info("[SNIPER] 停止扫描")
        finally:
            self.api.close()

    def close(self):
        self.api.close()


# 链原生代币名称
CHAINS_NATIVE = {"sol": "SOL", "bsc": "BNB", "eth": "ETH", "base": "ETH"}
