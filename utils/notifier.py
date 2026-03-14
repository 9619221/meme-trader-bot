"""Telegram 通知模块"""
import httpx
from config import TELEGRAM_CONFIG
from utils.logger import log


class TelegramNotifier:
    """Telegram 消息通知"""

    def __init__(self):
        self.bot_token = TELEGRAM_CONFIG["bot_token"]
        self.chat_id = TELEGRAM_CONFIG["chat_id"]
        self.enabled = TELEGRAM_CONFIG["enabled"]
        self.api_url = f"https://api.telegram.org/bot{self.bot_token}"

    def send(self, message: str, parse_mode: str = "HTML"):
        """发送消息"""
        if not self.enabled:
            log.debug("[TG] Telegram 未配置，跳过通知")
            return

        try:
            resp = httpx.post(
                f"{self.api_url}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": message[:4096],  # Telegram 消息限制
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if resp.status_code == 200:
                log.debug("[TG] 消息发送成功")
            else:
                log.warning(f"[TG] 发送失败: {resp.status_code}")
        except Exception as e:
            log.error(f"[TG] 发送异常: {e}")

    def send_signal(self, signal_type: str, token_symbol: str, chain: str,
                    market_cap: float, score: float, url: str, extra: str = ""):
        """发送交易信号通知"""
        msg = (
            f"<b>[{signal_type}]</b> {token_symbol} ({chain.upper()})\n"
            f"MC: ${market_cap:,.0f} | Score: {score:.0f}\n"
        )
        if extra:
            msg += f"{extra}\n"
        msg += f"\n<a href='{url}'>GMGN</a>"
        self.send(msg)

    def send_trade(self, action: str, token_symbol: str, chain: str,
                   amount: float, tx_hash: str):
        """发送交易执行通知"""
        native = "SOL" if chain == "sol" else "BNB"
        explorer = (
            f"https://solscan.io/tx/{tx_hash}"
            if chain == "sol"
            else f"https://bscscan.com/tx/{tx_hash}"
        )
        msg = (
            f"<b>[{action.upper()}]</b> {token_symbol}\n"
            f"Amount: {amount} {native}\n"
            f"<a href='{explorer}'>View TX</a>"
        )
        self.send(msg)


# 单例
notifier = TelegramNotifier()
