"""
Meme币交易系统 - 可视化面板
Flask Web Dashboard + 实时数据

启动: python dashboard.py
访问: http://localhost:5000
"""
import sys
import os
import time
import json
import threading
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import Flask, render_template, jsonify, request
from config import TRADE_CONFIG, DRY_RUN, CHAINS, FILTER_STANDARDS, SCAN_INTERVALS
from utils.position_manager import position_manager
from utils.logger import log
from gmgn_api import GmgnAPI
from main import executor, handle_sniper_signal, handle_copy_signal, handle_signal_strategy

app = Flask(__name__)

# ==================== 全局状态 ====================
dashboard_state = {
    "signals": [],          # 最近信号记录
    "scan_log": [],         # 扫描日志
    "last_scan_time": 0,
    "strategies_running": {
        "sniper": False,
        "copy_trade": False,
        "signal": False,
    },
    "price_cache": {},      # 最新价格缓存
    "pnl_history": [],      # 盈亏曲线历史 [{time, avg_pnl, total_pnl, count}]
    "asset_history": [],    # 总资产历史 [{time, total_value, wallet_sol, wallet_bnb, position_value}]
    "anomaly_alerts": [],   # 异常警报
}

MAX_SIGNALS = 100  # 最多保留100条信号记录
MAX_LOG = 50


def add_signal(signal_type, symbol, chain, score, amount, reason, extra=""):
    """记录信号到面板"""
    dashboard_state["signals"].insert(0, {
        "time": datetime.now().strftime("%H:%M:%S"),
        "timestamp": time.time(),
        "type": signal_type,
        "symbol": symbol,
        "chain": chain.upper(),
        "score": round(score, 0),
        "amount": amount,
        "reason": reason,
        "extra": extra,
    })
    if len(dashboard_state["signals"]) > MAX_SIGNALS:
        dashboard_state["signals"] = dashboard_state["signals"][:MAX_SIGNALS]


def add_log(msg):
    """记录日志到面板"""
    dashboard_state["scan_log"].insert(0, {
        "time": datetime.now().strftime("%H:%M:%S"),
        "msg": msg,
    })
    if len(dashboard_state["scan_log"]) > MAX_LOG:
        dashboard_state["scan_log"] = dashboard_state["scan_log"][:MAX_LOG]


# ==================== API 路由 ====================

@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/wallet")
def api_wallet():
    """钱包余额"""
    import requests
    balances = {}
    # SOL余额
    try:
        rpc = CHAINS["sol"]["rpc_url"]
        private_key = CHAINS["sol"].get("private_key", "")
        if private_key:
            # 从私钥推导公钥
            try:
                import base58
                key_bytes = base58.b58decode(private_key)
                if len(key_bytes) == 64:
                    pub_bytes = key_bytes[32:]
                else:
                    pub_bytes = key_bytes
                sol_address = base58.b58encode(pub_bytes).decode()
            except Exception:
                sol_address = ""
        else:
            sol_address = ""

        if sol_address:
            resp = requests.post(rpc, json={
                "jsonrpc": "2.0", "id": 1,
                "method": "getBalance",
                "params": [sol_address]
            }, timeout=5)
            data = resp.json()
            lamports = data.get("result", {}).get("value", 0)
            balances["sol"] = {
                "balance": round(lamports / 1e9, 4),
                "address": sol_address,
                "token": "SOL",
            }
    except Exception as e:
        balances["sol"] = {"balance": 0, "address": "", "token": "SOL", "error": str(e)}

    # BNB余额
    try:
        rpc = CHAINS["bsc"]["rpc_url"]
        private_key = CHAINS["bsc"].get("private_key", "")
        if private_key:
            try:
                from eth_account import Account
                acct = Account.from_key(private_key)
                bsc_address = acct.address
            except Exception:
                bsc_address = ""
        else:
            bsc_address = ""

        if bsc_address:
            resp = requests.post(rpc, json={
                "jsonrpc": "2.0", "id": 1,
                "method": "eth_getBalance",
                "params": [bsc_address, "latest"]
            }, timeout=5)
            data = resp.json()
            wei = int(data.get("result", "0x0"), 16)
            balances["bsc"] = {
                "balance": round(wei / 1e18, 4),
                "address": bsc_address,
                "token": "BNB",
            }
    except Exception as e:
        balances["bsc"] = {"balance": 0, "address": "", "token": "BNB", "error": str(e)}

    return jsonify(balances)


