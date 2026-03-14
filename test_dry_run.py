"""模拟盘测试 - 运行2轮扫描 + 持仓监控"""
import sys
import os
import time
sys.path.insert(0, os.path.dirname(__file__))

from config import TRADE_CONFIG, DRY_RUN, CHAINS
from gmgn_api import GmgnAPI, TokenInfo
from utils.token_safety import check_token_safety, get_position_suggestion
from utils.position_manager import position_manager
from utils.logger import log
from strategies.sniper import SniperStrategy
from strategies.copy_trade import CopyTradeStrategy
from strategies.signals import SignalStrategy

print("=" * 70)
print(f"  模拟盘测试 (DRY_RUN={DRY_RUN})")
print(f"  最大持仓: {TRADE_CONFIG['max_open_positions']} 个")
print(f"  单笔上限: {TRADE_CONFIG['max_position_sol']} SOL")
print("=" * 70)

# 导入执行器
from main import executor, handle_sniper_signal, handle_copy_signal, handle_signal_strategy

api = GmgnAPI()

# ==================== 第1轮: 扫描 + 模拟买入 ====================
print("\n" + "=" * 70)
print("  第1轮: 扫描信号 + 模拟买入")
print("=" * 70)

# 狙击
sniper = SniperStrategy(chains=["sol"], on_signal=handle_sniper_signal)
sniper_signals = sniper.scan_once()
print(f"\n  狙击信号: {len(sniper_signals)} 个")
sniper.close()

# 跟单
copier = CopyTradeStrategy(chains=["sol"], on_signal=handle_copy_signal)
copy_signals = copier.scan_once()
print(f"  跟单信号: {len(copy_signals)} 个")
copier.close()

# 技术指标
sig = SignalStrategy(chains=["sol"], on_signal=handle_signal_strategy)
tech_signals = sig.scan_once()
print(f"  技术信号: {len(tech_signals)} 个")
sig.close()

# 查看持仓
print("\n" + position_manager.get_portfolio_summary())

# ==================== 持仓监控: 获取最新价格检查止盈止损 ====================
if position_manager.positions:
    print("\n" + "=" * 70)
    print("  持仓监控: 获取最新价格 + 检查止盈止损")
    print("=" * 70)

    # 批量获取价格
    all_addrs = list(position_manager.positions.keys())
    chain = list(position_manager.positions.values())[0].chain
    prices = api.get_token_prices(chain, all_addrs)
    print(f"  获取到 {len(prices)}/{len(all_addrs)} 个代币的价格")

    for addr, pos in list(position_manager.positions.items()):
        current_price = prices.get(addr, 0)
        try:
            if current_price > 0:
                actions = position_manager.update_price(addr, current_price)
                pnl = pos.pnl_percent

                print(
                    f"\n  {pos.symbol:12s} | "
                    f"入场: ${pos.entry_price:.10f} → 当前: ${current_price:.10f} | "
                    f"盈亏: {pnl:+.1f}% | "
                    f"最高: ${pos.highest_price:.10f} | "
                    f"移动止损: {'已激活' if pos.trailing_stop_active else '未激活'}"
                )

                if actions:
                    for a in actions:
                        print(
                            f"    → 触发: {a['action']} | "
                            f"卖出 {a['sell_percent']:.0f}% | "
                            f"原因: {a['reason']}"
                        )
                        # 执行模拟卖出
                        position_manager.record_sell(addr, a["sell_percent"], a["reason"], "DRY_RUN")
                else:
                    # 检查各止盈阶段距离
                    stages = TRADE_CONFIG["take_profit_stages"]
                    for stage in stages:
                        if pnl < stage["gain_pct"]:
                            diff = stage["gain_pct"] - pnl
                            print(f"    距下一止盈 +{stage['gain_pct']}%卖{stage['sell_pct']}% 还差 {diff:.1f}%")
                            break

                    # 止损距离
                    stop = TRADE_CONFIG["stop_loss_percent"]
                    if pnl > stop:
                        print(f"    距止损 {stop}% 还差 {abs(pnl - stop):.1f}%")

            else:
                print(f"\n  {pos.symbol:12s} | 未获取到价格")
        except Exception as e:
            print(f"  {pos.symbol}: 错误 - {e}")

    # 更新后的持仓
    print("\n" + position_manager.get_portfolio_summary())

# ==================== 第2轮: 等5秒再扫一遍 ====================
print("\n" + "=" * 70)
print("  等待5秒后第2轮扫描...")
print("=" * 70)
time.sleep(5)

sniper2 = SniperStrategy(chains=["sol"], on_signal=handle_sniper_signal)
sniper_signals2 = sniper2.scan_once()
print(f"\n  第2轮狙击信号: {len(sniper_signals2)} 个")
sniper2.close()

sig2 = SignalStrategy(chains=["sol"], on_signal=handle_signal_strategy)
tech_signals2 = sig2.scan_once()
print(f"  第2轮技术信号: {len(tech_signals2)} 个")
sig2.close()

# 最终持仓
print("\n" + position_manager.get_portfolio_summary())

api.close()

print(f"""
{'='*70}
  模拟盘测试完成!
  总持仓: {len(position_manager.positions)} 个
  已平仓: {len(position_manager.closed_positions)} 个
  今日交易: {position_manager.daily_trades} 笔
  今日亏损: {position_manager.daily_loss:.1f}%
{'='*70}
""")
