"""Binance REST client · 币安 REST 接口。"""

import hmac
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

FAPI = "https://fapi.binance.com"
ROOT = {"fapi": FAPI + "/fapi/v1/", "papi": "https://papi.binance.com/papi/v1/um/"}
MARKET = {"time", "exchangeInfo", "ticker/bookTicker", "klines", "premiumIndex", "depth"}
READS = {
    "account",
    "balance",
    "multiAssetsMargin",
    "order",
    "positionRisk",
    "positionSide/dual",
    "openOrders",
    "openAlgoOrders",
    "commissionRate",
    "feeBurn",
    "userTrades",
    "income",
}
DAY, PAGE = 86_400_000, 1_000


class ApiError(Exception):
    """Only the status and numeric code may leave the client."""

    def __init__(self, message, code=None, uncertain=False, *, transient_read=False):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain
        self.transient_read = transient_read


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


HTTP = build_opener(_NoRedirect)


def _request(url, method="GET", key=None, data=None):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in {"fapi.binance.com", "papi.binance.com"}:
        raise ValueError("拒绝非币安地址")
    headers = {"X-MBX-APIKEY": key} if key else {}
    req = Request(url, data, headers, method=method)  # noqa: S310 — fixed Binance HTTPS hosts
    try:
        with HTTP.open(req, timeout=5) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                code = int(json.loads(exc.read(4096))["code"])
            except (ValueError, KeyError, TypeError, OSError, HTTPException, ArithmeticError):
                code = None
            if exc.code in {418, 429} and code is None:
                code = -1003
            unsure = (
                not 400 <= exc.code < 500
                or exc.code in {408, 409}
                or code in {None, -1000, -1001, -1006, -1007}
            )
            detail = "" if code is None else f" · code {code}"
            transient = (
                method == "GET"
                and exc.code in {408, 502, 503, 504}
                and code in {None, -1000, -1001, -1006, -1007}
            )
            raise ApiError(
                f"HTTP {exc.code}{detail}", code, unsure, transient_read=transient
            ) from None
    except (OSError, HTTPException):
        raise ApiError("查询或连接中断", uncertain=True, transient_read=method == "GET") from None
    except (ValueError, RecursionError):
        raise ApiError("未收到有效响应", uncertain=True) from None
    if not isinstance(result, (dict, list)):
        raise ApiError("响应格式异常", uncertain=True)
    if isinstance(result, dict) and "code" in result:
        code = result["code"] if type(result["code"]) is int else None
        raise ApiError(f"交易所异常 · code {code}", code, True)
    return result


def public(path, **params):
    if path not in {"/fapi/v1/" + name for name in MARKET}:
        raise ValueError("未知行情接口")
    query = "?" + urlencode(params) if params else ""
    return _request(FAPI + path + query)


def _check_cid(cid):
    if not isinstance(cid, str) or not re.fullmatch(r"qm[A-Za-z0-9._:/-]{1,34}", cid):
        raise ValueError("订单标识超出本程序命名范围")


def _number(value):
    try:
        result = Decimal(str(value))
        if result.is_finite():
            return result
    except ArithmeticError:
        pass
    raise ApiError("数值无效", uncertain=True)


@dataclass(frozen=True, slots=True)
class Wallet:
    mode: str
    available: Decimal
    bnb: Decimal | None
    cross_bnb: Decimal | None
    usdt: Decimal | None


def _balance(row, field):
    value = row.get(field)
    return None if value in (None, "") else _number(value)