@app.route("/api/portfolio")
def api_portfolio():
    """持仓数据"""
    positions = []
    for addr, pos in position_manager.positions.items():
        positions.append({
            "address": addr,
            "symbol": pos.symbol,
            "chain": pos.chain.upper(),
            "entry_price": pos.entry_price,
            "current_price": pos.current_price,
            "highest_price": pos.highest_price,
            "pnl_percent": round(pos.pnl_percent, 2),
            "pnl_raw_percent": round(getattr(pos, 'pnl_raw_percent', pos.pnl_percent), 2),
            "remaining_percent": round(pos.remaining_percent, 1),
            "sold_percent": round(pos.sold_percent, 1),
            "hold_hours": round(pos.hold_hours, 1),
            "trailing_stop_active": pos.trailing_stop_active,
            "strategy": pos.strategy,
            "score": round(pos.score, 0),
            "entry_amount": pos.entry_amount,
            "sell_history": pos.sell_history,
            "total_fees": round(getattr(pos, 'total_fees', 0), 6),
            "buy_fee": round(getattr(pos, 'buy_fee', 0), 6),
            "sell_fees": round(getattr(pos, 'sell_fees', 0), 6),
        })

    # 已平仓
    closed = []
    for pos in position_manager.closed_positions[-20:]:
        closed.append({
            "symbol": pos.symbol,
            "chain": pos.chain.upper(),
            "pnl_percent": round(pos.pnl_percent, 2),
            "strategy": pos.strategy,
            "hold_hours": round(pos.hold_hours, 1),
            "total_fees": round(getattr(pos, 'total_fees', 0), 6),
        })

    # 统计
    total_pnl = sum(p["pnl_percent"] for p in positions) if positions else 0
    avg_pnl = total_pnl / len(positions) if positions else 0
    winning = sum(1 for p in positions if p["pnl_percent"] > 0)
    losing = sum(1 for p in positions if p["pnl_percent"] < 0)
    total_fees = sum(p["total_fees"] for p in positions)

    return jsonify({
        "positions": positions,
        "closed": closed,
        "stats": {
            "count": len(positions),
            "max_positions": TRADE_CONFIG["max_open_positions"],
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(avg_pnl, 2),
            "winning": winning,
            "losing": losing,
            "daily_trades": position_manager.daily_trades,
            "max_daily_trades": TRADE_CONFIG["max_daily_trades"],
            "daily_loss": round(position_manager.daily_loss, 2),
            "max_daily_loss": TRADE_CONFIG["max_daily_loss_percent"],
            "closed_count": len(position_manager.closed_positions),
            "total_fees": round(total_fees, 4),
        },
    })


@app.route("/api/signals")
def api_signals():
    """最近信号"""
    return jsonify(dashboard_state["signals"][:50])


@app.route("/api/config")
def api_config():
    """交易配置"""
    return jsonify({
        "dry_run": DRY_RUN,
        "trade": {
            "max_position_sol": TRADE_CONFIG["max_position_sol"],
            "max_position_bnb": TRADE_CONFIG["max_position_bnb"],
            "max_open_positions": TRADE_CONFIG["max_open_positions"],
            "max_daily_trades": TRADE_CONFIG["max_daily_trades"],
            "slippage": TRADE_CONFIG["slippage"],
            "anti_mev": TRADE_CONFIG["anti_mev"],
        },
        "take_profit": TRADE_CONFIG["take_profit_stages"],
        "stop_loss": {
            "hard": TRADE_CONFIG["stop_loss_percent"],
            "trailing_activate": TRADE_CONFIG["trailing_stop_activate"],
            "trailing_percent": TRADE_CONFIG["trailing_stop_percent"],
            "max_hold_hours": TRADE_CONFIG["max_hold_hours"],
            "min_profit_for_hold": TRADE_CONFIG["min_profit_for_hold"],
        },
        "dev_sell": {
            "trigger_pct": TRADE_CONFIG["dev_sell_trigger_pct"],
            "action_pct": TRADE_CONFIG["dev_sell_action_pct"],
        },
        "fees": {
            "buy_fee_pct": TRADE_CONFIG.get("buy_fee_pct", 1.0),
            "sell_fee_pct": TRADE_CONFIG.get("sell_fee_pct", 1.0),
            "pump_fee_pct": TRADE_CONFIG.get("pump_fee_pct", 1.0),
            "gas_fee_sol": TRADE_CONFIG.get("gas_fee_sol", 0.006),
            "gas_fee_bnb": TRADE_CONFIG.get("gas_fee_bnb", 0.001),
        },
        "scan_intervals": SCAN_INTERVALS,
    })


