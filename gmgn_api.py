"""
GMGN API 数据获取模块
支持获取热门代币、新交易对、代币详情、聪明钱活动
使用 curl_cffi 绕过 Cloudflare 保护
"""
import time
import json as json_lib
from typing import Optional, List, Dict, Any
from dataclasses import dataclass, field
from config import GMGN_BASE_URL, GMGN_HEADERS, GMGN_ENDPOINTS
from utils.logger import log

try:
    from curl_cffi import requests as cf_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False
    import httpx


@dataclass
class TokenInfo:
    """代币信息数据模型"""
    address: str
    chain: str
    name: str = ""
    symbol: str = ""
    price: float = 0
    market_cap: float = 0
    liquidity: float = 0
    volume_24h: float = 0
    holder_count: int = 0
    top10_percent: float = 0

    # 价格变化
    change_1m: float = 0
    change_5m: float = 0
    change_1h: float = 0
    change_24h: float = 0

    # 交易统计
    swaps: int = 0
    buys: int = 0
    sells: int = 0
    buy_volume: float = 0
    sell_volume: float = 0

    # 聪明钱/KOL
    smart_buy_24h: int = 0  # 聪明钱买入 (smart_degen_count)
    smart_sell_24h: int = 0
    renowned_count: int = 0  # KOL/知名钱包持有数
    sniper_count: int = 0  # 狙击手数量
    bluechip_pct: float = 0  # 蓝筹持有者占比

    # 安全
    buy_tax: float = 0
    sell_tax: float = 0
    is_honeypot: bool = False
    is_renounced: bool = False  # Mint权限已弃权
    is_freeze_renounced: bool = False  # 冻结权限已弃权
    burn_status: str = ""  # 池子burn状态

    # 筹码分析 (GMGN实际提供的关键字段)
    bundler_rate: float = 0  # 捆绑交易比例 (0-1)
    rat_trader_rate: float = 0  # 老鼠仓比例 (0-1)
    entrapment_ratio: float = 0  # 钓鱼钱包比例 (0-1)
    rug_ratio: float = 0  # Rug风险比例
    is_wash_trading: bool = False  # 刷量检测
    image_dup: int = 0  # 图标重复 (0=原创)
    creator_close: bool = False  # 创建者已清仓
    creator_token_status: str = ""  # 创建者持仓状态

    # 时间
    open_timestamp: int = 0
    age_minutes: float = 0

    # 社交
    twitter: str = ""
    telegram: str = ""
    website: str = ""

    # 热度指标
    hot_level: int = 0  # GMGN热度等级 (0-5)
    has_logo: bool = False  # 有自定义图标
    launchpad: str = ""  # 发射平台
    cto_flag: int = 0  # CTO标记
    creator_token_count: int = 0  # 创建者历史发币数

    # 评分
    score: float = 0
    risk_level: str = "HIGH"
    issues: List[str] = field(default_factory=list)

    @property
    def social_count(self) -> int:
        """社交媒体数量"""
        return sum(1 for x in [self.twitter, self.telegram, self.website] if x)

    @property
    def bundler_percent(self) -> float:
        """捆绑比例百分比"""
        return self.bundler_rate * 100

    @property
    def rat_trader_percent(self) -> float:
        """老鼠仓百分比"""
        return self.rat_trader_rate * 100

    @property
    def entrapment_percent(self) -> float:
        """钓鱼钱包百分比"""
        return self.entrapment_ratio * 100

    @property
    def gmgn_url(self) -> str:
        return f"https://gmgn.ai/{self.chain}/token/{self.address}"


