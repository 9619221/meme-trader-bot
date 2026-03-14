"""
Meme币自动交易系统 - 配置管理 v2.0
基于炒币大师方法论优化:
- 买卖税0%硬标准
- Top10 < 20%
- 四阶段差异化筛选
- 阶梯止盈 + 移动止损
- 3%仓位管理
"""
import os
from dotenv import load_dotenv

load_dotenv()

# ==================== GMGN API ====================
GMGN_BASE_URL = "https://gmgn.ai"
GMGN_API_KEY = os.getenv("GMGN_API_KEY", "")

# GMGN API 端点
GMGN_ENDPOINTS = {
    # 热门代币排行
    "trending": "/defi/quotation/v1/rank/{chain}/swaps/{period}",
    # 代币详情
    "token_info": "/defi/quotation/v1/tokens/top_buyers/{chain}/{address}",
    # 新交易对
    "new_pairs": "/defi/quotation/v1/pairs/{chain}/new_pairs",
    # 聪明钱活动
    "smart_money": "/defi/quotation/v1/rank/{chain}/wallets/{period}",
    # 代币安全信息
    "token_security": "/defi/quotation/v1/tokens/security/{chain}/{address}",
}

# 请求头
GMGN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://gmgn.ai/",
    "Origin": "https://gmgn.ai",
}

# ==================== 链配置 ====================
CHAINS = {
    "sol": {
        "name": "Solana",
        "rpc_url": os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        "private_key": os.getenv("SOLANA_PRIVATE_KEY", ""),
        "dex": "Jupiter",
        "native_token": "SOL",
    },
    "bsc": {
        "name": "BSC",
        "rpc_url": os.getenv("BSC_RPC_URL", "https://bsc-dataseed1.binance.org"),
        "private_key": os.getenv("BSC_PRIVATE_KEY", ""),
        "dex": "PancakeSwap",
        "native_token": "BNB",
        "router_address": "0x10ED43C718714eb63d5aA57B78B54704E256024E",  # PancakeSwap V2
        "factory_address": "0xcA143Ce32Fe78f1f7019d7d551a6402fC5350c73",
        "wbnb_address": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",
    },
}

# ==================== 交易参数 ====================
TRADE_CONFIG = {
    # 通用
    "slippage": 15,  # 滑点 15% (普通), 热门新币可达 30-50%
    "slippage_hot": 30,  # 热门代币滑点
    "gas_priority": "high",  # gas优先级: low/medium/high
    "max_retries": 3,
    "anti_mev": True,  # 防夹模式 (必须开启)

    # 仓位管理 — 单币仓位 < 3% 总资金
    "max_position_sol": 1.0,  # 单笔最大 SOL (从2.0降至1.0, 更保守)
    "max_position_bnb": 0.3,  # 单笔最大 BNB
    "max_daily_trades": 9999,  # 无限制
    "max_open_positions": 9999,  # 无限制
    "max_daily_loss_percent": 9999,  # 无限制

    # 阶梯止盈 (基于交易策略手册: 见红就跑)
    "take_profit_stages": [
        {"gain_pct": 30, "sell_pct": 30},   # 涨30% 卖30%
        {"gain_pct": 50, "sell_pct": 30},   # 涨50% 再卖30%
        {"gain_pct": 100, "sell_pct": 30},  # 翻倍 卖30% (翻倍出本)
        {"gain_pct": 200, "sell_pct": 100},  # 3x 清仓剩余
    ],

    # 止损
    "stop_loss_percent": -30,  # -30% 硬止损 (资料一致标准)
    "trailing_stop_percent": 15,  # 移动止损 15% (从高点回落)
    "trailing_stop_activate": 50,  # 涨50%后激活移动止损

    # 时间止损 — 持仓超72小时无3x收益则退出
    "max_hold_hours": 72,
    "min_profit_for_hold": 200,  # 72h内至少3x(200%盈利)否则退出

    # DEV联动 — 开发者卖出触发
    "dev_sell_trigger_pct": 10,  # DEV卖出>10%触发
    "dev_sell_action_pct": 30,  # 触发后自动卖出30%仓位

    # 交易手续费 — 基于GMGN真实费率
    # GMGN平台: 1%手续费/笔 (买卖都收)
    # Pump.Fun平台: 额外1% (新币可能经过pump)
    # 链上Gas+Priority: SOL约0.006, BNB约0.001
    "buy_fee_pct": 1.0,    # GMGN买入手续费 1%
    "sell_fee_pct": 1.0,   # GMGN卖出手续费 1%
    "pump_fee_pct": 1.0,   # Pump.Fun等发射平台额外手续费 1% (仅新币)
    "gas_fee_sol": 0.006,  # SOL链Gas+Priority+Tip (建议0.006+)
    "gas_fee_bnb": 0.001,  # BSC链Gas费
}