@app.route("/api/status")
def api_status():
    """系统状态"""
    return jsonify({
        "strategies": dashboard_state["strategies_running"],
        "last_scan": dashboard_state["last_scan_time"],
        "log": dashboard_state["scan_log"][:20],
        "uptime": time.time(),
        "dry_run": DRY_RUN,
    })


@app.route("/api/optimize")
def api_optimize():
    """手动触发策略优化"""
    report = position_manager.optimize_strategy()
    if report["optimized"]:
        add_log(f"[优化] 执行{len(report['adjustments'])}项策略调整")
    else:
        add_log(f"[优化] {report.get('reason', '无需调整')}")
    return jsonify(report)


@app.route("/api/optimization_history")
def api_optimization_history():
    """优化历史 + 黑名单"""
    return jsonify({
        "history": position_manager.optimization_history[-20:],
        "blacklist": [
            {"address": addr[:8] + "...", "symbol": info["symbol"], "reason": info["reason"]}
            for addr, info in position_manager.blacklist.items()
        ],
        "blacklist_count": len(position_manager.blacklist),
        "current_params": {
            "pass_scores": {k: v.get("pass_score", "N/A") for k, v in FILTER_STANDARDS.items()},
            "max_position_sol": TRADE_CONFIG["max_position_sol"],
            "stop_loss": TRADE_CONFIG["stop_loss_percent"],
            "trailing_activate": TRADE_CONFIG["trailing_stop_activate"],
            "max_hold_hours": TRADE_CONFIG["max_hold_hours"],
        },
    })


@app.route("/api/scan")
def api_scan():
    """手动触发扫描（异步）"""
    def do_scan():
        try:
            add_log("开始扫描...")
            api = GmgnAPI()

            # 狙击扫描
            from strategies.sniper import SniperStrategy
            sniper = SniperStrategy(chains=["sol", "bsc"])
            signals = sniper.scan_once()
            for s in signals:
                t = s["token"]
                report = s.get("safety_report")
                score = report.score if report else 0
                add_signal("SNIPER", t.symbol, t.chain, score,
                           s.get("suggested_amount", 0),
                           s.get("position_reason", ""),
                           f"MC=${t.market_cap:,.0f}")
            sniper.close()
            add_log(f"狙击: {len(signals)} 个信号")

            # 跟单扫描
            from strategies.copy_trade import CopyTradeStrategy
            copier = CopyTradeStrategy(chains=["sol", "bsc"])
            copy_sigs = copier.scan_once()
            for s in copy_sigs:
                if s.get("type") in ("CONSENSUS_BUY", "COPY_BUY"):
                    t = s["token"]
                    add_signal(s["type"], t.symbol, t.chain, s.get("score", 0),
                               s.get("suggested_amount", 0),
                               s.get("position_reason", ""),
                               f"买方={s.get('buyer_count', 0)}个")
            copier.close()
            add_log(f"跟单: {len(copy_sigs)} 个信号")

            # 技术指标扫描
            from strategies.signals import SignalStrategy
            sig = SignalStrategy(chains=["sol", "bsc"])
            tech_sigs = sig.scan_once()
            for s in tech_sigs:
                t = s["token"]
                report = s.get("safety_report")
                score = report.score if report else 0
                add_signal(s["type"], t.symbol, t.chain, score,
                           0, "", f"MC=${t.market_cap:,.0f}")
            sig.close()
            add_log(f"技术指标: {len(tech_sigs)} 个信号")

            api.close()
            dashboard_state["last_scan_time"] = time.time()
            total = len(signals) + len(copy_sigs) + len(tech_sigs)
            add_log(f"扫描完成! 共 {total} 个信号")
        except Exception as e:
            add_log(f"扫描错误: {e}")

    t = threading.Thread(target=do_scan, daemon=True)
    t.start()
    return jsonify({"status": "scanning"})


