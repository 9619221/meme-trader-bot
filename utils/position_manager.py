"""
持仓管理与止盈止损模块
基于炒币大师方法论:
- 阶梯止盈: 涨30%卖30%, 涨50%卖30%, 翻倍卖30%, 3x清仓
- 硬止损: -30%
- 移动止损: 涨50%后激活, 从高点回落15%止损
- 翻倍出本: 翻倍后卖50%收回本金
- DEV联动: DEV卖出>10%触发减仓30%
- 时间止损: 72小时内无3x则退出
- 最大持仓5个, 单币仓位<3%
"""
import time
import json
import os
from typing import Dict, List, Optional
from dataclasses import dataclass, field, asdict
from utils.logger import log
from config import TRADE_CONFIG, FILTER_STANDARDS, DB_FILE


@dataclass
class Position:
    """持仓信息"""
    token_address: str
    chain: str
    symbol: str
    entry_price: float
    entry_amount: float  # 花费的原生代币 (SOL/BNB)
    entry_time: float  # timestamp
    current_price: float = 0
    highest_price: float = 0  # 持仓期间最高价
    pnl_percent: float = 0  # 当前盈亏百分比 (含手续费)
    pnl_raw_percent: float = 0  # 原始盈亏百分比 (不含手续费)
    sold_percent: float = 0  # 已卖出百分比 (0-100)
    trailing_stop_active: bool = False  # 移动止损是否激活
    strategy: str = ""  # 来源策略
    score: float = 0  # 入场时评分
    tx_hash: str = ""  # 买入交易hash
    sell_history: List[Dict] = field(default_factory=list)  # 卖出记录
    # 手续费追踪
    total_fees: float = 0  # 累计手续费 (原生代币)
    buy_fee: float = 0  # 买入手续费
    sell_fees: float = 0  # 累计卖出手续费

    @property
    def remaining_percent(self) -> float:
        return 100 - self.sold_percent

    @property
    def hold_hours(self) -> float:
        return (time.time() - self.entry_time) / 3600