# ==================== 筛选标准 v2.0 ====================
# 基于炒币大师选币检查清单 + 风险警示清单 + GMGN指南
FILTER_STANDARDS = {
    # ---- 新币狙击 (内盘 → 外盘一段) ----
    "sniper": {
        "mc_min": 20000,   # $20K (GMGN指南: 新创建MC>20K过滤垃圾)
        "mc_max": 500000,  # $500K
        "liquidity_min": 5000,   # $5K (新币流动性较低)
        "holders_min": 50,
        "top10_max": 25,   # 新币Top10稍宽松
        "age_max_minutes": 60,
        "tax_zero_required": True,  # 买卖税必须=0%
        "not_honeypot": True,
        "min_swaps": 30,   # 最少30笔交易
        "pass_score": 70,  # 新币降低通过线到70
    },

    # ---- 趋势交易 (外盘二段) ----
    "trending": {
        "mc_min": 50000,    # $50K (选币清单: MC 50K-500K)
        "mc_max": 5000000,  # $5M (放宽到5M, 覆盖价值回归)
        "liquidity_min": 50000,  # $50K (选币清单标准)
        "holders_min": 500,
        "top10_max": 20,   # Top10 < 20% (选币清单标准)
        "volume_24h_min": 100000,  # $100K (降低门槛)
        "tax_zero_required": True,
        "not_honeypot": True,
        "pass_score": 80,  # 标准通过线
    },

    # ---- 跟单交易 (跟聪明钱) ----
    "copy_trade": {
        "mc_min": 20000,    # $20K (聪明钱可能买入早期)
        "mc_max": 50000000, # $50M
        "liquidity_min": 10000,  # $10K
        "top10_max": 30,   # 跟单稍宽松
        "tax_zero_required": True,
        "not_honeypot": True,
        "min_wallet_winrate": 0.5,   # 跟单钱包胜率 > 50%
        "min_wallet_pnl": 10000,     # 跟单钱包PNL > $10K
        "min_sm_consensus": 2,        # 至少2个聪明钱买入
        "pass_score": 70,  # 有聪明钱背书，降低通过线
    },

    # ---- 信号策略 (技术指标) ----
    "signal": {
        "mc_min": 100000,   # $100K
        "mc_max": 10000000, # $10M
        "liquidity_min": 50000,
        "holders_min": 300,
        "top10_max": 20,
        "volume_24h_min": 200000,
        "tax_zero_required": True,
        "not_honeypot": True,
        "pass_score": 80,
    },
}

# ==================== 监控钱包 (聪明钱/鲸鱼) ====================
WATCH_WALLETS = {
    "sol": [
        # 添加你要监控的Solana钱包地址
        # {"address": "xxx", "name": "SmartMoney1", "type": "smart_money"},
        # 建议: 在GMGN Signal广场找7天PNL前列的地址
    ],
    "bsc": [
        # 添加你要监控的BSC钱包地址
        # {"address": "0xxx", "name": "Whale1", "type": "whale"},
    ],
}

# ==================== Telegram 通知 ====================
TELEGRAM_CONFIG = {
    "bot_token": os.getenv("TELEGRAM_BOT_TOKEN", ""),
    "chat_id": os.getenv("TELEGRAM_CHAT_ID", ""),
    "enabled": bool(os.getenv("TELEGRAM_BOT_TOKEN")),
}

# ==================== 扫描间隔 ====================
SCAN_INTERVALS = {
    "sniper": 10,  # 狙击模式 10秒
    "trending": 60,  # 趋势模式 60秒
    "copy_trade": 15,  # 跟单模式 15秒
    "signal": 30,  # 信号模式 30秒
    "monitor": 10,  # 持仓监控 10秒 (价格更及时)
}

# ==================== 数据库 ====================
DB_FILE = os.path.join(os.path.dirname(__file__), "meme_trader.db")

# ==================== 日志 ====================
LOG_FILE = os.path.join(os.path.dirname(__file__), "meme_trader.log")
LOG_LEVEL = "INFO"

# ==================== MEV 防护 ====================
MEV_CONFIG = {
    "enabled": True,
    "jito_tip_lamports": 10000,     # Jito tip 金额 (lamports)
    "jito_endpoint": "https://mainnet.block-engine.jito.wtf/api/v1/bundles",
    "max_priority_fee": 0.005,      # 最大优先费 SOL
    "use_private_tx": True,         # 使用私有交易
}

# ==================== 分批建仓 ====================
DCA_CONFIG = {
    "enabled": True,
    "batches": 3,          # 分3批买入
    "interval_seconds": 5, # 每批间隔5秒
    "batch_ratios": [0.5, 0.3, 0.2],  # 50% + 30% + 20%
}

# ==================== DRY RUN 模式 ====================
# True = 模拟交易，不实际下单
DRY_RUN = True