@app.route("/api/sell", methods=["POST"])
def api_sell():
    """手动卖出（单个持仓或一键全部平仓）"""
    data = json.loads(request.data) if request.data else {}
    address = data.get("address", "")
    sell_all = data.get("sell_all", False)
    sell_percent = data.get("percent", 100)

    results = []
    if sell_all:
        # 一键全部平仓
        addrs = list(position_manager.positions.keys())
        for addr in addrs:
            try:
                position_manager.record_sell(addr, 100, "手动平仓")
                pos_sym = addr[:8]
                results.append({"address": addr, "status": "ok"})
                add_log(f"[手动] 全部平仓: {addr[:8]}...")
            except Exception as e:
                results.append({"address": addr, "status": "error", "msg": str(e)})
        return jsonify({"status": "ok", "closed": len(results), "results": results})
    elif address:
        # 单个持仓卖出
        if address not in position_manager.positions:
            return jsonify({"status": "error", "msg": "持仓不存在"})
        pos = position_manager.positions[address]
        symbol = pos.symbol
        position_manager.record_sell(address, sell_percent, f"手动卖出{sell_percent}%")
        add_log(f"[手动] 卖出 {symbol} {sell_percent}%")
        return jsonify({"status": "ok", "symbol": symbol, "percent": sell_percent})
    else:
        return jsonify({"status": "error", "msg": "缺少地址参数"})


@app.route("/api/pnl_history")
def api_pnl_history():
    """盈亏曲线历史数据"""
    return jsonify(dashboard_state.get("pnl_history", []))


@app.route("/api/token_chart/<address>")
def api_token_chart(address):
    """代币价格历史（从GMGN获取K线数据）"""
    try:
        api = GmgnAPI()
        pos = position_manager.positions.get(address)
        chain = pos.chain if pos else "sol"
        # 用GMGN的价格历史接口
        url = f"{api.base_url}/defi/quotation/v1/tokens/kline/{chain}/{address}?resolution=15&from_time={int(time.time())-86400}&to_time={int(time.time())}"
        import requests
        resp = requests.get(url, headers=api.headers, timeout=10)
        data = resp.json()
        api.close()
        bars = data.get("data", {}).get("bars", []) if data.get("code") == 0 else []
        return jsonify({"bars": bars, "symbol": pos.symbol if pos else address[:8]})
    except Exception as e:
        return jsonify({"bars": [], "error": str(e)})


@app.route("/api/market_sentiment")
def api_market_sentiment():
    """市场情绪指标 - BTC价格 + 恐贪指数"""
    import requests
    result = {"btc_price": 0, "btc_change_24h": 0, "fear_greed": 0, "fear_greed_label": ""}
    # BTC价格
    try:
        resp = requests.get("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd&include_24hr_change=true", timeout=5)
        btc = resp.json().get("bitcoin", {})
        result["btc_price"] = btc.get("usd", 0)
        result["btc_change_24h"] = round(btc.get("usd_24h_change", 0), 2)
    except Exception:
        pass
    # 恐贪指数
    try:
        resp = requests.get("https://api.alternative.me/fng/?limit=1", timeout=5)
        fng = resp.json().get("data", [{}])[0]
        result["fear_greed"] = int(fng.get("value", 50))
        result["fear_greed_label"] = fng.get("value_classification", "Neutral")
    except Exception:
        pass
    return jsonify(result)


@app.route("/api/onchain/<chain>/<address>")
def api_onchain(chain, address):
    """链上监控 - 大户交易、LP变动"""
    try:
        api = GmgnAPI()
        import requests
        # 获取代币的顶级买家/持仓者
        url = f"{api.base_url}/defi/quotation/v1/tokens/top_buyers/{chain}/{address}"
        resp = requests.get(url, headers=api.headers, timeout=10)
        data = resp.json()
        api.close()
        holders = data.get("data", {}).get("holders", []) if data.get("code") == 0 else []
        return jsonify({"holders": holders[:20]})
    except Exception as e:
        return jsonify({"holders": [], "error": str(e)})


