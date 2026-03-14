"""
Solana 链交互模块
使用 Jupiter API 执行代币交易
"""
import httpx
import base64
from typing import Optional
from chains.base import ChainBase, TradeResult
from utils.logger import log
from config import CHAINS, DRY_RUN

# Solana 常量
WSOL_ADDRESS = "So11111111111111111111111111111111111111112"
JUPITER_QUOTE_API = "https://quote-api.jup.ag/v6/quote"
JUPITER_SWAP_API = "https://quote-api.jup.ag/v6/swap"
LAMPORTS_PER_SOL = 1_000_000_000


class SolanaChain(ChainBase):
    """Solana 链交互 (通过 Jupiter DEX)"""

    def __init__(self):
        self.config = CHAINS["sol"]
        self.rpc_url = self.config["rpc_url"]
        self.private_key = self.config["private_key"]
        self.client = httpx.Client(timeout=30)

        # 检查私钥配置
        if not self.private_key:
            log.warning("[SOL] 未配置私钥，只能查询不能交易")

    def _rpc_call(self, method: str, params: list) -> Optional[dict]:
        """RPC 调用"""
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params,
        }
        try:
            resp = self.client.post(self.rpc_url, json=payload)
            data = resp.json()
            if "error" in data:
                log.error(f"[SOL] RPC 错误: {data['error']}")
                return None
            return data.get("result")
        except Exception as e:
            log.error(f"[SOL] RPC 调用失败: {e}")
            return None

    def get_wallet_address(self) -> str:
        """从私钥获取钱包地址"""
        if not self.private_key:
            return ""
        try:
            from solders.keypair import Keypair
            kp = Keypair.from_base58_string(self.private_key)
            return str(kp.pubkey())
        except ImportError:
            log.warning("[SOL] 需要安装 solders: pip install solders")
            return ""
        except Exception as e:
            log.error(f"[SOL] 解析私钥失败: {e}")
            return ""

    def get_balance(self) -> float:
        """获取 SOL 余额"""
        address = self.get_wallet_address()
        if not address:
            return 0.0

        result = self._rpc_call("getBalance", [address])
        if result:
            return result.get("value", 0) / LAMPORTS_PER_SOL
        return 0.0

    def get_token_balance(self, token_address: str) -> float:
        """获取 SPL 代币余额"""
        address = self.get_wallet_address()
        if not address:
            return 0.0

        result = self._rpc_call(
            "getTokenAccountsByOwner",
            [
                address,
                {"mint": token_address},
                {"encoding": "jsonParsed"},
            ],
        )
        if result and result.get("value"):
            for account in result["value"]:
                info = account["account"]["data"]["parsed"]["info"]
                return float(info["tokenAmount"]["uiAmount"] or 0)
        return 0.0

    def buy(
        self,
        token_address: str,
        amount: float,
        slippage: float = 15,
    ) -> TradeResult:
        """通过 Jupiter 买入代币"""
        if DRY_RUN:
            log.info(f"[SOL][DRY RUN] 模拟买入 {token_address} 花费 {amount} SOL")
            return TradeResult(
                success=True,
                chain="sol",
                action="buy",
                token_address=token_address,
                amount_in=amount,
                tx_hash="DRY_RUN_TX",
            )

        if not self.private_key:
            return TradeResult(success=False, error="未配置私钥")

        try:
            amount_lamports = int(amount * LAMPORTS_PER_SOL)
            slippage_bps = int(slippage * 100)

            # 1. 获取报价
            quote_resp = self.client.get(
                JUPITER_QUOTE_API,
                params={
                    "inputMint": WSOL_ADDRESS,
                    "outputMint": token_address,
                    "amount": str(amount_lamports),
                    "slippageBps": slippage_bps,
                },
            )
            quote = quote_resp.json()

            if "error" in quote:
                return TradeResult(success=False, error=f"报价失败: {quote['error']}")

            out_amount = int(quote.get("outAmount", 0))
            log.info(f"[SOL] 报价: {amount} SOL -> {out_amount} tokens")

            # 2. 构建交易
            wallet_address = self.get_wallet_address()
            swap_resp = self.client.post(
                JUPITER_SWAP_API,
                json={
                    "quoteResponse": quote,
                    "userPublicKey": wallet_address,
                    "wrapAndUnwrapSol": True,
                },
            )
            swap_data = swap_resp.json()

            if "error" in swap_data:
                return TradeResult(success=False, error=f"交易构建失败: {swap_data['error']}")

            # 3. 签名并发送交易
            tx_data = swap_data.get("swapTransaction", "")
            tx_hash = self._sign_and_send(tx_data)

            if tx_hash:
                log.info(f"[SOL] 买入成功! TX: {tx_hash}")
                return TradeResult(
                    success=True,
                    tx_hash=tx_hash,
                    chain="sol",
                    action="buy",
                    token_address=token_address,
                    amount_in=amount,
                    amount_out=out_amount,
                )
            else:
                return TradeResult(success=False, error="交易发送失败")

        except Exception as e:
            log.error(f"[SOL] 买入异常: {e}")
            return TradeResult(success=False, error=str(e))

    def sell(
        self,
        token_address: str,
        percent: float = 100,
        slippage: float = 15,
    ) -> TradeResult:
        """通过 Jupiter 卖出代币"""
        if DRY_RUN:
            log.info(f"[SOL][DRY RUN] 模拟卖出 {token_address} {percent}%")
            return TradeResult(
                success=True,
                chain="sol",
                action="sell",
                token_address=token_address,
                tx_hash="DRY_RUN_TX",
            )

        if not self.private_key:
            return TradeResult(success=False, error="未配置私钥")

        try:
            # 获取代币余额
            balance = self.get_token_balance(token_address)
            if balance <= 0:
                return TradeResult(success=False, error="代币余额为0")

            sell_amount = int(balance * percent / 100)

            # 获取代币精度
            # 默认使用 6 位精度（大多数 SPL token）
            amount_raw = int(sell_amount * 1_000_000)

            slippage_bps = int(slippage * 100)

            # 1. 报价
            quote_resp = self.client.get(
                JUPITER_QUOTE_API,
                params={
                    "inputMint": token_address,
                    "outputMint": WSOL_ADDRESS,
                    "amount": str(amount_raw),
                    "slippageBps": slippage_bps,
                },
            )
            quote = quote_resp.json()

            if "error" in quote:
                return TradeResult(success=False, error=f"报价失败: {quote['error']}")

            # 2. 构建交易
            wallet_address = self.get_wallet_address()
            swap_resp = self.client.post(
                JUPITER_SWAP_API,
                json={
                    "quoteResponse": quote,
                    "userPublicKey": wallet_address,
                    "wrapAndUnwrapSol": True,
                },
            )
            swap_data = swap_resp.json()

            if "error" in swap_data:
                return TradeResult(success=False, error=f"交易构建失败: {swap_data['error']}")

            # 3. 签名并发送
            tx_data = swap_data.get("swapTransaction", "")
            tx_hash = self._sign_and_send(tx_data)

            if tx_hash:
                log.info(f"[SOL] 卖出成功! TX: {tx_hash}")
                return TradeResult(
                    success=True,
                    tx_hash=tx_hash,
                    chain="sol",
                    action="sell",
                    token_address=token_address,
                    amount_in=sell_amount,
                )
            else:
                return TradeResult(success=False, error="交易发送失败")

        except Exception as e:
            log.error(f"[SOL] 卖出异常: {e}")
            return TradeResult(success=False, error=str(e))

    def get_token_price(self, token_address: str) -> float:
        """通过 Jupiter 获取代币价格"""
        try:
            resp = self.client.get(
                f"https://price.jup.ag/v6/price",
                params={"ids": token_address},
            )
            data = resp.json()
            price_data = data.get("data", {}).get(token_address, {})
            return float(price_data.get("price", 0))
        except Exception:
            return 0.0

    def _sign_and_send(self, tx_base64: str) -> Optional[str]:
        """签名并发送交易"""
        try:
            from solders.keypair import Keypair
            from solders.transaction import VersionedTransaction

            kp = Keypair.from_base58_string(self.private_key)
            tx_bytes = base64.b64decode(tx_base64)
            tx = VersionedTransaction.from_bytes(tx_bytes)

            # 签名
            tx.sign([kp], tx.message.recent_blockhash)

            # 发送
            signed_bytes = bytes(tx)
            encoded = base64.b64encode(signed_bytes).decode("utf-8")

            result = self._rpc_call(
                "sendTransaction",
                [encoded, {"encoding": "base64", "skipPreflight": False}],
            )
            return result

        except ImportError:
            log.error("[SOL] 需要安装 solders: pip install solders")
            return None
        except Exception as e:
            log.error(f"[SOL] 签名/发送失败: {e}")
            return None

    def close(self):
        self.client.close()
