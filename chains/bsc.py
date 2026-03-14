"""
BSC 链交互模块
使用 PancakeSwap Router 执行代币交易
"""
from typing import Optional
from chains.base import ChainBase, TradeResult
from utils.logger import log
from config import CHAINS, DRY_RUN

# PancakeSwap Router V2 ABI (简化版 - 只含交易相关函数)
ROUTER_ABI = [
    {
        "inputs": [
            {"name": "amountOutMin", "type": "uint256"},
            {"name": "path", "type": "address[]"},
            {"name": "to", "type": "address"},
            {"name": "deadline", "type": "uint256"},
        ],
        "name": "swapExactETHForTokensSupportingFeeOnTransferTokens",
        "outputs": [],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {"name": "amountIn", "type": "uint256"},
            {"name": "amountOutMin", "type": "uint256"},
            {"name": "path", "type": "address[]"},
            {"name": "to", "type": "address"},
            {"name": "deadline", "type": "uint256"},
        ],
        "name": "swapExactTokensForETHSupportingFeeOnTransferTokens",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"name": "amountIn", "type": "uint256"},
            {"name": "path", "type": "address[]"},
        ],
        "name": "getAmountsOut",
        "outputs": [{"name": "amounts", "type": "uint256[]"}],
        "stateMutability": "view",
        "type": "function",
    },
]