@app.route("/api/export")
def api_export():
    """导出交易记录为CSV"""
    import csv
    import io
    from flask import Response

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["币种", "链", "策略", "评分", "入场价", "当前价", "最高价",
                     "盈亏%", "原始盈亏%", "手续费", "剩余%", "持仓时间(h)", "状态"])

    for addr, pos in position_manager.positions.items():
        writer.writerow([
            pos.symbol, pos.chain.upper(), pos.strategy, round(pos.score),
            pos.entry_price, pos.current_price, pos.highest_price,
            round(pos.pnl_percent, 2), round(getattr(pos, 'pnl_raw_percent', pos.pnl_percent), 2),
            round(getattr(pos, 'total_fees', 0), 6), round(pos.remaining_percent, 1),
            round(pos.hold_hours, 1), "移动止损" if pos.trailing_stop_active else "持有中"
        ])

    for pos in position_manager.closed_positions:
        writer.writerow([
            pos.symbol, pos.chain.upper(), pos.strategy, round(pos.score),
            pos.entry_price, pos.current_price, pos.highest_price,
            round(pos.pnl_percent, 2), round(getattr(pos, 'pnl_raw_percent', pos.pnl_percent), 2),
            round(getattr(pos, 'total_fees', 0), 6), 0,
            round(pos.hold_hours, 1), "已平仓"
        ])

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment;filename=trades_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"}
    )


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    """简易回测 - 基于已有交易数据分析策略表现"""
    reviews = position_manager.get_trade_reviews()
    stats = position_manager.get_strategy_stats()

    # 按时间段分析
    all_trades = reviews.get("reviews", []) if isinstance(reviews, dict) else reviews
    total = len(all_trades)
    if total == 0:
        return jsonify({"status": "no_data", "msg": "无历史交易数据可回测"})

    winning = sum(1 for t in all_trades if t.get("pnl_percent", 0) > 0)
    avg_pnl = sum(t.get("pnl_percent", 0) for t in all_trades) / total if total else 0
    max_win = max((t.get("pnl_percent", 0) for t in all_trades), default=0)
    max_loss = min((t.get("pnl_percent", 0) for t in all_trades), default=0)

    # 按评分区间统计
    score_ranges = {"60-70": [], "70-80": [], "80-90": [], "90+": []}
    for t in all_trades:
        score = t.get("score", 0)
        if score >= 90: score_ranges["90+"].append(t)
        elif score >= 80: score_ranges["80-90"].append(t)
        elif score >= 70: score_ranges["70-80"].append(t)
        else: score_ranges["60-70"].append(t)

    score_analysis = {}
    for rng, trades in score_ranges.items():
        if trades:
            w = sum(1 for t in trades if t.get("pnl_percent", 0) > 0)
            score_analysis[rng] = {
                "count": len(trades),
                "win_rate": round(w / len(trades) * 100, 1),
                "avg_pnl": round(sum(t.get("pnl_percent", 0) for t in trades) / len(trades), 2),
            }

    return jsonify({
        "status": "ok",
        "total_trades": total,
        "win_rate": round(winning / total * 100, 1) if total else 0,
        "avg_pnl": round(avg_pnl, 2),
        "max_win": round(max_win, 2),
        "max_loss": round(max_loss, 2),
        "strategy_stats": stats,
        "score_analysis": score_analysis,
    })


@app.route("/api/blacklist", methods=["GET", "POST"])
def api_blacklist():
    """黑名单管理"""
    if request.method == "POST":
        data = json.loads(request.data) if request.data else {}
        address = data.get("address", "")
        symbol = data.get("symbol", address[:8])
        reason = data.get("reason", "手动拉黑")
        if address:
            position_manager.add_to_blacklist(address, symbol, reason)
            add_log(f"[黑名单] 添加: {symbol} | {reason}")
            return jsonify({"status": "ok"})
        return jsonify({"status": "error", "msg": "缺少地址"})

    return jsonify({
        "items": [
            {"address": addr, "symbol": info["symbol"], "reason": info["reason"],
             "time": info.get("time", 0)}
            for addr, info in position_manager.blacklist.items()
        ],
        "count": len(position_manager.blacklist),
    })


