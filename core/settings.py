"""Market rules and sizing · 交易规则与委托数量。"""

import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D
from math import lcm
from pathlib import Path

BPS = D(10000)
ROOT = Path(__file__).resolve().parents[1]
WECOM_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="


class Halt(Exception):
    """An explicit stop reason. Never include credentials or signed URLs."""


class WideSpread(Halt):
    """No order has been submitted in this round."""


def webhook_key(value):
    """Accept the full WeCom webhook or a legacy token. Keep the host fixed."""
    key = value.removeprefix(WECOM_URL)
    if value and not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise Halt("wecom_key 请粘贴完整的企业微信群机器人 Webhook 地址")
    return key


def floor(value, unit):
    return (value / unit).to_integral_value(ROUND_FLOOR) * unit


def ceil(value, unit):
    return (value / unit).to_integral_value(ROUND_CEILING) * unit


def loss_threshold(cap, target, volume):
    """Allow an opening buffer, then release the balance with turnover."""
    if not target:
        return cap
    initial = min(cap, max(D("1.5"), cap / 100))
    progress = min(D(1), max(D(0), D(volume) / target))
    return initial + (cap - initial) * progress


@dataclass(frozen=True)
class Config:
    symbol: str
    account: str = "fapi"
    api_key: str = field(default="", repr=False)
    api_secret: str = field(default="", repr=False)
    wecom_key: str = field(default="", repr=False)
    bnb_min: D = D(0)
    report_minutes: int = 5
    report_format: str = "both"
    report_language: str = "zh"
    report_start: bool = True
    report_final: bool = True
    target_usdt: D = D(0)
    target_hours: int = 0
    batch: str = "first"
    leg_usdt: D = D(30)
    quote_mode: str = "edge"
    edge_bps: D = D(1)
    entry_seconds: int = 30
    exit_seconds: int = 30
    hold_seconds: int = 4
    reprice_bps: D = D(3)
    poll_seconds: D = D("0.6")
    max_attempts: int = 500
    exposure_seconds: int = 3
    adverse_bps: D = D(8)
    max_slip_bps: D = D(5)
    max_spread_bps: D = D(8)
    max_taker_rounds: int = 3
    max_loss_usdt: D = D("1.5")
    allow_ioc: bool = True
    emergency_market: bool = False
    entry_imbalance: str = "reduce"
    cooldown_seconds: int = 0
    finish_target: bool = False

    @property
    def spot(self):
        return self.account == "spot"

    @property
    def unit(self):
        return self.symbol[-4:]

    @property
    def amount_unit(self):
        return self.unit if self.spot else "U"

    def loss_limit(self, volume):
        return loss_threshold(self.max_loss_usdt, self.target_usdt, volume)

    def entry_cap(self):
        """Leave room for a same-size buy at the adverse trigger plus IOC tolerance."""
        if self.entry_imbalance == "hedge":
            return self.leg_usdt * BPS / (BPS + self.adverse_bps + self.max_slip_bps)
        return self.leg_usdt