class PositionManager:
    """持仓管理器"""

    def __init__(self):
        self.positions: Dict[str, Position] = {}  # key = token_address
        self.closed_positions: List[Position] = []
        self.daily_trades = 0
        self.daily_loss = 0.0
        self.blacklist: Dict[str, Dict] = {}  # 黑名单 {address: {reason, time, symbol}}
        self.optimization_history: List[Dict] = []  # 优化历史记录
        self._load_state()
        self._load_optimization_state()

    def _state_file(self) -> str:
        return os.path.splitext(DB_FILE)[0] + "_positions.json"

    def _load_state(self):
        """加载持仓状态"""
        path = self._state_file()
        if os.path.exists(path):
            try:
                with open(path, "r") as f:
                    data = json.load(f)
                for addr, p in data.get("positions", {}).items():
                    # 兼容旧数据: 补充新增字段并补算手续费
                    needs_fee_calc = "total_fees" not in p or p.get("total_fees", 0) == 0
                    for field_name, default_val in [
                        ("pnl_raw_percent", 0), ("total_fees", 0),
                        ("buy_fee", 0), ("sell_fees", 0),
                    ]:
                        if field_name not in p:
                            p[field_name] = default_val
                    # 旧仓位补算买入手续费
                    if needs_fee_calc and p.get("entry_amount", 0) > 0:
                        buy_fee_pct = TRADE_CONFIG.get("buy_fee_pct", 1.0)
                        chain = p.get("chain", "sol")
                        gas_key = "gas_fee_sol" if chain == "sol" else "gas_fee_bnb"
                        gas_fee = TRADE_CONFIG.get(gas_key, 0.005)
                        buy_fee = p["entry_amount"] * buy_fee_pct / 100 + gas_fee
                        # 补算已卖出部分的卖出手续费
                        sell_fee_pct = TRADE_CONFIG.get("sell_fee_pct", 1.0)
                        sold_pct = p.get("sold_percent", 0)
                        sell_count = len(p.get("sell_history", []))
                        sell_fee = 0
                        if sold_pct > 0:
                            sell_value = p["entry_amount"] * sold_pct / 100
                            sell_fee = sell_value * sell_fee_pct / 100 + gas_fee * sell_count
                        p["buy_fee"] = buy_fee
                        p["sell_fees"] = sell_fee
                        p["total_fees"] = buy_fee + sell_fee
                    self.positions[addr] = Position(**p)
                self.daily_trades = data.get("daily_trades", 0)
                log.info(f"[PM] 加载 {len(self.positions)} 个持仓")
            except Exception as e:
                log.error(f"[PM] 加载持仓失败: {e}")

    def _save_state(self):
        """保存持仓状态"""
        try:
            data = {
                "positions": {
                    addr: asdict(p) for addr, p in self.positions.items()
                },
                "daily_trades": self.daily_trades,
                "last_save": time.time(),
            }
            with open(self._state_file(), "w") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log.error(f"[PM] 保存持仓失败: {e}")

    # ==================== 优化状态持久化 ====================

    def _optimization_file(self) -> str:
        return os.path.splitext(DB_FILE)[0] + "_optimization.json"

    def _review_log_dir(self) -> str:
        """复盘记录保存到炒币大王目录"""
        d = os.path.join(os.path.expanduser("~"), "Desktop", "炒币大王")
        os.makedirs(d, exist_ok=True)
        return d

    def _load_optimization_state(self):
        """加载优化状态（黑名单 + 上次优化后的参数调整）"""
        path = self._optimization_file()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.blacklist = data.get("blacklist", {})
                self.optimization_history = data.get("history", [])[-50:]  # 只保留50条

                # 恢复上次优化后的参数
                saved_params = data.get("optimized_params", {})
                if saved_params.get("filter_standards"):
                    for key, vals in saved_params["filter_standards"].items():
                        if key in FILTER_STANDARDS:
                            FILTER_STANDARDS[key].update(vals)
                if saved_params.get("trade_config"):
                    TRADE_CONFIG.update(saved_params["trade_config"])

                log.info(f"[PM] 加载优化状态: 黑名单{len(self.blacklist)}个, 历史{len(self.optimization_history)}条")
            except Exception as e:
                log.error(f"[PM] 加载优化状态失败: {e}")

    def _save_optimization_state(self):
        """保存优化状态"""
        try:
            # 提取当前被优化过的参数
            optimized_params = {
                "filter_standards": {
                    key: {"pass_score": v.get("pass_score")}
                    for key, v in FILTER_STANDARDS.items()
                    if "pass_score" in v
                },
                "trade_config": {
                    k: TRADE_CONFIG[k] for k in [
                        "max_position_sol", "stop_loss_percent",
                        "trailing_stop_activate", "max_hold_hours",
                    ] if k in TRADE_CONFIG
                },
            }
            data = {
                "blacklist": self.blacklist,
                "history": self.optimization_history[-50:],
                "optimized_params": optimized_params,
                "last_save": time.time(),
            }
            with open(self._optimization_file(), "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            log.error(f"[PM] 保存优化状态失败: {e}")

    def is_blacklisted(self, token_address: str) -> bool:
        """检查代币是否在黑名单中"""
        return token_address in self.blacklist

    def add_to_blacklist(self, token_address: str, symbol: str, reason: str):
        """加入黑名单"""
        self.blacklist[token_address] = {
            "symbol": symbol,
            "reason": reason,
            "time": time.time(),
        }
        log.info(f"[PM] 黑名单+1: {symbol} | {reason}")
        self._save_optimization_state()

    def _save_trade_review(self, pos, review: Dict):
        """保存单笔交易复盘到炒币大王目录"""
        try:
            from datetime import datetime
            d = self._review_log_dir()
            result = "盈利" if pos.pnl_percent >= 0 else "亏损"
            filename = f"复盘_{pos.symbol}_{result}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            filepath = os.path.join(d, filename)
            record = {
                "symbol": pos.symbol,
                "chain": pos.chain,
                "strategy": pos.strategy,
                "score": pos.score,
                "entry_price": pos.entry_price,
                "current_price": pos.current_price,
                "highest_price": pos.highest_price,
                "pnl_percent": round(pos.pnl_percent, 2),
                "pnl_raw_percent": round(getattr(pos, 'pnl_raw_percent', pos.pnl_percent), 2),
                "total_fees": round(getattr(pos, 'total_fees', 0), 6),
                "hold_hours": round(pos.hold_hours, 1),
                "sell_history": pos.sell_history,
                "review": review,
                "timestamp": datetime.now().isoformat(),
            }
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(record, f, indent=2, ensure_ascii=False)
            log.info(f"[PM] 复盘已保存: {filepath}")
        except Exception as e:
            log.error(f"[PM] 保存复盘失败: {e}")

    def _save_review_log(self, report: Dict):
        """保存优化报告到炒币大王目录"""
        try:
            from datetime import datetime
            d = self._review_log_dir()
            filename = f"优化记录_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            filepath = os.path.join(d, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
            log.info(f"[PM] 优化记录已保存: {filepath}")
        except Exception as e:
            log.error(f"[PM] 保存优化记录失败: {e}")

    # ==================== 开仓 ====================

    def can_open_position(self) -> tuple:
        """检查是否可以开新仓 (无限制)"""
        return True, "可以开仓"

    def open_position(self, token_address: str, chain: str, symbol: str,
                      entry_price: float, entry_amount: float,
                      strategy: str = "", score: float = 0,
                      tx_hash: str = "") -> Optional[Position]:
        """记录新开仓"""
        can_open, reason = self.can_open_position()
        if not can_open:
            log.warning(f"[PM] 无法开仓: {reason}")
            return None

        if self.is_blacklisted(token_address):
            log.warning(f"[PM] {symbol} 在黑名单中, 跳过")
            return None

        if token_address in self.positions:
            log.warning(f"[PM] 已持有 {symbol}, 跳过")
            return self.positions[token_address]

        # 计算买入手续费 (基于GMGN真实费率)
        buy_fee_pct = TRADE_CONFIG.get("buy_fee_pct", 1.0)
        # 新币狙击策略: 额外加Pump.Fun平台费1%
        if strategy == "sniper":
            buy_fee_pct += TRADE_CONFIG.get("pump_fee_pct", 1.0)
        gas_key = "gas_fee_sol" if chain == "sol" else "gas_fee_bnb"
        gas_fee = TRADE_CONFIG.get(gas_key, 0.006)
        buy_fee = entry_amount * buy_fee_pct / 100 + gas_fee

        pos = Position(
            token_address=token_address,
            chain=chain,
            symbol=symbol,
            entry_price=entry_price,
            entry_amount=entry_amount,
            entry_time=time.time(),
            current_price=entry_price,
            highest_price=entry_price,
            strategy=strategy,
            score=score,
            tx_hash=tx_hash,
            buy_fee=buy_fee,
            total_fees=buy_fee,
        )
        self.positions[token_address] = pos
        self.daily_trades += 1
        self._save_state()

        log.info(
            f"[PM] 开仓 {symbol} | 价格: ${entry_price:.10f} | "
            f"金额: {entry_amount} | 策略: {strategy} | "
            f"评分: {score:.0f}"
        )
        return pos

    # ==================== 价格更新与止盈止损检查 ====================

    def update_price(self, token_address: str, current_price: float) -> List[Dict]:
        """
        更新价格并检查止盈止损
        Returns: 需要执行的动作列表
        """
        if token_address not in self.positions:
            return []

        pos = self.positions[token_address]
        pos.current_price = current_price

        # 更新最高价
        if current_price > pos.highest_price:
            pos.highest_price = current_price

        # 计算盈亏 (含手续费)
        if pos.entry_price > 0:
            pos.pnl_raw_percent = (current_price - pos.entry_price) / pos.entry_price * 100
            # 手续费占入场金额的百分比
            fee_percent = (pos.total_fees / pos.entry_amount * 100) if pos.entry_amount > 0 else 0
            pos.pnl_percent = pos.pnl_raw_percent - fee_percent

        actions = []

        # ---- 1. 硬止损检查 ----
        stop_loss = TRADE_CONFIG.get("stop_loss_percent", -30)
        if pos.pnl_percent <= stop_loss:
            actions.append({
                "action": "STOP_LOSS",
                "token_address": token_address,
                "symbol": pos.symbol,
                "sell_percent": pos.remaining_percent,  # 全部卖出
                "reason": f"触发止损 {pos.pnl_percent:.1f}% <= {stop_loss}%",
                "pnl_percent": pos.pnl_percent,
            })
            log.warning(
                f"[PM] 止损触发! {pos.symbol} "
                f"盈亏: {pos.pnl_percent:.1f}%"
            )
            return actions

        # ---- 2. 移动止损检查 ----
        trailing_activate = TRADE_CONFIG.get("trailing_stop_activate", 50)
        trailing_pct = TRADE_CONFIG.get("trailing_stop_percent", 15)

        if pos.pnl_percent >= trailing_activate:
            pos.trailing_stop_active = True

        if pos.trailing_stop_active and pos.highest_price > 0:
            drop_from_high = (pos.highest_price - current_price) / pos.highest_price * 100
            if drop_from_high >= trailing_pct:
                actions.append({
                    "action": "TRAILING_STOP",
                    "token_address": token_address,
                    "symbol": pos.symbol,
                    "sell_percent": pos.remaining_percent,
                    "reason": f"移动止损: 从高点回落 {drop_from_high:.1f}% >= {trailing_pct}%",
                    "pnl_percent": pos.pnl_percent,
                })
                log.warning(
                    f"[PM] 移动止损! {pos.symbol} "
                    f"高点: ${pos.highest_price:.10f} 当前: ${current_price:.10f} "
                    f"回落: {drop_from_high:.1f}%"
                )
                return actions

        # ---- 3. 阶梯止盈检查 ----
        stages = TRADE_CONFIG.get("take_profit_stages", [])
        for stage in stages:
            gain_pct = stage["gain_pct"]
            sell_pct = stage["sell_pct"]

            # 检查是否已执行过此阶段
            stage_key = f"stage_{gain_pct}"
            already_done = any(
                s.get("stage") == stage_key for s in pos.sell_history
            )
            if already_done:
                continue

            if pos.pnl_percent >= gain_pct and pos.remaining_percent > 0:
                actual_sell = min(sell_pct, pos.remaining_percent)
                actions.append({
                    "action": "TAKE_PROFIT",
                    "token_address": token_address,
                    "symbol": pos.symbol,
                    "sell_percent": actual_sell,
                    "reason": f"阶梯止盈: 涨{gain_pct}% 卖{actual_sell}%",
                    "pnl_percent": pos.pnl_percent,
                    "stage": stage_key,
                })
                log.info(
                    f"[PM] 阶梯止盈! {pos.symbol} "
                    f"盈利: {pos.pnl_percent:.1f}% → 卖出 {actual_sell}%"
                )
                break  # 每次只执行一个阶段

        # ---- 4. 时间止损检查 ----
        max_hours = TRADE_CONFIG.get("max_hold_hours", 72)
        min_profit = TRADE_CONFIG.get("min_profit_for_hold", 200)

        if pos.hold_hours >= max_hours and pos.pnl_percent < min_profit:
            actions.append({
                "action": "TIME_STOP",
                "token_address": token_address,
                "symbol": pos.symbol,
                "sell_percent": pos.remaining_percent,
                "reason": f"时间止损: 持仓{pos.hold_hours:.0f}h 盈利仅{pos.pnl_percent:.1f}% (需>{min_profit}%)",
                "pnl_percent": pos.pnl_percent,
            })
            log.warning(
                f"[PM] 时间止损! {pos.symbol} "
                f"持仓{pos.hold_hours:.0f}小时 盈利不足"
            )

        self._save_state()
        return actions

    # ==================== 卖出记录 ====================

    def record_sell(self, token_address: str, sell_percent: float,
                    reason: str, tx_hash: str = ""):
        """记录卖出操作"""
        if token_address not in self.positions:
            return

        pos = self.positions[token_address]
        # 计算卖出手续费
        sell_fee_pct = TRADE_CONFIG.get("sell_fee_pct", 1.0)
        gas_key = "gas_fee_sol" if pos.chain == "sol" else "gas_fee_bnb"
        gas_fee = TRADE_CONFIG.get(gas_key, 0.005)
        sell_value = pos.entry_amount * (sell_percent / 100)  # 卖出部分的原始价值
        sell_fee = sell_value * sell_fee_pct / 100 + gas_fee
        pos.sell_fees += sell_fee
        pos.total_fees += sell_fee

        pos.sold_percent += sell_percent
        pos.sell_history.append({
            "time": time.time(),
            "sell_percent": sell_percent,
            "pnl_percent": pos.pnl_percent,
            "reason": reason,
            "tx_hash": tx_hash,
            "stage": reason,
            "sell_fee": round(sell_fee, 6),
        })

        log.info(
            f"[PM] 卖出记录 {pos.symbol}: {sell_percent}% "
            f"(已卖: {pos.sold_percent}% 剩余: {pos.remaining_percent}%)"
        )

        # 全部卖出 → 移至已关闭
        if pos.remaining_percent <= 0:
            self.closed_positions.append(pos)
            del self.positions[token_address]
            log.info(f"[PM] 完全平仓 {pos.symbol}")

            # 记录亏损
            if pos.pnl_percent < 0:
                self.daily_loss += abs(pos.pnl_percent)

            # 复盘持久化到文件
            try:
                review = self._build_review(pos)
                self._save_trade_review(pos, review)
            except Exception as e:
                log.error(f"[PM] 保存复盘失败: {e}")

        self._save_state()

    # ==================== 状态查询 ====================

    def get_portfolio_summary(self) -> str:
        """获取持仓概览"""
        if not self.positions:
            return "[PM] 当前无持仓"

        lines = ["", "=" * 60, "持仓概览", "=" * 60]
        total_pnl = 0

        for addr, pos in self.positions.items():
            pnl_sign = "+" if pos.pnl_percent >= 0 else ""
            trailing = " [移动止损]" if pos.trailing_stop_active else ""
            lines.append(
                f"  {pos.symbol:10s} | {pnl_sign}{pos.pnl_percent:.1f}% | "
                f"剩余: {pos.remaining_percent:.0f}% | "
                f"持仓: {pos.hold_hours:.1f}h | "
                f"评分: {pos.score:.0f}{trailing}"
            )
            total_pnl += pos.pnl_percent

        avg_pnl = total_pnl / len(self.positions) if self.positions else 0
        lines.append(f"\n  持仓数: {len(self.positions)} | 平均盈亏: {avg_pnl:+.1f}%")
        lines.append(f"  今日交易: {self.daily_trades} | 今日亏损: {self.daily_loss:.1f}%")
        lines.append("=" * 60)

        return "\n".join(lines)

    def reset_daily(self):
        """每日重置计数器"""
        self.daily_trades = 0
        self.daily_loss = 0.0
        self._save_state()
        log.info("[PM] 日计数器已重置")

    # ==================== 交易复盘 ====================

    def get_trade_reviews(self) -> List[Dict]:
        """
        获取所有交易复盘数据 (含已平仓 + 当前持仓)
        每笔交易包含: 入场/出场/盈亏/策略/评分/持仓时长/卖出记录
        """
        reviews = []

        # 已平仓
        for pos in self.closed_positions:
            reviews.append(self._build_review(pos, closed=True))

        # 当前持仓
        for addr, pos in self.positions.items():
            reviews.append(self._build_review(pos, closed=False))

        # 按时间倒序
        reviews.sort(key=lambda x: x["entry_time"], reverse=True)
        return reviews

    def _build_review(self, pos: Position, closed: bool) -> Dict:
        """构建单笔交易复盘 — 含自动分析"""
        # 计算实际盈亏 (考虑分批卖出)
        total_sell_pnl = 0
        for s in pos.sell_history:
            total_sell_pnl += s.get("pnl_percent", 0) * s.get("sell_percent", 0) / 100

        # 判断交易质量
        quality = "neutral"
        if closed:
            if pos.pnl_percent > 50:
                quality = "excellent"
            elif pos.pnl_percent > 0:
                quality = "good"
            elif pos.pnl_percent > -10:
                quality = "fair"
            else:
                quality = "poor"

        # 提取触发类型
        exit_reasons = [s.get("reason", "") for s in pos.sell_history]

        # ---- 自动复盘分析 ----
        analysis = self._analyze_trade(pos, closed)

        return {
            "symbol": pos.symbol,
            "chain": pos.chain,
            "address": pos.token_address,
            "strategy": pos.strategy,
            "score": pos.score,
            "entry_price": pos.entry_price,
            "entry_amount": pos.entry_amount,
            "entry_time": pos.entry_time,
            "current_price": pos.current_price,
            "highest_price": pos.highest_price,
            "pnl_percent": round(pos.pnl_percent, 2),
            "pnl_raw_percent": round(getattr(pos, 'pnl_raw_percent', pos.pnl_percent), 2),
            "hold_hours": round(pos.hold_hours, 1),
            "closed": closed,
            "sold_percent": pos.sold_percent,
            "trailing_stop_used": pos.trailing_stop_active,
            "sell_history": pos.sell_history,
            "exit_reasons": exit_reasons,
            "quality": quality,
            "weighted_pnl": round(total_sell_pnl, 2),
            "total_fees": round(getattr(pos, 'total_fees', 0), 6),
            "buy_fee": round(getattr(pos, 'buy_fee', 0), 6),
            "sell_fees": round(getattr(pos, 'sell_fees', 0), 6),
            "analysis": analysis,
        }

    def _analyze_trade(self, pos: Position, closed: bool) -> Dict:
        """
        单笔交易自动复盘分析
        - 入场评价: 评分是否足够、策略是否合适
        - 最高回撤: 从最高点回落了多少
        - 出场评价: 止盈/止损是否及时
        - 改进建议: 具体可操作的优化方向
        """
        lessons = []
        entry_grade = ""
        exit_grade = ""
        suggestions = []

        # === 入场分析 ===
        if pos.score >= 85:
            entry_grade = "优秀入场"
            lessons.append(f"评分{pos.score:.0f}分, 高质量信号")
        elif pos.score >= 70:
            entry_grade = "合格入场"
            lessons.append(f"评分{pos.score:.0f}分, 中等信号")
        else:
            entry_grade = "低质量入场"
            lessons.append(f"评分仅{pos.score:.0f}分, 信号质量偏低")
            suggestions.append("提高入场评分门槛, 过滤低分信号")

        # === 最高回撤分析 ===
        if pos.highest_price > 0 and pos.entry_price > 0:
            max_gain = (pos.highest_price - pos.entry_price) / pos.entry_price * 100
            current_from_high = (pos.highest_price - pos.current_price) / pos.highest_price * 100 if pos.highest_price > 0 else 0

            if max_gain > 100:
                lessons.append(f"最高涨幅+{max_gain:.0f}%, 翻倍级行情")
            elif max_gain > 50:
                lessons.append(f"最高涨幅+{max_gain:.0f}%, 优质行情")
            elif max_gain > 20:
                lessons.append(f"最高涨幅+{max_gain:.0f}%")

            # 回撤过大 = 没及时止盈
            if current_from_high > 30 and max_gain > 30:
                lessons.append(f"从高点回落{current_from_high:.0f}%, 利润回吐严重")
                suggestions.append("考虑更激进的阶梯止盈或更早激活移动止损")
            elif current_from_high > 15 and max_gain > 20:
                lessons.append(f"从高点回落{current_from_high:.0f}%")
        else:
            max_gain = 0
            current_from_high = 0

        # === 出场分析 (仅已平仓) ===
        if closed:
            has_tp = any("止盈" in s.get("reason", "") for s in pos.sell_history)
            has_sl = any("止损" in s.get("reason", "") for s in pos.sell_history)
            has_time = any("时间" in s.get("reason", "") for s in pos.sell_history)
            has_trailing = any("移动" in s.get("reason", "") for s in pos.sell_history)

            if has_tp and pos.pnl_percent > 0:
                exit_grade = "止盈出场"
                lessons.append("阶梯止盈执行成功, 锁定利润")
            elif has_trailing:
                exit_grade = "移动止损出场"
                if pos.pnl_percent > 0:
                    lessons.append("移动止损保住了利润")
                else:
                    lessons.append("移动止损触发但最终亏损, 可能激活太晚")
                    suggestions.append("降低移动止损激活门槛")
            elif has_sl:
                exit_grade = "硬止损出场"
                lessons.append(f"触发-30%硬止损, 亏损{pos.pnl_percent:.1f}%")
                if pos.score < 75:
                    suggestions.append("低评分币更容易触发止损, 建议减少低分入场")
                if max_gain > 20:
                    suggestions.append(f"曾涨到+{max_gain:.0f}%后回落止损, 阶梯止盈没锁住利润")
            elif has_time:
                exit_grade = "时间止损出场"
                lessons.append(f"持仓{pos.hold_hours:.0f}h超时退出")
                suggestions.append("长期横盘币应更早退出, 考虑缩短时间止损")
            else:
                exit_grade = "手动出场"
        else:
            # 持仓中的分析
            if pos.pnl_percent > 50 and not pos.trailing_stop_active:
                suggestions.append("涨幅已超50%但移动止损未激活, 检查配置")
            if pos.pnl_percent < -20:
                suggestions.append(f"当前亏损{pos.pnl_percent:.0f}%, 接近止损线, 注意风险")
            if pos.hold_hours > 48 and pos.pnl_percent < 50:
                suggestions.append(f"持仓{pos.hold_hours:.0f}h, 盈利不足, 接近时间止损")

            if pos.trailing_stop_active:
                exit_grade = "移动止损已激活"
            elif pos.pnl_percent > 0:
                exit_grade = "盈利持仓中"
            else:
                exit_grade = "亏损持仓中"

        # === 仓位分析 ===
        if pos.entry_amount > 0:
            if pos.pnl_percent < -20 and pos.entry_amount >= 1.0:
                suggestions.append("大仓位亏损, 考虑降低单笔买入量")

        # === 手续费分析 ===
        total_fees = getattr(pos, 'total_fees', 0)
        pnl_raw = getattr(pos, 'pnl_raw_percent', pos.pnl_percent)
        fee_impact = 0
        if pos.entry_amount > 0 and total_fees > 0:
            fee_impact = total_fees / pos.entry_amount * 100  # 手续费占本金百分比
            lessons.append(f"手续费{total_fees:.4f}SOL, 占本金{fee_impact:.1f}%")

            # 手续费吃掉利润的情况
            if pnl_raw > 0 and pos.pnl_percent <= 0:
                lessons.append(f"原始盈利+{pnl_raw:.1f}%被手续费吃掉, 实际亏损")
                suggestions.append("小幅盈利被手续费抵消, 考虑提高入场门槛只做大波动")
            elif pnl_raw > 0 and fee_impact > pnl_raw * 0.3:
                lessons.append(f"手续费占利润{fee_impact/pnl_raw*100:.0f}%, 侵蚀严重")
                suggestions.append("手续费占比过高, 考虑减少频繁交易或增大单笔仓位")

            # 高频交易手续费警告
            sell_count = len(pos.sell_history)
            if sell_count >= 3:
                sell_fees = getattr(pos, 'sell_fees', 0)
                lessons.append(f"分{sell_count}次卖出, 卖出手续费{sell_fees:.4f}SOL")
                if sell_fees > total_fees * 0.6:
                    suggestions.append("多次卖出累积手续费过高, 考虑合并卖出减少交易次数")

        # === 综合评价 ===
        if not suggestions:
            if pos.pnl_percent > 30:
                suggestions.append("交易表现良好, 继续保持当前策略")
            elif pos.pnl_percent > 0:
                suggestions.append("小幅盈利, 可考虑优化入场时机")
            elif not closed:
                suggestions.append("持仓观察中")

        return {
            "entry_grade": entry_grade,
            "exit_grade": exit_grade,
            "max_gain": round(max_gain, 1),
            "drawdown_from_high": round(current_from_high, 1),
            "fee_impact": round(fee_impact, 2),
            "total_fees": round(total_fees, 6),
            "lessons": lessons,
            "suggestions": suggestions,
        }

    def get_strategy_stats(self) -> Dict:
        """
        按策略统计: 胜率/平均盈亏/最大盈利/最大亏损
        用于优化策略参数
        """
        all_trades = self.closed_positions + list(self.positions.values())
        if not all_trades:
            return {}

        stats = {}
        for pos in all_trades:
            s = pos.strategy or "unknown"
            if s not in stats:
                stats[s] = {
                    "strategy": s,
                    "total": 0,
                    "wins": 0,
                    "losses": 0,
                    "total_pnl": 0,
                    "max_pnl": 0,
                    "min_pnl": 0,
                    "avg_hold_hours": 0,
                    "avg_score": 0,
                    "total_hours": 0,
                    "total_score": 0,
                }
            st = stats[s]
            st["total"] += 1
            st["total_pnl"] += pos.pnl_percent
            st["total_hours"] += pos.hold_hours
            st["total_score"] += pos.score

            if pos.pnl_percent > 0:
                st["wins"] += 1
            elif pos.pnl_percent < 0:
                st["losses"] += 1

            st["max_pnl"] = max(st["max_pnl"], pos.pnl_percent)
            st["min_pnl"] = min(st["min_pnl"], pos.pnl_percent)

        # 计算均值
        for s, st in stats.items():
            n = st["total"]
            st["win_rate"] = round(st["wins"] / n * 100, 1) if n > 0 else 0
            st["avg_pnl"] = round(st["total_pnl"] / n, 2) if n > 0 else 0
            st["avg_hold_hours"] = round(st["total_hours"] / n, 1) if n > 0 else 0
            st["avg_score"] = round(st["total_score"] / n, 0) if n > 0 else 0
            st["max_pnl"] = round(st["max_pnl"], 2)
            st["min_pnl"] = round(st["min_pnl"], 2)
            # 清理临时字段
            del st["total_hours"]
            del st["total_score"]
            del st["total_pnl"]

        return stats

    # ==================== 复盘反馈 → 策略自动优化 ====================

    def optimize_strategy(self) -> Dict:
        """
        基于复盘数据自动优化策略参数
        分析所有交易记录 → 找出亏损模式 → 调整FILTER_STANDARDS和TRADE_CONFIG
        返回: 优化报告 (做了什么调整、为什么)
        """
        all_trades = self.closed_positions + list(self.positions.values())
        if len(all_trades) < 5:
            return {"optimized": False, "reason": "交易数量不足5笔, 暂不优化", "adjustments": []}

        adjustments = []

        # === 1. 分析各评分段的胜率 → 调整pass_score ===
        score_buckets = {"60-69": [], "70-79": [], "80-89": [], "90-100": []}
        for pos in all_trades:
            s = pos.score
            if s < 70:
                score_buckets["60-69"].append(pos)
            elif s < 80:
                score_buckets["70-79"].append(pos)
            elif s < 90:
                score_buckets["80-89"].append(pos)
            else:
                score_buckets["90-100"].append(pos)

        # 低分段胜率太低 → 提高门槛
        low_score_trades = score_buckets["60-69"] + score_buckets["70-79"]
        if len(low_score_trades) >= 3:
            low_wins = sum(1 for p in low_score_trades if p.pnl_percent > 0)
            low_winrate = low_wins / len(low_score_trades)
            if low_winrate < 0.3:
                # 低分胜率不到30% → 提高评分门槛
                for key in ["sniper", "copy_trade", "signal"]:
                    old_score = FILTER_STANDARDS.get(key, {}).get("pass_score", 70)
                    new_score = min(old_score + 5, 90)
                    if new_score != old_score:
                        FILTER_STANDARDS[key]["pass_score"] = new_score
                        adjustments.append({
                            "param": f"{key}.pass_score",
                            "old": old_score, "new": new_score,
                            "reason": f"低分(<80)胜率仅{low_winrate*100:.0f}%, 提高门槛过滤低质量信号"
                        })

        # 高分段表现好 → 可以适当放宽
        high_score_trades = score_buckets["80-89"] + score_buckets["90-100"]
        if len(high_score_trades) >= 5:
            high_wins = sum(1 for p in high_score_trades if p.pnl_percent > 0)
            high_winrate = high_wins / len(high_score_trades)
            high_avg_pnl = sum(p.pnl_percent for p in high_score_trades) / len(high_score_trades)
            if high_winrate > 0.6 and high_avg_pnl > 10:
                adjustments.append({
                    "param": "高分策略验证",
                    "old": "-", "new": "-",
                    "reason": f"高分(>=80)胜率{high_winrate*100:.0f}%, 平均盈利+{high_avg_pnl:.1f}%, 策略有效"
                })

        # === 2. 分析各策略表现 → 调仓位大小 ===
        strategy_perf = {}
        for pos in all_trades:
            s = pos.strategy or "unknown"
            if s not in strategy_perf:
                strategy_perf[s] = {"trades": [], "total_pnl": 0}
            strategy_perf[s]["trades"].append(pos)
            strategy_perf[s]["total_pnl"] += pos.pnl_percent

        for strat, data in strategy_perf.items():
            n = len(data["trades"])
            if n < 3:
                continue
            avg_pnl = data["total_pnl"] / n
            wins = sum(1 for p in data["trades"] if p.pnl_percent > 0)
            winrate = wins / n

            # 策略持续亏损 → 降低仓位
            if avg_pnl < -10 and winrate < 0.3:
                old_sol = TRADE_CONFIG["max_position_sol"]
                new_sol = max(round(old_sol * 0.7, 2), 0.1)
                if new_sol != old_sol:
                    TRADE_CONFIG["max_position_sol"] = new_sol
                    adjustments.append({
                        "param": "max_position_sol",
                        "old": old_sol, "new": new_sol,
                        "reason": f"策略{strat}胜率{winrate*100:.0f}%/平均{avg_pnl:+.1f}%, 降低仓位控制风险"
                    })

        # === 3. 分析止损触发率 → 调整止损参数 ===
        stop_loss_trades = [p for p in all_trades if
                          any("硬止损" in s.get("reason", "") for s in p.sell_history)]
        if len(stop_loss_trades) >= 3:
            sl_ratio = len(stop_loss_trades) / len(all_trades)
            if sl_ratio > 0.4:
                # 止损触发太频繁 → 说明入场质量差或止损太紧
                old_sl = TRADE_CONFIG["stop_loss_percent"]
                new_sl = max(old_sl - 5, -50)
                if new_sl != old_sl:
                    TRADE_CONFIG["stop_loss_percent"] = new_sl
                    adjustments.append({
                        "param": "stop_loss_percent",
                        "old": f"{old_sl}%", "new": f"{new_sl}%",
                        "reason": f"止损触发率{sl_ratio*100:.0f}%过高, 适当放宽止损"
                    })

        # === 4. 分析利润回吐 → 调整移动止损 ===
        profit_retrace = []
        for pos in all_trades:
            if pos.highest_price > 0 and pos.entry_price > 0:
                max_gain = (pos.highest_price - pos.entry_price) / pos.entry_price * 100
                if max_gain > 30 and pos.pnl_percent < max_gain * 0.3:
                    profit_retrace.append(pos)

        if len(profit_retrace) >= 3:
            retrace_ratio = len(profit_retrace) / len(all_trades)
            if retrace_ratio > 0.2:
                old_activate = TRADE_CONFIG["trailing_stop_activate"]
                new_activate = max(old_activate - 10, 20)
                if new_activate != old_activate:
                    TRADE_CONFIG["trailing_stop_activate"] = new_activate
                    adjustments.append({
                        "param": "trailing_stop_activate",
                        "old": f"涨{old_activate}%", "new": f"涨{new_activate}%",
                        "reason": f"{len(profit_retrace)}笔交易利润回吐严重(涨30%+后回落), 更早激活移动止损"
                    })

        # === 5. 分析手续费侵蚀 → 调整最小盈利目标 ===
        fee_eaten = [p for p in all_trades
                     if getattr(p, 'pnl_raw_percent', 0) > 0 and p.pnl_percent <= 0]
        if len(fee_eaten) >= 3:
            adjustments.append({
                "param": "入场策略建议",
                "old": "-", "new": "-",
                "reason": f"{len(fee_eaten)}笔交易原始盈利被手续费吃掉, 建议只做预期涨幅>5%的信号"
            })

        # === 6. 分析持仓时长 → 调整时间止损 ===
        long_hold_losers = [p for p in all_trades
                           if p.hold_hours > 48 and p.pnl_percent < 0]
        if len(long_hold_losers) >= 3:
            old_hours = TRADE_CONFIG["max_hold_hours"]
            new_hours = max(old_hours - 12, 24)
            if new_hours != old_hours:
                TRADE_CONFIG["max_hold_hours"] = new_hours
                adjustments.append({
                    "param": "max_hold_hours",
                    "old": f"{old_hours}h", "new": f"{new_hours}h",
                    "reason": f"{len(long_hold_losers)}笔持仓超48h仍亏损, 缩短时间止损"
                })

        # === 7. 复盘建议汇总分析 → 找出反复出现的建议 ===
        suggestion_counter = {}
        for pos in all_trades:
            analysis = self._analyze_trade(pos, pos in self.closed_positions)
            for s in analysis.get("suggestions", []):
                # 归类建议
                if "提高入场评分" in s or "过滤低分" in s:
                    suggestion_counter["raise_score"] = suggestion_counter.get("raise_score", 0) + 1
                elif "降低仓位" in s or "减少单笔" in s:
                    suggestion_counter["reduce_size"] = suggestion_counter.get("reduce_size", 0) + 1
                elif "移动止损" in s or "阶梯止盈" in s:
                    suggestion_counter["adjust_tp_sl"] = suggestion_counter.get("adjust_tp_sl", 0) + 1
                elif "手续费" in s or "频繁交易" in s:
                    suggestion_counter["fee_issue"] = suggestion_counter.get("fee_issue", 0) + 1
                elif "缩短时间" in s or "更早退出" in s:
                    suggestion_counter["time_issue"] = suggestion_counter.get("time_issue", 0) + 1

        # 复盘建议超过5次重复出现 → 追加优化动作
        if suggestion_counter.get("raise_score", 0) >= 5:
            adjustments.append({
                "param": "复盘汇总",
                "old": "-", "new": "-",
                "reason": f"复盘中{suggestion_counter['raise_score']}次建议提高入场评分, 低分入场问题突出"
            })
        if suggestion_counter.get("fee_issue", 0) >= 5:
            adjustments.append({
                "param": "复盘汇总",
                "old": "-", "new": "-",
                "reason": f"复盘中{suggestion_counter['fee_issue']}次出现手续费问题, 建议减少小额频繁交易"
            })

        # === 8. 自动黑名单: 同一合约多次亏损 → 加黑名单 ===
        addr_pnl = {}
        for pos in all_trades:
            addr = pos.token_address
            if addr not in addr_pnl:
                addr_pnl[addr] = {"symbol": pos.symbol, "losses": 0, "trades": 0}
            addr_pnl[addr]["trades"] += 1
            if pos.pnl_percent < -15:
                addr_pnl[addr]["losses"] += 1

        new_blacklisted = 0
        for addr, info in addr_pnl.items():
            if info["losses"] >= 2 and not self.is_blacklisted(addr):
                self.add_to_blacklist(addr, info["symbol"],
                                      f"多次亏损({info['losses']}/{info['trades']}笔)")
                new_blacklisted += 1

        if new_blacklisted > 0:
            adjustments.append({
                "param": "黑名单",
                "old": "-", "new": f"+{new_blacklisted}",
                "reason": f"新增{new_blacklisted}个黑名单代币(多次亏损>15%)"
            })

        # 保存优化记录
        from datetime import datetime
        report = {
            "optimized": len(adjustments) > 0,
            "time": time.time(),
            "time_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_trades": len(all_trades),
            "adjustments": adjustments,
            "suggestion_summary": suggestion_counter,
            "blacklist_count": len(self.blacklist),
        }

        if adjustments:
            log.info(f"[优化] 基于{len(all_trades)}笔交易复盘, 执行{len(adjustments)}项调整")
            for adj in adjustments:
                log.info(f"  {adj['param']}: {adj['old']} → {adj['new']} | {adj['reason']}")

            # 持久化保存优化后的参数
            self.optimization_history.append(report)
            self._save_optimization_state()

            # 保存复盘记录到炒币大王目录
            self._save_review_log(report)

        return report


# 单例
position_manager = PositionManager()