class GmgnAPI:
    """GMGN API 客户端"""

    def __init__(self, proxy: str = None):
        self.base_url = GMGN_BASE_URL
        self.headers = GMGN_HEADERS.copy()
        self._last_request_time = 0
        self._min_interval = 0.5  # 最小请求间隔 500ms
        self.proxy = proxy
        self.use_curl_cffi = HAS_CURL_CFFI

        if self.use_curl_cffi:
            # 使用 curl_cffi 模拟浏览器指纹绕过 Cloudflare
            self.session = cf_requests.Session(impersonate="chrome131")
            if proxy:
                self.session.proxies = {"https": proxy, "http": proxy}
            log.info("使用 curl_cffi (Chrome 模拟) 绕过 Cloudflare")
        else:
            transport = httpx.HTTPTransport(retries=3)
            self.client = httpx.Client(
                headers=self.headers,
                timeout=30,
                transport=transport,
                follow_redirects=True,
                proxy=proxy,
            )
            log.warning("curl_cffi 未安装，使用 httpx (可能被 Cloudflare 拦截)")

    def _rate_limit(self):
        """速率限制"""
        elapsed = time.time() - self._last_request_time
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_time = time.time()

    def _request(self, endpoint: str, params: Dict = None) -> Optional[Dict]:
        """发送 API 请求"""
        self._rate_limit()
        url = f"{self.base_url}{endpoint}"

        try:
            if self.use_curl_cffi:
                resp = self.session.get(
                    url, params=params, headers=self.headers, timeout=30
                )
            else:
                resp = self.client.get(url, params=params)

            if resp.status_code == 200:
                data = resp.json()
                if data.get("code") == 0:
                    return data.get("data", {})
                else:
                    log.warning(f"API 返回错误: {data.get('msg', 'unknown')}")
            elif resp.status_code == 403:
                log.error("API 被 Cloudflare 拦截，尝试: pip install curl_cffi")
            else:
                log.warning(f"API 请求失败: HTTP {resp.status_code}")
        except Exception as e:
            log.error(f"API 请求异常: {e}")

        return None

    # ==================== 热门代币 ====================
    def get_trending(
        self,
        chain: str = "sol",
        period: str = "1h",
        orderby: str = "swaps",
        direction: str = "desc",
        filters: List[str] = None,
        limit: int = 50,
    ) -> List[TokenInfo]:
        """
        获取热门代币排行

        Args:
            chain: sol / bsc / eth / base
            period: 1m / 5m / 1h / 6h / 24h
            orderby: swaps / volume / marketcap / holder_count / smartmoney / liquidity
            direction: asc / desc
            filters: not_honeypot / verified / renounced
            limit: 返回数量
        """
        endpoint = GMGN_ENDPOINTS["trending"].format(chain=chain, period=period)
        params = {
            "orderby": orderby,
            "direction": direction,
            "limit": limit,
        }
        if filters:
            params["filters[]"] = filters

        data = self._request(endpoint, params)
        if not data:
            return []

        tokens = []
        for item in data.get("rank", []):
            token = self._parse_token(item, chain)
            tokens.append(token)

        log.info(f"获取 {chain.upper()} 热门代币 {len(tokens)} 个 (排序: {orderby}, 周期: {period})")
        return tokens

    # ==================== 新交易对 ====================
    def get_new_pairs(self, chain: str = "sol", limit: int = 50) -> List[TokenInfo]:
        """获取新创建的交易对"""
        endpoint = GMGN_ENDPOINTS["new_pairs"].format(chain=chain)
        params = {"limit": limit}

        data = self._request(endpoint, params)
        if not data:
            return []

        tokens = []
        for item in data.get("pairs", data.get("rank", [])):
            # new_pairs API 返回的代币信息嵌套在 base_token_info 里
            token_data = item.get("base_token_info", item)
            # 合并 pair 级别的字段 (如 open_timestamp, initial_liquidity)
            if "base_token_info" in item:
                token_data["open_timestamp"] = item.get("open_timestamp")
                token_data["initial_liquidity"] = item.get("initial_liquidity")
                token_data["quote_reserve"] = item.get("quote_reserve")
                token_data["launchpad_platform"] = item.get("launchpad_platform")
            token = self._parse_token(token_data, chain)
            tokens.append(token)

        log.info(f"获取 {chain.upper()} 新交易对 {len(tokens)} 个")
        return tokens

    # ==================== 代币详情 ====================
    def get_token_info(self, chain: str, address: str) -> Optional[TokenInfo]:
        """获取单个代币详细信息 (合并 token_info + token_stat)"""
        # 基本信息
        info = self._request(f"/api/v1/token_info/{chain}/{address}")
        if not info:
            return None

        # 补充统计数据 (top10, bundler, rat_trader 等)
        stat = self._request(f"/api/v1/token_stat/{chain}/{address}")
        if stat:
            info.update(stat)

        return self._parse_token(info, chain)

    def get_token_prices(self, chain: str, addresses: List[str]) -> Dict[str, float]:
        """
        批量获取代币价格
        先尝试从 trending 批量获取，未覆盖的用单币查价补充
        返回 {address: price}
        """
        prices = {}
        addr_set = set(addresses)

        # 第一步: 从热门排行批量获取 (效率高)
        try:
            tokens = self.get_trending(
                chain=chain, period="1h", orderby="swaps",
                direction="desc", limit=50
            )
            for t in tokens:
                if t.address in addr_set and t.price > 0:
                    prices[t.address] = t.price
        except Exception as e:
            log.warning(f"热门排行查价失败: {e}")

        # 第二步: 未找到的代币逐个查价 (用 token_info API)
        missing = [addr for addr in addresses if addr not in prices]
        if missing:
            log.info(f"热门排行未覆盖 {len(missing)} 个代币，逐个查价...")
            for addr in missing:
                try:
                    token = self.get_token_info(chain, addr)
                    if token and token.price > 0:
                        prices[addr] = token.price
                except Exception as e:
                    log.warning(f"单币查价失败 {addr[:8]}...: {e}")

        return prices

    # ==================== 代币安全信息 ====================
    def get_token_security(self, chain: str, address: str) -> Optional[Dict]:
        """获取代币安全检查信息"""
        endpoint = f"/defi/quotation/v1/tokens/security/{chain}/{address}"
        return self._request(endpoint)

    # ==================== 聪明钱 ====================
    def get_smart_money_activity(
        self, chain: str = "sol", period: str = "24h"
    ) -> List[Dict]:
        """获取聪明钱交易活动"""
        endpoint = GMGN_ENDPOINTS["smart_money"].format(chain=chain, period=period)
        data = self._request(endpoint)
        if not data:
            return []

        wallets = data.get("rank", [])
        log.info(f"获取 {chain.upper()} 聪明钱活动 {len(wallets)} 个钱包")
        return wallets

    # ==================== 钱包持仓 ====================
    def get_wallet_holdings(self, chain: str, wallet_address: str) -> List[Dict]:
        """获取指定钱包的持仓"""
        endpoint = f"/defi/quotation/v1/wallet/{chain}/holdings/{wallet_address}"
        data = self._request(endpoint)
        if not data:
            return []
        return data.get("holdings", [])

    # ==================== 钱包交易历史 ====================
    def get_wallet_trades(self, chain: str, wallet_address: str) -> List[Dict]:
        """获取钱包最近交易"""
        endpoint = f"/defi/quotation/v1/wallet/{chain}/activities/{wallet_address}"
        data = self._request(endpoint)
        if not data:
            return []
        return data.get("activities", [])

    # ==================== 解析工具 ====================
    def _parse_token(self, item: Dict, chain: str) -> TokenInfo:
        """解析 API 返回的代币数据 — 匹配GMGN真实字段名"""
        now = int(time.time())
        open_ts = item.get("open_timestamp", item.get("creation_timestamp", 0))
        age_minutes = (now - open_ts) / 60 if open_ts else 0

        # 价格变化: GMGN用 price_change_percent1m/5m/1h 或 嵌套dict
        pcp = item.get("price_change_percent", 0)
        if isinstance(pcp, dict):
            change_1m = _safe_float(pcp.get("m1"))
            change_5m = _safe_float(pcp.get("m5"))
            change_1h = _safe_float(pcp.get("h1"))
            change_24h = _safe_float(pcp.get("h24"))
        else:
            change_1m = _safe_float(item.get("price_change_percent1m", 0))
            change_5m = _safe_float(item.get("price_change_percent5m", 0))
            change_1h = _safe_float(item.get("price_change_percent1h", pcp))
            change_24h = _safe_float(item.get("price_change_percent24h", 0))

        # Twitter: GMGN用 twitter_username 字段
        twitter = item.get("twitter_username", item.get("twitter", ""))
        telegram = item.get("telegram", "")
        website = item.get("website", "")

        # Mint弃权: GMGN用 renounced_mint
        is_renounced = bool(
            item.get("renounced_mint")
            or item.get("renounced")
            or item.get("is_open_source")
        )

        return TokenInfo(
            address=item.get("address", item.get("id", "")),
            chain=chain,
            name=item.get("name", ""),
            symbol=item.get("symbol", ""),
            price=_safe_float(item.get("price")),
            market_cap=_safe_float(item.get("market_cap", item.get("marketcap"))),
            liquidity=_safe_float(item.get("liquidity")),
            volume_24h=_safe_float(item.get("volume", item.get("volume_24h"))),
            holder_count=_safe_int(item.get("holder_count", item.get("holders"))),
            top10_percent=_to_percent(
                item.get("top_10_holder_rate", item.get("top10_percent"))
            ),
            # 价格变化
            change_1m=change_1m,
            change_5m=change_5m,
            change_1h=change_1h,
            change_24h=change_24h,
            # 交易统计
            swaps=_safe_int(item.get("swaps")),
            buys=_safe_int(item.get("buys")),
            sells=_safe_int(item.get("sells")),
            buy_volume=_safe_float(item.get("buy_volume_usd", item.get("buy_volume"))),
            sell_volume=_safe_float(item.get("sell_volume_usd", item.get("sell_volume"))),
            # 聪明钱/KOL
            smart_buy_24h=_safe_int(
                item.get("smart_degen_count", item.get("smart_buy_24h"))
            ),
            smart_sell_24h=_safe_int(item.get("smart_sell_24h", 0)),
            renowned_count=_safe_int(item.get("renowned_count")),
            sniper_count=_safe_int(item.get("sniper_count")),
            bluechip_pct=_safe_float(item.get("bluechip_owner_percentage")),
            # 安全
            buy_tax=_safe_float(item.get("buy_tax")),
            sell_tax=_safe_float(item.get("sell_tax")),
            is_honeypot=bool(item.get("is_honeypot")),
            is_renounced=is_renounced,
            is_freeze_renounced=bool(item.get("renounced_freeze_account")),
            burn_status=item.get("burn_status", ""),
            # 筹码分析
            bundler_rate=_safe_float(item.get("bundler_rate")),
            rat_trader_rate=_safe_float(item.get("rat_trader_amount_rate")),
            entrapment_ratio=_safe_float(item.get("entrapment_ratio")),
            rug_ratio=_safe_float(item.get("rug_ratio")),
            is_wash_trading=bool(item.get("is_wash_trading")),
            image_dup=_safe_int(item.get("image_dup")),
            creator_close=bool(item.get("creator_close")),
            creator_token_status=item.get("creator_token_status", ""),
            # 时间
            open_timestamp=open_ts,
            age_minutes=age_minutes,
            # 社交
            twitter=twitter,
            telegram=telegram,
            website=website,
            # 热度
            hot_level=_safe_int(item.get("hot_level")),
            has_logo=bool(item.get("logo", item.get("image_uri", ""))),
            launchpad=item.get("launchpad", ""),
            cto_flag=_safe_int(item.get("cto_flag")),
            creator_token_count=_safe_int(
                item.get("twitter_create_token_count", item.get("creator_token_count"))
            ),
        )

    def close(self):
        if self.use_curl_cffi:
            self.session.close()
        else:
            self.client.close()


