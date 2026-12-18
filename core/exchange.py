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
SPOT = "https://api.binance.com"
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
    if parts.scheme != "https" or parts.netloc not in {
        "fapi.binance.com",
        "papi.binance.com",
        "api.binance.com",
    }:
        raise ValueError("拒绝非币安地址")
    headers = {"X-MBX-APIKEY": key} if key else {}
    req = Request(url, data, headers, method=method)  # noqa: S310 — fixed Binance HTTPS hosts
    try:
        with HTTP.open(req, timeout=5) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                error = json.loads(exc.read(4096))
                code = int(error["code"])
                # Spot uses -2010 for many rejections, including insufficient funds.
                if (
                    code == -2010
                    and parts.netloc == "api.binance.com"
                    and method == "POST"
                    and b"type=LIMIT_MAKER" in (data or b"").split(b"&")
                    and error.get("msg") == "Order would immediately match and take."
                ):
                    code = -5022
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


def spot_public(path, **params):
    if path not in {"/api/v3/" + name for name in MARKET - {"premiumIndex"}}:
        raise ValueError("未知现货行情接口")
    query = "?" + urlencode(params) if params else ""
    return _request(SPOT + path + query)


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
    roots = ROOT
    reads = READS
    quotes = ("USDT",)
    trades = "userTrades"

    def __init__(self, account, key, secret, symbol, *, read_only=True):
        if (
            account not in self.roots
            or not symbol
            or not symbol.endswith(self.quotes)
            or not symbol.isalnum()
        ):
            raise ValueError("账户类型或合约无效")
        self.account, self.symbol = account, symbol
        self.read_only = read_only
        self._key, self._secret = key, secret
        self._offset = 0

    def _market(self, name, **params):
        return public("/fapi/v1/" + name, **params)

    def sync(self):
        before = time.monotonic_ns() // 1_000_000
        result = self._market("time")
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
        if name not in self.reads or (
            method != "GET" and (name != "order" or method not in {"POST", "DELETE"})
        ):
            raise ValueError("未知账户接口")
        if not self._key or not self._secret:
            raise ApiError("缺少 API 凭据")
        root = self.roots[self.account]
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
        row = self._market("ticker/bookTicker", symbol=self.symbol)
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

    def _request_order(self, method, cid, **params):
        _check_cid(cid)
        if method == "POST" and len(cid) > 32:
            raise ValueError("新订单编号长度超过 32 个字符")
        field = "newClientOrderId" if method == "POST" else "origClientOrderId"
        identity = {} if "orderId" in params else {field: cid}
        return self._signed("order", method, symbol=self.symbol, **identity, **params)

    def _order(self, method, cid, **params):
        row = self._request_order(method, cid, **params)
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
        endpoint = self.trades if name == "userTrades" else name
        rows = self._rows(endpoint, startTime=start, endTime=end - 1, limit=PAGE, **extra)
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


