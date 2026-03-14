"""链交互抽象基类"""
from abc import ABC, abstractmethod
from typing import Optional, Dict
from dataclasses import dataclass


@dataclass
class TradeResult:
    """交易结果"""
    success: bool
    tx_hash: str = ""
    chain: str = ""
    action: str = ""  # buy / sell
    token_address: str = ""
    amount_in: float = 0  # 花费数量
    amount_out: float = 0  # 获得数量
    price: float = 0
    gas_fee: float = 0
    error: str = ""


class ChainBase(ABC):
    """链交互基类"""

    @abstractmethod
    def get_balance(self) -> float:
        """获取原生代币余额"""
        pass

    @abstractmethod
    def get_token_balance(self, token_address: str) -> float:
        """获取代币余额"""
        pass

    @abstractmethod
    def buy(
        self,
        token_address: str,
        amount: float,
        slippage: float = 15,
    ) -> TradeResult:
        """
        买入代币

        Args:
            token_address: 代币合约地址
            amount: 花费的原生代币数量 (SOL/BNB)
            slippage: 滑点百分比
        """
        pass

    @abstractmethod
    def sell(
        self,
        token_address: str,
        percent: float = 100,
        slippage: float = 15,
    ) -> TradeResult:
        """
        卖出代币

        Args:
            token_address: 代币合约地址
            percent: 卖出百分比 (100 = 全部卖出)
            slippage: 滑点百分比
        """
        pass

    @abstractmethod
    def get_token_price(self, token_address: str) -> float:
        """获取代币当前价格 (USD)"""
        pass