def load(path, private=False):
    try:
        with path.open("rb") as file:
            data = tomllib.load(file, parse_float=D)
    except (OSError, ValueError):
        raise Halt("无法读取 config.toml，请检查文件、引号和数字格式") from None
    if private and os.name == "posix" and path.stat().st_mode & 0o077:
        raise Halt("请先执行 chmod 600 config.toml")
    keys = os.getenv("MAKER_API_KEY"), os.getenv("MAKER_API_SECRET")
    if private and (stamp := os.getenv("PERP_API_ENV")):
        if hashlib.sha256(repr(keys).encode()).hexdigest() != stamp:
            raise Halt("tmux 与启动终端的 API 环境变量不一致，已取消启动")
    if keys != (None, None):
        data["api_key"], data["api_secret"] = (value or "" for value in keys)
    schema = {item.name: item.type for item in fields(Config)}
    # Existing tasks retain their entry policy and report language.
    data.setdefault("entry_imbalance", "reduce")
    data.setdefault("emergency_market", False)
    data.setdefault("report_language", "zh")
    data.setdefault("cooldown_seconds", 0)
    data.setdefault("finish_target", False)
    data.setdefault("target_hours", 0)
    data.setdefault("quote_mode", "edge")
    if data.keys() - schema.keys():
        raise Halt("config.toml 有未知字段，请核对配置项拼写")
    if missing := schema.keys() - data.keys():
        raise Halt("config.toml 缺少 " + "、".join(sorted(missing)))
    for k, value in data.items():
        if schema[k] is D and type(value) is int:
            data[k] = value = D(value)
        if type(value) is not schema[k]:
            raise Halt(f"{k} 类型错误")
        if type(value) in (D, int) and (not D(value).is_finite() or value < 0):
            raise Halt(f"{k} 必须是非负有限数")
    data["wecom_key"] = webhook_key(data["wecom_key"])
    # Spot has one inventory. Only the deviation from the starting balance can be closed.
    if data["account"] == "spot" and data["entry_imbalance"] == "hedge":
        data["entry_imbalance"] = "reduce"
    cfg = Config(**data)
    if cfg.quote_mode not in {"edge", "book"}:
        raise Halt("quote_mode 只能填 edge 或 book")
    if cfg.cooldown_seconds > 3600:
        raise Halt("cooldown_seconds 须在 0 至 3600 秒之间")
    if cfg.entry_imbalance not in {"reduce", "hedge"}:
        raise Halt("entry_imbalance 只能填 reduce 或 hedge")
    if cfg.entry_imbalance == "hedge" and not cfg.allow_ioc:
        raise Halt("hedge 需要 allow_ioc = true，纯挂单请选 reduce")
    if cfg.emergency_market and not cfg.allow_ioc:
        raise Halt("市价兜底需要 allow_ioc = true，纯挂单请关闭 emergency_market")
    if cfg.report_language not in {"zh", "en"}:
        raise Halt("report_language 只能填 en 或 zh")
    if cfg.report_minutes > 1440 or cfg.report_format not in {"text", "chart", "both"}:
        raise Halt("报送间隔须为 0 至 1440 分钟，格式选 text、chart 或 both")
    if not cfg.batch.strip() or len(cfg.batch) > 40:
        raise Halt("请填写有效的任务名称")
    if private and not all(
        s and s.isascii() and s.isprintable() and " " not in s
        for s in (cfg.api_key, cfg.api_secret)
    ):
        raise Halt("请成对填写 HMAC API Key 和 Secret")
    if (
        cfg.account not in {"fapi", "papi", "spot"}
        or not cfg.symbol.isascii()
        or cfg.symbol != cfg.symbol.upper()
        or not cfg.symbol.isalnum()
        or len(cfg.symbol) <= 4
        or cfg.unit not in ({"USDT", "USDC"} if cfg.spot else {"USDT"})
    ):
        raise Halt("请核对账户与交易对，合约仅支持 USDT，现货支持 USDT / USDC")
    if not (D("0.25") <= cfg.poll_seconds <= 5 and cfg.poll_seconds < cfg.exposure_seconds <= 60):
        raise Halt("轮询须在 0.25 至 5 秒间，敞口时间须更长且不超过 60 秒")
    if not (0 < cfg.hold_seconds <= cfg.entry_seconds <= 120 and 0 < cfg.exit_seconds <= 120):
        raise Halt("请检查挂单保留及开平仓等待时间")
    if (
        min(
            cfg.adverse_bps,
            cfg.reprice_bps,
            cfg.max_loss_usdt,
            cfg.leg_usdt,
            cfg.max_spread_bps,
            cfg.max_taker_rounds,
        )
        <= 0
    ):
        raise Halt("风险限额、单笔上限和改价阈值须为正数")
    if not 0 < cfg.max_slip_bps <= 100 or max(cfg.edge_bps, cfg.reprice_bps, cfg.adverse_bps) > 500:
        raise Halt("请核对基点设置，1 基点 = 0.01%")
    return cfg