@app.route("/api/anomaly_check")
def api_anomaly_check():
    """异常检测 - 检查持仓中的异常情况"""
    anomalies = []
    for addr, pos in position_manager.positions.items():
        # 价格归零检测
        if pos.current_price <= 0 or (pos.entry_price > 0 and pos.current_price / pos.entry_price < 0.01):
            anomalies.append({
                "type": "price_crash", "level": "critical",
                "symbol": pos.symbol, "address": addr,
                "msg": f"价格暴跌 {pos.pnl_percent:.1f}%，疑似Rug Pull"
            })
        # 持仓时间过长
        if pos.hold_hours > 72 and pos.pnl_percent < 50:
            anomalies.append({
                "type": "time_warning", "level": "warning",
                "symbol": pos.symbol, "address": addr,
                "msg": f"持仓{pos.hold_hours:.0f}h，盈亏仅{pos.pnl_percent:.1f}%"
            })
        # 高手续费侵蚀
        if pos.entry_amount > 0:
            fee_pct = getattr(pos, 'total_fees', 0) / pos.entry_amount * 100
            if fee_pct > 5:
                anomalies.append({
                    "type": "high_fees", "level": "warning",
                    "symbol": pos.symbol, "address": addr,
                    "msg": f"手续费占本金{fee_pct:.1f}%"
                })

    # 关联性检查 - 同策略同链集中度
    chain_count = {}
    for pos in position_manager.positions.values():
        key = f"{pos.chain}_{pos.strategy}"
        chain_count[key] = chain_count.get(key, 0) + 1
    for key, count in chain_count.items():
        if count > 20:
            chain, strategy = key.split("_", 1)
            anomalies.append({
                "type": "concentration", "level": "warning",
                "symbol": "", "address": "",
                "msg": f"{chain.upper()} {strategy} 持仓{count}个，风险集中"
            })

    return jsonify({"anomalies": anomalies, "count": len(anomalies)})


@app.route("/api/reviews")
def api_reviews():
    """交易复盘数据"""
    reviews = position_manager.get_trade_reviews()
    stats = position_manager.get_strategy_stats()
    return jsonify({
        "reviews": reviews,
        "strategy_stats": stats,
    })


@app.route("/api/prices/refresh")
def api_refresh_prices():
    """刷新持仓价格（按链分组批量查询）"""
    if not position_manager.positions:
        return jsonify({"status": "no_positions"})

    def do_refresh():
        try:
            api = GmgnAPI()
            # 按链分组
            chain_addrs = {}
            for addr, pos in position_manager.positions.items():
                chain_addrs.setdefault(pos.chain, []).append(addr)

            total_ok = 0
            total_all = len(position_manager.positions)
            for chain, addrs in chain_addrs.items():
                try:
                    prices = api.get_token_prices(chain, addrs)
                    for addr, price in prices.items():
                        if price > 0:
                            position_manager.update_price(addr, price)
                            dashboard_state["price_cache"][addr] = price
                            total_ok += 1
                except Exception as ce:
                    add_log(f"[{chain.upper()}] 价格刷新错误: {ce}")

            api.close()
            add_log(f"价格刷新: {total_ok}/{total_all} 个")
        except Exception as e:
            add_log(f"价格刷新错误: {e}")

    t = threading.Thread(target=do_refresh, daemon=True)
    t.start()
    return jsonify({"status": "refreshing"})


# ==================== 后台自动任务 ====================