def _safe_float(value) -> float:
    """安全转换为 float"""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def _to_percent(value) -> float:
    """将小数比例转为百分比 (0.153 -> 15.3%)"""
    v = _safe_float(value)
    # 如果值 <= 1，认为是小数格式，转为百分比
    if 0 < v <= 1:
        return v * 100
    return v


def _safe_int(value) -> int:
    """安全转换为 int"""
    if value is None:
        return 0
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


# ==================== 便捷函数 ====================
def scan_trending(chain: str = "sol", period: str = "1h", top: int = 20) -> List[TokenInfo]:
    """快速扫描热门代币"""
    api = GmgnAPI()
    try:
        tokens = api.get_trending(
            chain=chain,
            period=period,
            orderby="swaps",
            filters=["not_honeypot"],
            limit=top,
        )
        return tokens
    finally:
        api.close()


def get_token_detail(chain: str, address: str) -> Optional[TokenInfo]:
    """获取代币详情"""
    api = GmgnAPI()
    try:
        return api.get_token_info(chain, address)
    finally:
        api.close()


if __name__ == "__main__":
    # 测试: 获取 Solana 热门代币
    print("=" * 70)
    print("GMGN API 测试 - 获取热门代币")
    print("=" * 70)

    api = GmgnAPI()

    # 测试 Solana 热门
    print("\n--- Solana 1h 热门代币 (按交易次数排序) ---")
    tokens = api.get_trending("sol", "1h", orderby="swaps", limit=10)
    for i, t in enumerate(tokens[:10], 1):
        print(
            f"{i}. {t.symbol:12s} | MC: ${t.market_cap:>12,.0f} | "
            f"Vol: ${t.volume_24h:>12,.0f} | Holders: {t.holder_count:>6} | "
            f"Top10: {t.top10_percent:5.1f}% | Swaps: {t.swaps}"
        )
        print(f"   {t.gmgn_url}")

    # 测试 BSC 热门
    print("\n--- BSC 1h 热门代币 ---")
    tokens = api.get_trending("bsc", "1h", orderby="swaps", limit=10)
    for i, t in enumerate(tokens[:10], 1):
        print(
            f"{i}. {t.symbol:12s} | MC: ${t.market_cap:>12,.0f} | "
            f"Vol: ${t.volume_24h:>12,.0f} | Holders: {t.holder_count:>6}"
        )

    # 测试新交易对
    print("\n--- Solana 新交易对 ---")
    new_tokens = api.get_new_pairs("sol", limit=5)
    for i, t in enumerate(new_tokens[:5], 1):
        print(
            f"{i}. {t.symbol:12s} | MC: ${t.market_cap:>12,.0f} | "
            f"Age: {t.age_minutes:.0f}min | Holders: {t.holder_count}"
        )

    api.close()
    print("\n测试完成!")