class Exchange:
    def __init__(self, account, key, secret, symbol, *, read_only=True):
        if account not in ROOT or not symbol or not symbol.endswith("USDT") or not symbol.isalnum():
            raise ValueError("账户类型或合约无效")
        self.account, self.symbol = account, symbol
        self.read_only = read_only
        self._key, self._secret = key, secret
        self._offset = 0

    def sync(self):
        before = time.monotonic_ns() // 1_000_000
        result = public("/fapi/v1/time")
        after = time.monotonic_ns() // 1_000_000
        if (
            not isinstance(result, dict)
            or type(result.get("serverTime")) is not int
            or result["serverTime"] <= 0
            or after - before >= 2_000
        ):
            raise ApiError("交易所时钟校验失败")
        self._offset = result["serverTime"] - (before + after) // 2

    def now(self):
        if not self._offset:
            raise ApiError("尚未校准交易所时钟")
        return time.monotonic_ns() // 1_000_000 + self._offset

    def _signed(self, name, method="GET", **params):
        if self.read_only and method != "GET":
            raise ApiError("只读自检禁止写入交易所")
        if name not in READS or (
            method != "GET" and (name != "order" or method not in {"POST", "DELETE"})
        ):
            raise ValueError("未知账户接口")
        if not self._key or not self._secret:
            raise ApiError("缺少 API 凭据")
        root = ROOT[self.account]
        if self.account == "fapi" and name in {"positionRisk", "account"}:
            root = FAPI + "/fapi/v3/"
        if self.account == "papi" and name in {"account", "balance"}:
            root = "https://papi.binance.com/papi/v1/"
        if self.account == "papi" and name == "openAlgoOrders":
            root += "algo/"
        payload = urlencode(dict(params, recvWindow=5000, timestamp=self.now()))
        sig = hmac.digest(self._secret.encode(), payload.encode(), "sha256").hex()
        signed = f"{payload}&signature={sig}"
        if method == "POST":
            return _request(root + name, method, self._key, signed.encode())
        return _request(f"{root}{name}?{signed}", method, self._key)

    def book(self):
        row = public("/fapi/v1/ticker/bookTicker", symbol=self.symbol)
        if not isinstance(row, dict) or row.get("symbol") != self.symbol:
            raise ApiError("盘口合约不匹配")
        if type(row.get("time")) is not int or not 0 < _number(row.get("bidPrice")) < _number(
            row.get("askPrice")
        ):
            raise ApiError("盘口无效")
        return row

    def _flag(self, name, field):
        row = self._signed(name)
        if not isinstance(row, dict) or type(row.get(field)) is not bool:
            raise ApiError("账户状态无效")
        return row[field]

    def hedged(self):
        return self._flag("positionSide/dual", "dualSidePosition")

    def burn(self):
        return self._flag("feeBurn", "feeBurn")

    def equity(self):
        data = self._signed("account")
        if not isinstance(data, dict):
            raise ApiError("无法读取账户净值")
        if self.account == "papi":
            return _number(data.get("actualEquity")), "USD"
        if self._flag("multiAssetsMargin", "multiAssetsMargin"):
            return _number(data.get("totalMarginBalance")), "USD"
        assets = data.get("assets")
        if isinstance(assets, list):
            for asset in assets:
                if isinstance(asset, dict) and asset.get("asset") == "USDT":
                    return _number(asset.get("marginBalance")), "USDT"
        raise ApiError("无法读取 USDT 合约净值")

    def wallet(self) -> Wallet:
        data = self._signed("account")
        if not isinstance(data, dict):
            raise ApiError("账户数据结构异常")
        if self.account == "papi":
            if data.get("accountStatus") != "NORMAL":
                raise ApiError("统一账户状态异常")
            assets = self._signed("balance")
        else:
            if data.get("canTrade") is False:
                raise ApiError("账户禁止交易，请检查合约权限")
            assets = data.get("assets")
        if not isinstance(assets, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("asset"), str) for row in assets
        ):
            raise ApiError("余额数据结构异常")
        rows = {row["asset"]: row for row in assets}
        if len(rows) != len(assets):
            raise ApiError("余额数据含重复资产")
        bnb, usdt = rows.get("BNB", {}), rows.get("USDT", {})
        if self.account == "papi":
            mode, field = "统一账户", "umWalletBalance"
            available = data.get("totalAvailableBalance")
            cross_bnb = _balance(bnb, "crossMarginFree")
        else:
            multi = self._flag("multiAssetsMargin", "multiAssetsMargin")
            available = (data if multi else usdt).get("availableBalance")
            mode, field = ("联合保证金" if multi else "单资产 USDT"), "walletBalance"
            cross_bnb = None
        if available in (None, ""):
            raise ApiError(f"{mode} · 无法确认可用保证金，请核对余额")
        return Wallet(
            mode, _number(available), _balance(bnb, field), cross_bnb, _balance(usdt, field)
        )

    def margin(self):
        wallet = self.wallet()
        return wallet.mode, wallet.available, wallet.bnb

    def commission(self):
        row = self._signed("commissionRate", symbol=self.symbol)
        if not isinstance(row, dict) or row.get("symbol") != self.symbol:
            raise ApiError("费率合约不匹配")
        return _number(row.get("makerCommissionRate")), _number(row.get("takerCommissionRate"))

    def _rows(self, name, **params):
        rows = self._signed(name, symbol=self.symbol, **params)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or row.get("symbol") != self.symbol for row in rows
        ):
            raise ApiError("账户数据结构或合约异常", uncertain=True)
        return rows

    def positions(self):
        rows = self._rows("positionRisk")
        for row in rows:
            if row.get("positionSide") not in {"LONG", "SHORT", "BOTH"}:
                raise ApiError("持仓方向无效", uncertain=True)
            _number(row.get("positionAmt"))
        return rows

    def open_orders(self):
        return self._rows("openOrders")

    def algo_orders(self):
        return self._rows("openAlgoOrders")

    def _order(self, method, cid, **params):
        _check_cid(cid)
        if method == "POST" and len(cid) > 32:
            raise ValueError("新订单编号长度超过 32 个字符")
        field = "newClientOrderId" if method == "POST" else "origClientOrderId"
        row = self._signed("order", method, symbol=self.symbol, **{field: cid}, **params)
        if (
            not isinstance(row, dict)
            or row.get("symbol") != self.symbol
            or row.get("clientOrderId") != cid
            or not row.get("orderId")
            or not row.get("status")
        ):
            raise ApiError("订单回报无法核对", uncertain=True)
        if method == "GET":
            _number(row.get("executedQty"))
            _number(row.get("cumQuote"))
        return row

    def order(self, cid):
        return self._order("GET", cid)

    def cancel(self, cid):
        return self._order("DELETE", cid)

    def place(self, cid, side, position, qty, price, *, ioc=False, hedge=False):
        if side not in {"BUY", "SELL"} or position not in {"LONG", "SHORT"}:
            raise ValueError("订单方向无效")
        if any(not isinstance(v, Decimal) or not v.is_finite() or v <= 0 for v in (qty, price)):
            raise ValueError("数量与限价必须为正数")
        opening = (side == "BUY") == (position == "LONG")
        if type(ioc) is not bool or type(hedge) is not bool or hedge != (ioc and opening):
            raise ValueError("开仓 IOC 仅允许明确标记的差额补仓")
        # GTX cannot take liquidity. IOC must expire if it encounters our own resting order.
        guard = {"selfTradePreventionMode": "EXPIRE_TAKER"} if ioc else {}
        return self._order(
            "POST",
            cid,
            side=side,
            positionSide=position,
            type="LIMIT",
            timeInForce="IOC" if ioc else "GTX",
            quantity=format(qty, "f"),
            price=format(price, "f"),
            newOrderRespType="RESULT",
            **guard,
        )

    def close_market(self, cid, position, qty):
        """Hedge Mode encodes a close in side and positionSide."""
        if position not in {"LONG", "SHORT"} or not qty.is_finite() or qty <= 0:
            raise ValueError("市价平仓方向或数量无效")
        return self._order(
            "POST",
            cid,
            side="SELL" if position == "LONG" else "BUY",
            positionSide=position,
            type="MARKET",
            quantity=format(qty, "f"),
            newOrderRespType="RESULT",
        )

    def history(self, name, start, end):
        """Stop if a single millisecond fills a page. A shorter interval cannot recover it."""
        if name not in {"income", "userTrades"}:
            raise ValueError("未知流水接口")
        while start < end:
            right = min(start + DAY, end)
            yield from self._range(name, start, right)
            start = right

    def _range(self, name, start, end):
        extra = {"incomeType": "FUNDING_FEE"} if name == "income" else {}
        rows = self._rows(name, startTime=start, endTime=end - 1, limit=PAGE, **extra)
        if len(rows) >= PAGE:
            if end - start == 1:
                raise ApiError("单毫秒记录达到页上限")
            mid = (start + end) // 2
            yield from self._range(name, start, mid)
            yield from self._range(name, mid, end)
            return
        for row in rows:
            if type(row.get("time")) is not int or not start <= row["time"] < end:
                raise ApiError("流水时间超出请求区间")
            if name == "income" and row.get("incomeType") != "FUNDING_FEE":
                raise ApiError("资金费类别异常")
            yield row
