"""Orders, positions and fills · 委托、仓位与成交核对。"""

import time
import uuid
from decimal import Decimal as D
from decimal import InvalidOperation

from .exchange import ApiError, public
from .log import log, say
from .settings import BPS, Halt, WideSpread, ceil, floor

FINAL = {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH"}
SIDES = ("LONG", "SHORT")
FLAT = (D(0), D(0))
IOC_LIMIT = 24
EMPTY_IOC_LIMIT = 2
MARKET_LIMIT = 8


def fee_reserve(qty, sell, maker, taker, *, spot=False):
    """One round trip in spot, two in Hedge Mode."""
    return (1 if spot else 2) * qty * sell * (max(maker, D(0)) + max(taker, D(0)))


def position(api):
    sizes = {}
    for r in api.positions():
        try:
            side, qty = r["positionSide"], D(str(r["positionAmt"]))
        except (InvalidOperation, KeyError, TypeError):
            raise Halt("持仓回报格式异常") from None
        empty = side == "BOTH" and getattr(api, "account", None) == "papi" and qty.is_zero()
        if not qty.is_finite() or (side not in SIDES and not empty) or side in sizes:
            raise Halt("持仓方向异常，请核对双向持仓设置")
        if (side == "LONG" and qty < 0) or (side == "SHORT" and qty > 0):
            raise Halt("持仓数量符号与方向不一致")
        sizes[side] = abs(qty)
    return tuple(sizes.get(side, D(0)) for side in SIDES)


def clear_book(api):
    if getattr(api, "account", None) == "spot":
        if api.open_orders():
            raise Halt("该现货交易对已有委托，拒绝交易")
        return
    if api.open_orders() or api.algo_orders():
        raise Halt("该合约存在普通或条件委托，拒绝交易")


class Engine:
    def __init__(self, api, cfg, rules, journal, rates, sleep=time.sleep):
        self.api, self.cfg, self.rules, self.j = api, cfg, rules, journal
        self.maker, self.taker = rates
        self.sleep = sleep
        self.stopping = False
        self.loss_hit = False
        self.unbalanced = None
        self.slip_reference = None
        self.net = D(0)
        self.loss_limit = cfg.loss_limit(D(0))
        self.market_used = False

    def book(self):
        row = self.api.book()
        bid, ask = D(row["bidPrice"]), D(row["askPrice"])
        if not 0 < bid < ask:
            raise Halt("盘口价格异常")
        age = self.api.now() - row["time"]
        if abs(age) > 5000:
            log.warning("book  stale  age_ms=%s", age)
            raise ApiError("盘口过期", transient_read=True)
        return bid, ask

    def inventory(self):
        held = dict.fromkeys(SIDES, D(0))
        for o in self.j.orders.values():
            opening = (o["side"] == "BUY") == (o["positionSide"] == "LONG")
            held[o["positionSide"]] += D(o["executedQty"]) * (1 if opening else -1)
        if min(held.values()) < 0:
            raise Halt("本轮委托累计数量异常")
        return held["LONG"], held["SHORT"]

    def verify(self):
        clear_book(self.api)
        expected = self.inventory()
        for delay in (0, 0.25, 0.5):
            if delay:
                self.sleep(delay)
            if position(self.api) == expected:
                return expected
        raise Halt("交易所仓位和本任务不一致，禁止代平其他仓位")

    def _record(self, cid, result):
        old = self.j.orders[cid]
        qty, quote = D(result["executedQty"]), D(result["cumQuote"])
        status = result["status"]
        market = old.get("market", False)
        passive_spot = self.cfg.spot and not old["ioc"]
        kind = "LIMIT_MAKER" if passive_spot else "LIMIT"
        tif = "IOC" if old["ioc"] else ("GTC" if passive_spot else "GTX")
        if (
            status not in FINAL | {"NEW", "PARTIALLY_FILLED"}
            or not qty.is_finite()
            or not quote.is_finite()
            or not D(old["executedQty"]) <= qty <= D(old["qty"])
            or not D(old["cumQuote"]) <= quote
            or (qty == 0) != (quote == 0)
            or (status == "FILLED" and qty != D(old["qty"]))
            or (status == "REJECTED" and qty)
            or D(result.get("origQty", old["qty"])) != D(old["qty"])
            or (market and result.get("type") != "MARKET")
            or (not market and result.get("type", "LIMIT") != kind)
            or (not market and result.get("timeInForce", tif) != tif)
            or (not market and D(result.get("price", old["price"])) != D(old["price"]))
            or result.get("side") != old["side"]
            or (not self.cfg.spot and result.get("positionSide") != old["positionSide"])
            or result["clientOrderId"] != cid
            or result["symbol"] != self.cfg.symbol
            or not result.get("orderId")
        ):
            raise Halt("订单回报与已存委托不一致")
        row = old | dict(
            status=status, executedQty=str(qty), cumQuote=str(quote), orderId=str(result["orderId"])
        )
        long, short = self.inventory()
        before = long - short
        if old != row:
            self.j.save(cid, row)
            if (row["ioc"] or row.get("market")) and status in FINAL:
                log.info(
                    "%s  %s  %s %s  filled=%s/%s  limit=%s  %s",
                    "MARKET" if row.get("market") else "IOC",
                    cid,
                    row["side"],
                    row["positionSide"],
                    qty,
                    row["qty"],
                    "-" if row.get("market") else row["price"],
                    status,
                )
        long, short = self.inventory()
        diff = long - short
        if diff == 0:
            self.unbalanced = self.slip_reference = None
        elif diff * before <= 0 and qty > D(old["executedQty"]):
            now = self.api.now()
            stamp = result.get("updateTime") or now
            self.unbalanced = min(int(stamp), now), 1 if diff > 0 else -1
            self.slip_reference = (quote - D(old["cumQuote"])) / (qty - D(old["executedQty"]))
        if status == "EXPIRED_IN_MATCH":
            raise Halt("交易所阻止了潜在自成交")

    def _entry_pair(self):
        orders = self.j.orders.values()
        return (
            self.j.working
            and not self.cfg.spot
            and self.cfg.entry_imbalance == "hedge"
            and self.cfg.allow_ioc
            and len(orders) == 2
            and all(
                not o["ioc"] and o["status"] in {"FILLED", "CANCELED", "EXPIRED"} for o in orders
            )
            and {(o["side"], o["positionSide"]) for o in orders}
            == {("BUY", "LONG"), ("SELL", "SHORT")}
        )

    def _entry_room(self, ps):
        spent = sum(D(o["cumQuote"]) for o in self.j.orders.values() if o["positionSide"] == ps)
        return self.cfg.leg_usdt - spent

    def _send(self, side, ps, qty, price, ioc=False, *, counter=None, hedge=False, market=False):
        closing = (ps == "LONG") == (side == "SELL")
        if market and (
            not self.cfg.emergency_market
            or not self.cfg.allow_ioc
            or not closing
            or ioc
            or hedge
            or price
            or self.live()
            or qty != self.rules.market_size(qty)
        ):
            raise Halt("市价委托只允许核实后的紧急平仓")
        if (
            not self.rules.minimum <= qty <= self.rules.maximum
            or qty % self.rules.step
            or price % self.rules.tick
        ):
            raise Halt("委托数量或价格不符合合约精度")
        if not market and not self.rules.low <= price <= self.rules.high:
            raise Halt("限价超出合约范围")
        held = self.inventory()
        if closing and qty > held[SIDES.index(ps)]:
            raise Halt("平仓数量超过本任务持仓")
        if hedge != (ioc and not closing):
            raise Halt("开仓 IOC 仅允许明确标记的差额补仓")
        if hedge:
            index = SIDES.index(ps)
            if (
                not self._entry_pair()
                or qty != held[1 - index] - held[index]
                or qty * price < self.rules.notional
            ):
                raise Halt("补仓条件不符，禁止新增仓位")
        if not closing:
            if qty * price > self._entry_room(ps):
                raise Halt("单侧开仓金额超限")
            if self.stopping or self.loss_hit:
                return False
        for order in self.live().values():
            if ioc or (
                order["side"] != side
                and (
                    (side == "BUY" and price >= D(order["price"]))
                    or (side == "SELL" and price <= D(order["price"]))
                )
            ):
                raise Halt("拒绝交叉委托")
        cid = "qm" + uuid.uuid4().hex[:30]
        row = dict(
            side=side,
            positionSide=ps,
            qty=str(qty),
            price=str(price),
            ioc=ioc,
            status="PENDING",
            orderId="",
            executedQty="0",
            cumQuote="0",
            sent=self.api.now(),
        )
        if counter is not None:
            row["counter"] = str(counter)
        if hedge:
            row["hedge"] = True
        if market:
            row["market"] = True
        if ioc and held[0] == held[1]:
            row["paired"] = str(held[0])
        self.j.save(cid, row)
        try:
            if not closing and self.stopping:
                self.j.save(cid, row | {"status": "CANCELED"})
                return False
            if market:
                result = self.api.close_market(cid, ps, qty)
            else:
                result = self.api.place(cid, side, ps, qty, price, ioc=ioc, hedge=hedge)
        except ApiError as exc:
            if exc.uncertain:
                raise Halt(f"委托结果未知，仅按原编号核对 {cid}") from None
            self.j.save(cid, row | {"status": "REJECTED"})
            log.info("rejected  %s  %s %s  code=%s", cid, side, ps, exc.code)
            if hedge and exc.code in {-2019, -2027, -4164}:
                return False
            if not ioc and exc.code == -5022:
                return False
            raise
        if (
            not {"cumQuote", "executedQty", "side"} <= result.keys()
            or (not self.cfg.spot and "positionSide" not in result)
            or (market and "type" not in result)
        ):
            oid = result["orderId"]
            self.j.save(cid, row | {"orderId": str(oid)})
            result = self._query_order(cid)
            if str(oid) != str(result["orderId"]):
                raise Halt("交易所回查订单号不一致")
        self._record(cid, result)
        return result["status"] not in FINAL or D(result["executedQty"]) > 0

    def _lookup(self, cid):
        if self.cfg.spot:
            return self.api.order(cid, self.j.orders[cid]["orderId"])
        return self.api.order(cid)

    def _query_order(self, cid):
        """Retry only the lookup. Drain already has its own retry loop."""
        for delay in (0.35, 0.8, 0):
            try:
                return self._lookup(cid)
            except ApiError as exc:
                if exc.code != -2013 or self.stopping:
                    raise
                if not delay:
                    exc.transient_read = bool(self.j.orders[cid]["orderId"])
                    raise
            log.warning("order  %s  code=-2013  recheck", cid)
            self.sleep(delay)

    def live(self):
        return {cid: o for cid, o in self.j.orders.items() if o["status"] not in FINAL}

    def _keep_exposure(self, prior, reference):
        # Sequential lookups can briefly show a flat or reversed position.
        if prior and self.unbalanced and prior[1] == self.unbalanced[1]:
            self.unbalanced, self.slip_reference = prior, reference

    def drain(self):
        """Retry cancellation only for resting orders still open on the last lookup."""
        prior, reference = self.unbalanced, self.slip_reference
        cancel = self.live()
        for delay in (0, 0.35, 0.8):
            if not self.live():
                break
            if delay:
                self.sleep(delay)
            for cid, order in cancel.items():
                if order["ioc"] or order.get("market"):
                    continue
                try:
                    ack = self.api.cancel(cid)
                    if not order["orderId"]:
                        self.j.save(cid, order | {"orderId": str(ack["orderId"])})
                except ApiError as exc:
                    if exc.code in {-2015, -1003, -1015}:
                        raise
            cancel.clear()
            for cid, order in self.live().items():
                try:
                    self._record(cid, self._lookup(cid))
                    if self.j.orders[cid]["status"] not in FINAL:
                        cancel[cid] = self.j.orders[cid]
                except ApiError as exc:
                    if exc.code in {-2015, -1003, -1015}:
                        raise
                    if (
                        exc.code == -2013
                        and not self.cfg.spot
                        and not order["orderId"]
                        and order.get("sent")
                        and self.api.now() - order["sent"] > 60_000
                    ):
                        self.j.save(cid, order | {"status": "REJECTED"})
                        log.info("rejected  %s  code=-2013", cid)
        self._keep_exposure(prior, reference)
        if self.live():
            raise Halt("有委托尚未确认终态，禁止新单，请立即核查 " + " ".join(self.live()))

    def _exit_value(self, bid, ask, *, held=None):
        long, short = held or self.inventory()
        cash = fees = D(0)
        for o in self.j.orders.values():
            value = D(o["cumQuote"])
            cash += value if o["side"] == "SELL" else -value
            fees += value * max(D(0), self.taker if o["ioc"] or o.get("market") else self.maker)
        liquidation = long * bid - short * ask
        fees += (long * bid + short * ask) * max(D(0), self.taker)
        return self.net + cash + liquidation - fees

    def risk(self, bid, ask):
        long, short = self.inventory()
        diff = long - short
        if self._exit_value(bid, ask) <= -self.loss_limit:
            self.loss_hit = True
        now = self.api.now()
        if not diff:
            self.unbalanced = self.slip_reference = None
            return False
        sign = 1 if diff > 0 else -1
        mark = bid if diff > 0 else ask
        if self.unbalanced is None or self.unbalanced[1] != sign:
            self.unbalanced = now, sign
            self.slip_reference = mark
        adverse = (self.slip_reference - mark) * sign * BPS / self.slip_reference
        return (
            adverse >= self.cfg.adverse_bps
            or now - self.unbalanced[0] >= self.cfg.exposure_seconds * 1000
        )

    def quote(self, entry, qty, book, deadline):
        """Quote the excess alone until both positions match."""
        bid, ask = book
        long, short = self.inventory()
        if not entry and long > short:
            legs = (("SELL", "LONG", long - short, ask),)
        elif not entry and short > long:
            legs = (("BUY", "SHORT", short - long, bid),)
        else:
            buy, sell = self.rules.quotes(
                bid, ask, self.maker, self.cfg.edge_bps, self.cfg.quote_mode
            )
            if entry:
                legs = (("BUY", "LONG", qty, buy), ("SELL", "SHORT", qty, sell))
            else:
                legs = (("SELL", "LONG", long, sell), ("BUY", "SHORT", short, buy))
        opened = self.api.now()
        for side, ps, size, price in legs:
            if self.stopping or self.api.now() >= deadline:
                return self.drain()
            if (
                (entry or self.cfg.allow_ioc)
                and self.unbalanced
                and self.api.now() - self.unbalanced[0] >= self.cfg.exposure_seconds * 1000
            ):
                return self.drain()
            if size and not self._send(side, ps, size, price):
                return self.drain()
        while self.live() and not self.stopping:
            prior, reference = self.unbalanced, self.slip_reference
            for cid in self.live():
                self._record(cid, self._query_order(cid))
            self._keep_exposure(prior, reference)
            b, a = self.book()
            imbalance = self.risk(b, a)
            now = self.api.now()
            if self.loss_hit or (imbalance and (entry or self.cfg.allow_ioc)) or now >= deadline:
                break
            held = self.inventory()
            filled = held != FLAT
            if self.cfg.spot:
                filled = any(D(o["executedQty"]) for o in self.j.orders.values())
            if entry and filled and held[0] == held[1]:
                break
            if not entry and held == FLAT:
                break
            moved = abs((a + b) - (bid + ask)) * BPS / (bid + ask)
            if (
                (not filled or not entry)
                and now - opened >= self.cfg.hold_seconds * 1000
                and moved >= self.cfg.reprice_bps
            ):
                break
            if self.live():
                self.sleep(float(self.cfg.poll_seconds))
        self.drain()

    def _wide(self, bid, ask):
        return 2 * (ask - bid) * BPS > (bid + ask) * self.cfg.max_spread_bps

    def _limits(self, bid, ask):
        slip = self.cfg.max_slip_bps / BPS
        tick = self.rules.tick
        return ceil(bid * (1 - slip), tick), floor(ask * (1 + slip), tick)

    def _hedge_entry(self, deadline):
        """One IOC for the confirmed gap. Any remainder can only be closed."""
        long, short = self.inventory()
        if long == short or self.stopping or self.loss_hit or not self._entry_pair():
            return
        self.verify()
        bid, ask = self.book()
        triggered = self.risk(bid, ask) or self.api.now() >= deadline
        if not triggered or self.loss_hit or self.stopping:
            return
        if self._wide(bid, ask):
            log.info("hedge skipped  spread  bid=%s ask=%s", bid, ask)
            return
        low, high = self._limits(bid, ask)
        if long > short:
            side, ps, price, entry, exit_px = "SELL", "SHORT", low, bid, ask
        else:
            side, ps, price, entry, exit_px = "BUY", "LONG", high, ask, bid
        qty = abs(long - short)
        room = self._entry_room(ps)
        if qty * max(price, entry) > room:
            log.info("hedge skipped  cap  qty=%s price=%s room=%s", qty, price, room)
            return
        extra = qty * (abs(exit_px - price) + (price + exit_px) * max(self.taker, D(0)))
        if (
            not self.rules.minimum <= qty <= self.rules.maximum
            or qty % self.rules.step
            or not self.rules.low <= price <= self.rules.high
            or qty * price < self.rules.notional
            or self._exit_value(bid, ask) - extra <= -self.loss_limit
        ):
            log.info("hedge skipped  rules or loss limit  qty=%s price=%s", qty, price)
            return
        self._send(side, ps, qty, price, ioc=True, hedge=True)
        self.drain()
        while True:
            long, short = self.verify()
            if long == short:
                return
            self.reduce(False, self.book())

    def _slice(self, paired, prior):
        """Size slices from paired exits only."""
        closed = dict.fromkeys(SIDES, D(0))
        initial = paired
        for order in prior:
            closed[order["positionSide"]] += D(order["executedQty"])
            if "paired" in order:
                initial = max(initial, D(order["paired"]))
        gap = abs(closed["LONG"] - closed["SHORT"])
        step = self.rules.step
        minimum = ceil(self.rules.minimum, step)
        cap = floor(initial / 4, step)
        if gap:
            cap = min(cap, max(gap, ceil(initial / 10, step)))
        size = min(paired, max(minimum, cap))
        if 0 < paired - size < minimum:
            return paired - minimum if paired >= 2 * minimum else paired
        return size

    def _market_exit(self, reason):
        """Each market close needs a fresh match between the ledger and both legs."""
        if not self.cfg.emergency_market:
            raise Halt(f"{reason}，未启用市价兜底，请立即核查持仓")
        prior = [o for o in self.j.orders.values() if o.get("market")]
        if len(prior) >= MARKET_LIMIT:
            raise Halt("本轮紧急市价平仓达到次数上限，请立即核查持仓")
        if not self.cfg.spot and not self.api.hedged():
            raise Halt("双向持仓状态变化，拒绝市价平仓")
        long, short = self.verify()
        if long == short == 0:
            return
        ps = "LONG" if long >= short else "SHORT"
        qty = self.rules.market_size(abs(long - short) or long)
        side = "SELL" if ps == "LONG" else "BUY"
        self.market_used = True
        say(f"紧急平仓 · {reason} · MARKET {side} {ps} {qty:f}")
        self._send(side, ps, qty, D(0), market=True)
        self.drain()
        if self.inventory() == (long, short):
            self.sleep(0.25)

    def reduce(self, all_positions, book):
        """Reduce excess exposure before unwinding matched positions in slices."""
        if not self.cfg.allow_ioc:
            raise Halt("无法自动减仓，请立即核查剩余持仓")
        long, short = self.inventory()
        if long == short and (not all_positions or not long):
            return
        iocs = [o for o in self.j.orders.values() if o["ioc"]]
        prior = [o for o in iocs if not o.get("hedge")]
        if any(o["status"] == "EXPIRED_IN_MATCH" for o in self.j.orders.values()):
            raise Halt("检测到自成交保护记录，请先人工核查")
        if self.live() or any(
            o["status"] not in {"FILLED", "EXPIRED"}
            for o in self.j.orders.values()
            if o.get("market") or (o["ioc"] and not o.get("hedge"))
        ):
            raise Halt("平仓委托被拒或状态不明，禁止重复提交")
        if any(o.get("market") for o in self.j.orders.values()):
            return self._market_exit("仅平剩余仓位")
        if sum(not D(o["executedQty"]) for o in prior) >= EMPTY_IOC_LIMIT:
            return self._market_exit("两次平仓 IOC 零成交")
        # Reserve two IOC slots before starting a pair.
        if len(iocs) + (2 if long == short else 1) > IOC_LIMIT:
            return self._market_exit("本轮 IOC 达到上限")
        ps = "LONG" if long >= short else "SHORT"
        qty = abs(long - short) if long != short else self._slice(long, prior)
        if qty < self.rules.minimum or qty % self.rules.step:
            raise Halt("剩余减仓量不满足最小数量或步长，请核查持仓")
        bid, ask = book
        low, high = self._limits(bid, ask)
        # The residual trades in the same direction as a partial hedge.
        if iocs and not prior and D(iocs[0]["executedQty"]) < D(iocs[0]["qty"]):
            hedge = iocs[0]
            if hedge["side"] == "SELL" and long > short:
                low = max(low, D(hedge["price"]))
            elif hedge["side"] == "BUY" and short > long:
                high = min(high, D(hedge["price"]))
        for order in prior:
            price = D(order["price"])
            if order["positionSide"] == "LONG":
                low, high = max(low, price), min(high, D(order.get("counter", high)))
            else:
                low, high = max(low, D(order.get("counter", low))), min(high, price)
        if long >= short and low > bid:
            return self._market_exit("买一跌破原限价")
        if short >= long and high < ask:
            return self._market_exit("卖一升破原限价")
        if ps == "LONG":
            self._send("SELL", ps, qty, low, True, counter=high)
        else:
            self._send("BUY", ps, qty, high, True, counter=low)
        self.drain()
        if self.inventory() == (long, short):
            log.warning("exit IOC empty  long=%s short=%s  recheck", long, short)
            self.sleep(0.15)

    def close_inventory(self, emergency=False):
        deadline = self.api.now() + self.cfg.exit_seconds * 1000
        while self.verify() != FLAT:
            if any(o.get("market") for o in self.j.orders.values()):
                self.reduce(True, None)
                continue
            book = self.book()
            excess = self.risk(*book)
            urgent = any(
                o["ioc"] and not o.get("hedge") and o["status"] == "EXPIRED"
                for o in self.j.orders.values()
            )
            if emergency or urgent or self.stopping or self.loss_hit or self.api.now() >= deadline:
                self.reduce(True, book)
            elif excess and self.cfg.allow_ioc:
                self.reduce(False, book)
            else:
                self.quote(False, None, book, deadline)
                if self.inventory() != FLAT:
                    self.sleep(float(self.cfg.poll_seconds))

    def settle(self):
        if self.live() or self.verify() != FLAT:
            raise Halt("尚有未终结委托或未平仓位")
        for delay in (0.15, 0.6, 1.5, 3):
            self.sleep(delay)
            self.j.ingest(self.api, public, force=self.cfg.spot)
            if self.j.matched():
                self.j.finish()
                return
        raise Halt("成交回报尚未齐备，停止开仓，等待复核")

    def recover(self, *, restart=False):
        """Retry observations only. An uncertain submission stays bound to its original ID."""
        if not self.j.working:
            return
        for delay in (0, 0.5, 1, 2, 4):
            if delay:
                self.sleep(delay)
            try:
                self.drain()
                if restart:
                    # Matching quantities alone cannot exclude a manual close and re-entry.
                    for wait in (0, 0.25, 0.5, 1):
                        if wait:
                            self.sleep(wait)
                        self.j.ingest(self.api, public)
                        if self.j.matched():
                            break
                    else:
                        raise Halt("原轮成交回报不完整，禁止代平其他仓位")
                    restart = False
                self.close_inventory(emergency=True)
                self.settle()
                return
            except ApiError as exc:
                if not exc.uncertain or exc.code in {-1003, -1015, -2015} or delay == 4:
                    raise
                log.warning("recovery  read failed  code=%s  recheck", exc.code)

    def cycle(self, remaining, net):
        if self.j.working or self.verify() != FLAT:
            raise Halt("开仓前必须核平上一轮并确认空仓")
        book = self.book()
        if self.stopping:
            return False
        bid, ask = book
        if self._wide(bid, ask):
            raise WideSpread("买卖价差过宽，暂停报价")
        buy, sell = self.rules.quotes(*book, self.maker, self.cfg.edge_bps, self.cfg.quote_mode)
        qty = self.rules.size(
            buy,
            sell,
            self.cfg.entry_cap(),
            remaining,
            finish=self.cfg.finish_target and remaining < self.cfg.target_usdt,
        )
        if not qty:
            return False
        if self.cfg.emergency_market and self.rules.market_size(qty) != qty:
            raise Halt("当前委托数量不满足市价平仓规则")
        reserve = fee_reserve(qty, sell, self.maker, self.taker, spot=self.cfg.spot)
        self.loss_limit = self.cfg.loss_limit(self.cfg.target_usdt - remaining)
        if self.loss_limit + net <= reserve:
            raise Halt(
                f"损耗预算不足 · 当前余量 {self.loss_limit + net:.4f} {self.cfg.amount_unit} · "
                f"本轮预留手续费 {reserve:.4f} {self.cfg.amount_unit}"
            )
        self.net = net
        self.unbalanced = self.slip_reference = None
        self.market_used = False
        self.j.begin()
        deadline = self.api.now() + self.cfg.entry_seconds * 1000
        self.quote(True, qty, book, deadline)
        if self.cfg.entry_imbalance == "hedge":
            self._hedge_entry(deadline)
        self.close_inventory()
        self.settle()
        return True
