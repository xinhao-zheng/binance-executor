"""Cash inventory relative to the opening balance · 现货只恢复任务造成的库存差额。"""

from decimal import Decimal as D

from .engine import FLAT, Engine, clear_book
from .exchange import public
from .settings import Halt, ceil, floor


def free(balances, asset):
    return balances.get(asset, FLAT)[0]


def check_funds(cfg, balances, buy, qty):
    base = cfg.symbol[:-4]
    if free(balances, base) < qty or free(balances, cfg.unit) < qty * buy:
        raise Halt(f"双边报价至少需要可用 {qty:f} {base} 和 {qty * buy:f} {cfg.unit}")


def wallet_note(cfg, balances, burn):
    state = {True: "开", False: "关", None: "未知"}[burn]
    assets = dict.fromkeys((cfg.symbol[:-4], cfg.unit, "BNB"))
    amounts = " · ".join(f"{asset} {free(balances, asset):f}" for asset in assets)
    return f"现货可用 · {amounts}\nBNB 抵扣开关 {state}"


def split(delta):
    return max(D(0), delta), max(D(0), -delta)


class SpotEngine(Engine):
    carry = FLAT

    def inventory(self):
        # Order acknowledgments can precede fills. Count each quantity once.
        delta = self.j.spot_delta
        if not any(D(o["executedQty"]) for o in self.j.orders.values()):
            return FLAT
        for order in self.j.orders.values():
            qty = self.j.pending_qty(order)
            delta += qty if order["side"] == "BUY" else -qty
        size = floor(abs(delta), self.rules.step)
        return split(size if delta > 0 else -size)

    def verify(self):
        clear_book(self.api)
        j = self.j
        for delay in (0, 0.25, 0.5, 1):
            if delay:
                self.sleep(delay)
            if j.working and not j.matched():
                j.ingest(self.api, public)
                if not j.matched():
                    continue
            self.balances = self.api.balances()
            base = sum(self.balances.get(self.cfg.symbol[:-4], FLAT))
            if j.base_start is None and not j.working:
                j.anchor_base(base)
            if base == j.base_start + j.spot_delta:
                break
        else:
            raise Halt("现货余额或逐笔成交与账本不符，禁止自动调整库存")
        if not j.working:
            self.carry = j.spot_delta, j.spot_mark
            return FLAT
        held = self.inventory()
        size = sum(held)
        if size < self.rules.minimum:
            return FLAT
        bid, ask = self.book()
        price = ask if held[1] and self.cfg.allow_ioc else bid
        return held if size * price >= self.rules.notional else FLAT

    def _exit_value(self, bid, ask):
        # Mark gross fills before rounding. Fee estimates already include fees paid in base.
        start, price = self.carry
        qty = start + sum(
            D(o["executedQty"]) * (1 if o["side"] == "BUY" else -1) for o in self.j.orders.values()
        )
        return super()._exit_value(bid, ask, held=split(qty)) - start * price

    def _limits(self, bid, ask):
        low, high = super()._limits(bid, ask)
        excess, _ = self.inventory()
        if excess:
            low = max(low, ceil(self.rules.notional / excess, self.rules.tick))
        return low, high

    def quote(self, entry, qty, book, deadline):
        if entry:
            buy, _ = self.rules.quotes(*book, self.maker, self.cfg.edge_bps, self.cfg.quote_mode)
            check_funds(self.cfg, self.balances, buy, qty)
        else:
            _, deficit = self.inventory()
            if deficit and deficit * book[0] < self.rules.notional:
                return  # A buy at the ask may still qualify when the IOC trigger fires.
        super().quote(entry, qty, book, deadline)