@dataclass(frozen=True)
class Rules:
    tick: D
    step: D
    minimum: D
    maximum: D
    notional: D
    low: D
    high: D
    market_lot: tuple[D, D, D] | None = None
    spot: bool = False
    max_notional: D | None = None

    @classmethod
    def fetch(cls, symbol, public, *, spot=False):
        if spot:
            rows = public("/api/v3/exchangeInfo", symbol=symbol)["symbols"]
        else:
            rows = public("/fapi/v1/exchangeInfo")["symbols"]
        pair = next((r for r in rows if r["symbol"] == symbol), None)
        if spot:
            if (
                not pair
                or pair["status"] != "TRADING"
                or not pair["isSpotTradingAllowed"]
                or pair["quoteAsset"] not in {"USDT", "USDC"}
                or pair["baseAsset"] + pair["quoteAsset"] != symbol
                or not {"LIMIT_MAKER", "LIMIT", "MARKET"}.issubset(pair["orderTypes"])
                or "EXPIRE_TAKER" not in pair["allowedSelfTradePreventionModes"]
            ):
                raise Halt("未找到支持只挂单和自成交保护的现货交易对")
        elif (
            not pair
            or pair["status"] != "TRADING"
            or pair["contractType"] != "PERPETUAL"
            or pair["quoteAsset"] != "USDT"
            or pair["marginAsset"] != "USDT"
            or not {"GTX", "IOC"}.issubset(pair["timeInForce"])
        ):
            raise Halt("未找到支持 GTX 和 IOC 的可交易 USDT 永续合约")
        filters = {f["filterType"]: f for f in pair["filters"]}
        p, lot = filters["PRICE_FILTER"], filters["LOT_SIZE"]
        market = filters.get("MARKET_LOT_SIZE")
        bounds = filters.get("NOTIONAL") if spot else None
        bounds = bounds or filters["MIN_NOTIONAL"]
        rules = cls(
            *map(
                D,
                (
                    p["tickSize"],
                    lot["stepSize"],
                    lot["minQty"],
                    lot["maxQty"],
                    bounds["minNotional" if spot else "notional"],
                    p["minPrice"],
                    p["maxPrice"],
                ),
            ),
            market_lot=tuple(D(market[k]) for k in ("minQty", "maxQty", "stepSize"))
            if market
            else None,
            spot=spot,
            max_notional=D(bounds["maxNotional"]) if spot and "maxNotional" in bounds else None,
        )
        if (
            min(
                rules.tick,
                rules.step,
                rules.minimum,
                rules.maximum,
                rules.notional,
                rules.low,
                rules.high,
            )
            <= 0
            or rules.minimum > rules.maximum
            or rules.low >= rules.high
        ):
            raise Halt("价格精度或数量边界无效")
        return rules

    def market_size(self, held):
        if not self.market_lot:
            raise Halt("缺少市价数量规则，请核查剩余仓位")
        lower, upper, step = self.market_lot
        if lower < 0 or upper < lower or step < 0:
            raise Halt("市价数量规则异常")
        unit = self.step
        if step:
            scale = 10 ** max(0, -step.as_tuple().exponent, -unit.as_tuple().exponent)
            unit = D(lcm(int(unit * scale), int(step * scale))) / scale
        minimum = ceil(max(lower, self.minimum), unit)
        size = floor(min(held, self.maximum, upper), unit)
        if 0 < held - size < minimum and held >= 2 * minimum and not held % unit:
            size = held - minimum
        if size < minimum:
            raise Halt("剩余仓位低于市价平仓数量下限")
        return size

    def quotes(self, bid, ask, rate, extra, mode="edge"):
        if not 0 < bid < ask:
            raise Halt("盘口价格异常")
        if mode == "edge":
            mid = (bid + ask) / 2
            half = max(D(0), rate) + extra / (2 * BPS)
            bid, ask = min(bid, mid * (1 - half)), max(ask, mid * (1 + half))
        elif mode != "book":
            raise Halt("报价模式无效")
        buy, sell = floor(bid, self.tick), ceil(ask, self.tick)
        if not self.low <= buy < sell <= self.high:
            raise Halt("报价超出价格区间")
        return buy, sell

    def size(self, buy, sell, cap, remaining, *, finish=False):
        if self.max_notional:
            cap = min(cap, self.max_notional)
        lower = max(self.minimum, ceil(self.notional / buy, self.step))
        upper = min(self.maximum, floor(cap / sell, self.step))
        if lower > upper:
            raise Halt(f"单侧限额不足，当前最小双边报价每侧需预留 {lower * sell:f} U")
        if remaining is None:
            return upper
        per_unit = (buy + sell) * (1 if self.spot else 2)
        if remaining < lower * per_unit:
            return lower if finish and remaining > 0 else D(0)
        # Equal tranches avoid stranding the last few units below the minimum notional.
        rounds = ceil(remaining / (upper * per_unit), D(1))
        return min(upper, max(lower, ceil(remaining / (rounds * per_unit), self.step)))