def auto_scan_loop():
    """后台自动扫描信号 + 自动执行交易 + 定期优化策略"""
    time.sleep(5)  # 等Flask启动
    scan_count = 0
    while True:
        scan_count += 1
        try:
            add_log("[自动] 开始扫描...")

            # 狙击
            from strategies.sniper import SniperStrategy
            sniper = SniperStrategy(chains=["sol", "bsc"], on_signal=handle_sniper_signal)
            signals = sniper.scan_once()
            for s in signals:
                t = s["token"]
                report = s.get("safety_report")
                score = report.score if report else 0
                add_signal("SNIPER", t.symbol, t.chain, score,
                           s.get("suggested_amount", 0),
                           s.get("position_reason", ""),
                           f"MC=${t.market_cap:,.0f}")
            sniper.close()

            # 跟单
            from strategies.copy_trade import CopyTradeStrategy
            copier = CopyTradeStrategy(chains=["sol", "bsc"], on_signal=handle_copy_signal)
            copy_sigs = copier.scan_once()
            for s in copy_sigs:
                if s.get("type") in ("CONSENSUS_BUY", "COPY_BUY"):
                    t = s["token"]
                    add_signal(s["type"], t.symbol, t.chain, s.get("score", 0),
                               s.get("suggested_amount", 0),
                               s.get("position_reason", ""),
                               f"买方={s.get('buyer_count', 0)}个")
            copier.close()

            # 技术指标
            from strategies.signals import SignalStrategy
            sig = SignalStrategy(chains=["sol", "bsc"], on_signal=handle_signal_strategy)
            tech_sigs = sig.scan_once()
            for s in tech_sigs:
                t = s["token"]
                report = s.get("safety_report")
                score = report.score if report else 0
                add_signal(s["type"], t.symbol, t.chain, score,
                           0, "", f"MC=${t.market_cap:,.0f}")
            sig.close()

            dashboard_state["last_scan_time"] = time.time()
            total = len(signals) + len(copy_sigs) + len(tech_sigs)
            pos_count = len(position_manager.positions)
            add_log(f"[自动] 扫描完成: {total} 个信号 | 当前持仓: {pos_count} 个")

            # 每10轮扫描执行一次策略优化
            if scan_count % 10 == 0:
                try:
                    report = position_manager.optimize_strategy()
                    if report["optimized"]:
                        for adj in report["adjustments"]:
                            add_log(f"[优化] {adj['param']}: {adj['old']}→{adj['new']} | {adj['reason']}")
                    else:
                        add_log(f"[优化] 第{scan_count}轮检查: 暂无需调整")
                except Exception as oe:
                    add_log(f"[优化] 错误: {oe}")
        except Exception as e:
            add_log(f"[自动] 扫描错误: {e}")

        time.sleep(SCAN_INTERVALS.get("signal", 60))


def auto_price_loop():
    """后台自动刷新价格 + 执行止盈止损"""
    time.sleep(10)  # 等Flask启动
    while True:
        try:
            if position_manager.positions:
                # 用executor的monitor_positions, 它会自动查价+执行止盈止损
                executor.monitor_positions()
                # 记录盈亏快照
                positions = position_manager.positions
                if positions:
                    pnls = [p.pnl_percent for p in positions.values()]
                    snapshot = {
                        "time": datetime.now().strftime("%H:%M"),
                        "timestamp": time.time(),
                        "avg_pnl": round(sum(pnls) / len(pnls), 2),
                        "total_pnl": round(sum(pnls), 2),
                        "count": len(pnls),
                        "winning": sum(1 for p in pnls if p > 0),
                        "losing": sum(1 for p in pnls if p < 0),
                    }
                    dashboard_state["pnl_history"].append(snapshot)
                    # 最多保留 500 个点（约4小时 @30s间隔）
                    if len(dashboard_state["pnl_history"]) > 500:
                        dashboard_state["pnl_history"] = dashboard_state["pnl_history"][-500:]
                add_log(f"[自动] 持仓监控: {len(position_manager.positions)} 个持仓")
        except Exception as e:
            add_log(f"[自动] 价格刷新错误: {e}")

        time.sleep(SCAN_INTERVALS.get("monitor", 30))


# ==================== 启动 ====================
if __name__ == "__main__":
    print(f"""
{'='*60}
  Meme币交易面板 v1.0
  模式: {'模拟盘 (DRY RUN)' if DRY_RUN else '实盘 (LIVE)'}
  地址: http://localhost:5000
  自动扫描: 每{SCAN_INTERVALS.get('signal', 60)}秒
  自动刷新价格: 每{SCAN_INTERVALS.get('monitor', 30)}秒
{'='*60}
""")
    # 启动后台线程
    threading.Thread(target=auto_scan_loop, daemon=True, name="AutoScan").start()
    threading.Thread(target=auto_price_loop, daemon=True, name="AutoPrice").start()

    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