class SpotExchange(Exchange):
    """Cash balances and spot orders · 现货余额与委托。"""

    roots = {"spot": SPOT + "/api/v3/"}
    reads = {"account", "account/commission", "order", "openOrders", "myTrades", "allOrders"}
    quotes = ("USDT", "USDC")
    trades = "myTrades"

    def _market(self, name, **params):
        # Spot bookTicker carries no timestamp. Include request time in the age check.
        before = self.now() if name == "ticker/bookTicker" else None
        row = spot_public("/api/v3/" + name, **params)
        if before is not None and isinstance(row, dict):
            row["time"] = before
        return row

    def balances(self):
        data = self._signed("account", omitZeroBalances="true")
        if not isinstance(data, dict) or data.get("canTrade") is not True:
            raise ApiError("无法确认现货交易权限")
        if not isinstance(data.get("balances"), list):
            raise ApiError("现货余额格式异常")
        balances = {}
        for row in data["balances"]:
            asset = row.get("asset") if isinstance(row, dict) else None
            if not isinstance(asset, str) or not asset or asset in balances:
                raise ApiError("现货资产缺失或重复")
            balances[asset] = _number(row.get("free")), _number(row.get("locked"))
        return balances

    def equity(self):
        base, quote = self.symbol[:-4], self.symbol[-4:]
        balances = self.balances()
        book = self.book()
        mid = (_number(book["bidPrice"]) + _number(book["askPrice"])) / 2
        return sum(balances.get(base, ())) * mid + sum(balances.get(quote, ())), quote

    def _rates(self):
        data = self._signed("account/commission", symbol=self.symbol)
        if not isinstance(data, dict) or data.get("symbol") != self.symbol:
            raise ApiError("现货费率交易对不匹配")
        return data

    def burn(self):
        flags = self._rates().get("discount")
        if not isinstance(flags, dict) or any(
            type(flags.get(k)) is not bool for k in ("enabledForAccount", "enabledForSymbol")
        ):
            raise ApiError("现货手续费抵扣状态无效")
        return (
            flags["enabledForAccount"]
            and flags["enabledForSymbol"]
            and flags.get("discountAsset") == "BNB"
        )

    def commission(self):
        data = self._rates()
        fees = [data.get(k) for k in ("standardCommission", "taxCommission", "specialCommission")]
        if not all(isinstance(item, dict) for item in fees):
            raise ApiError("现货费率结构异常")

        def rate(field):
            return sum(_number(item.get(field)) for item in fees)

        # Reserve the higher side before BNB discounts. Fills determine the final cost.
        extra = max(rate("buyer"), rate("seller"))
        return rate("maker") + extra, rate("taker") + extra

    def _request_order(self, method, cid, **params):
        row = super()._request_order(method, cid, **params)
        if not isinstance(row, dict):
            raise ApiError("现货订单回报格式异常", uncertain=True)
        if method == "DELETE":
            row["clientOrderId"] = row.get("origClientOrderId")
        elif "orderId" in params:
            if str(row.get("orderId")) != str(params["orderId"]):
                raise ApiError("现货订单号不匹配", uncertain=True)
            # The cancel request can replace the original client ID.
            if row.get("status") == "CANCELED" and row.get("clientOrderId"):
                row["clientOrderId"] = cid
        if "cummulativeQuoteQty" in row:
            row["cumQuote"] = row["cummulativeQuoteQty"]
        return row

    def order(self, cid, oid=None):
        return self._order("GET", cid, **({"orderId": oid} if oid else {}))

    def place(self, cid, side, position, qty, price, *, ioc=False, hedge=False):
        if side not in {"BUY", "SELL"} or position not in {"LONG", "SHORT"}:
            raise ValueError("现货委托方向无效")
        if any(not isinstance(v, Decimal) or not v.is_finite() or v <= 0 for v in (qty, price)):
            raise ValueError("数量与限价必须为正数")
        if hedge or type(ioc) is not bool or (ioc and (side == "BUY") == (position == "LONG")):
            raise ValueError("现货 IOC 仅用于恢复库存")
        return self._order(
            "POST",
            cid,
            side=side,
            type="LIMIT" if ioc else "LIMIT_MAKER",
            quantity=format(qty, "f"),
            price=format(price, "f"),
            newOrderRespType="RESULT",
            selfTradePreventionMode="EXPIRE_TAKER",
            **({"timeInForce": "IOC"} if ioc else {}),
        )

    def close_market(self, cid, position, qty):
        if position not in {"LONG", "SHORT"} or not qty.is_finite() or qty <= 0:
            raise ValueError("现货市价方向或数量无效")
        return self._order(
            "POST",
            cid,
            side="SELL" if position == "LONG" else "BUY",
            type="MARKET",
            quantity=format(qty, "f"),
            newOrderRespType="RESULT",
            selfTradePreventionMode="EXPIRE_TAKER",
        )

    def history(self, name, start, end):
        if name == "income":
            return
        if name == "allOrders":
            yield from self._range(name, start, end)
            return
        for row in super().history(name, start, end):
            if type(row.get("isBuyer")) is not bool or type(row.get("isMaker")) is not bool:
                raise ApiError("现货成交方向或角色无效")
            yield row | {"side": "BUY" if row["isBuyer"] else "SELL", "maker": row["isMaker"]}