# ERC20 ABI (简化版)
ERC20_ABI = [
    {
        "inputs": [{"name": "account", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [
            {"name": "spender", "type": "address"},
            {"name": "amount", "type": "uint256"},
        ],
        "name": "approve",
        "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"name": "owner", "type": "address"},
            {"name": "spender", "type": "address"},
        ],
        "name": "allowance",
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "stateMutability": "view",
        "type": "function",
    },
]


class BSCChain(ChainBase):
    """BSC 链交互 (通过 PancakeSwap)"""

    def __init__(self):
        self.config = CHAINS["bsc"]
        self.rpc_url = self.config["rpc_url"]
        self.private_key = self.config["private_key"]
        self.router_address = self.config["router_address"]
        self.wbnb_address = self.config["wbnb_address"]

        self.w3 = None
        self.account = None
        self.router = None

        self._init_web3()

    def _init_web3(self):
        """初始化 Web3"""
        try:
            from web3 import Web3

            self.w3 = Web3(Web3.HTTPProvider(self.rpc_url))
            if not self.w3.is_connected():
                log.error("[BSC] 连接 RPC 失败")
                return

            log.info(f"[BSC] 已连接 RPC, 区块高度: {self.w3.eth.block_number}")

            # 设置账户
            if self.private_key:
                self.account = self.w3.eth.account.from_key(self.private_key)
                log.info(f"[BSC] 钱包地址: {self.account.address}")

            # 初始化路由合约
            self.router = self.w3.eth.contract(
                address=Web3.to_checksum_address(self.router_address),
                abi=ROUTER_ABI,
            )

        except ImportError:
            log.error("[BSC] 需要安装 web3: pip install web3")
        except Exception as e:
            log.error(f"[BSC] 初始化失败: {e}")

    def get_balance(self) -> float:
        """获取 BNB 余额"""
        if not self.w3 or not self.account:
            return 0.0
        balance_wei = self.w3.eth.get_balance(self.account.address)
        return self.w3.from_wei(balance_wei, "ether")

    def get_token_balance(self, token_address: str) -> float:
        """获取 BEP20 代币余额"""
        if not self.w3 or not self.account:
            return 0.0

        try:
            from web3 import Web3

            token = self.w3.eth.contract(
                address=Web3.to_checksum_address(token_address),
                abi=ERC20_ABI,
            )
            balance = token.functions.balanceOf(self.account.address).call()
            decimals = token.functions.decimals().call()
            return balance / (10**decimals)
        except Exception as e:
            log.error(f"[BSC] 获取余额失败: {e}")
            return 0.0

    def buy(
        self,
        token_address: str,
        amount: float,
        slippage: float = 15,
    ) -> TradeResult:
        """通过 PancakeSwap 买入代币"""
        if DRY_RUN:
            log.info(f"[BSC][DRY RUN] 模拟买入 {token_address} 花费 {amount} BNB")
            return TradeResult(
                success=True,
                chain="bsc",
                action="buy",
                token_address=token_address,
                amount_in=amount,
                tx_hash="DRY_RUN_TX",
            )

        if not self.w3 or not self.account:
            return TradeResult(success=False, error="Web3 未初始化")

        try:
            from web3 import Web3
            import time

            amount_wei = self.w3.to_wei(amount, "ether")
            token_addr = Web3.to_checksum_address(token_address)

            # 计算最小输出 (考虑滑点)
            path = [
                Web3.to_checksum_address(self.wbnb_address),
                token_addr,
            ]

            try:
                amounts_out = self.router.functions.getAmountsOut(amount_wei, path).call()
                min_out = int(amounts_out[1] * (100 - slippage) / 100)
            except Exception:
                min_out = 0  # 无法获取报价时设为0

            # 构建交易
            deadline = int(time.time()) + 300  # 5分钟过期
            tx = self.router.functions.swapExactETHForTokensSupportingFeeOnTransferTokens(
                min_out, path, self.account.address, deadline
            ).build_transaction(
                {
                    "from": self.account.address,
                    "value": amount_wei,
                    "gas": 300000,
                    "gasPrice": self.w3.to_wei("5", "gwei"),
                    "nonce": self.w3.eth.get_transaction_count(self.account.address),
                }
            )

            # 签名并发送
            signed = self.w3.eth.account.sign_transaction(tx, self.private_key)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
            tx_hash_hex = tx_hash.hex()

            log.info(f"[BSC] 买入交易已发送: {tx_hash_hex}")

            # 等待确认
            receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)

            if receipt["status"] == 1:
                log.info(f"[BSC] 买入成功! TX: {tx_hash_hex}")
                return TradeResult(
                    success=True,
                    tx_hash=tx_hash_hex,
                    chain="bsc",
                    action="buy",
                    token_address=token_address,
                    amount_in=amount,
                    gas_fee=receipt["gasUsed"] * 5 / 1e9,  # BNB
                )
            else:
                return TradeResult(success=False, error="交易回滚", tx_hash=tx_hash_hex)

        except Exception as e:
            log.error(f"[BSC] 买入异常: {e}")
            return TradeResult(success=False, error=str(e))

    def sell(
        self,
        token_address: str,
        percent: float = 100,
        slippage: float = 15,
    ) -> TradeResult:
        """通过 PancakeSwap 卖出代币"""
        if DRY_RUN:
            log.info(f"[BSC][DRY RUN] 模拟卖出 {token_address} {percent}%")
            return TradeResult(
                success=True,
                chain="bsc",
                action="sell",
                token_address=token_address,
                tx_hash="DRY_RUN_TX",
            )

        if not self.w3 or not self.account:
            return TradeResult(success=False, error="Web3 未初始化")

        try:
            from web3 import Web3
            import time

            token_addr = Web3.to_checksum_address(token_address)
            token_contract = self.w3.eth.contract(address=token_addr, abi=ERC20_ABI)

            # 获取余额
            balance = token_contract.functions.balanceOf(self.account.address).call()
            sell_amount = int(balance * percent / 100)

            if sell_amount <= 0:
                return TradeResult(success=False, error="代币余额为0")

            # 授权 (如果需要)
            allowance = token_contract.functions.allowance(
                self.account.address,
                Web3.to_checksum_address(self.router_address),
            ).call()

            if allowance < sell_amount:
                log.info("[BSC] 授权 PancakeSwap...")
                max_approve = 2**256 - 1
                approve_tx = token_contract.functions.approve(
                    Web3.to_checksum_address(self.router_address), max_approve
                ).build_transaction(
                    {
                        "from": self.account.address,
                        "gas": 100000,
                        "gasPrice": self.w3.to_wei("5", "gwei"),
                        "nonce": self.w3.eth.get_transaction_count(self.account.address),
                    }
                )
                signed = self.w3.eth.account.sign_transaction(approve_tx, self.private_key)
                approve_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
                self.w3.eth.wait_for_transaction_receipt(approve_hash, timeout=60)
                log.info("[BSC] 授权完成")

            # 卖出
            path = [
                token_addr,
                Web3.to_checksum_address(self.wbnb_address),
            ]
            deadline = int(time.time()) + 300

            tx = self.router.functions.swapExactTokensForETHSupportingFeeOnTransferTokens(
                sell_amount, 0, path, self.account.address, deadline
            ).build_transaction(
                {
                    "from": self.account.address,
                    "gas": 300000,
                    "gasPrice": self.w3.to_wei("5", "gwei"),
                    "nonce": self.w3.eth.get_transaction_count(self.account.address),
                }
            )

            signed = self.w3.eth.account.sign_transaction(tx, self.private_key)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
            tx_hash_hex = tx_hash.hex()

            receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)

            if receipt["status"] == 1:
                log.info(f"[BSC] 卖出成功! TX: {tx_hash_hex}")
                return TradeResult(
                    success=True,
                    tx_hash=tx_hash_hex,
                    chain="bsc",
                    action="sell",
                    token_address=token_address,
                    amount_in=sell_amount,
                    gas_fee=receipt["gasUsed"] * 5 / 1e9,
                )
            else:
                return TradeResult(success=False, error="交易回滚", tx_hash=tx_hash_hex)

        except Exception as e:
            log.error(f"[BSC] 卖出异常: {e}")
            return TradeResult(success=False, error=str(e))

    def get_token_price(self, token_address: str) -> float:
        """获取代币价格 (BNB)"""
        if not self.w3:
            return 0.0

        try:
            from web3 import Web3

            path = [
                Web3.to_checksum_address(token_address),
                Web3.to_checksum_address(self.wbnb_address),
            ]
            amounts = self.router.functions.getAmountsOut(
                10**18, path
            ).call()
            return self.w3.from_wei(amounts[1], "ether")
        except Exception:
            return 0.0

    def close(self):
        pass
