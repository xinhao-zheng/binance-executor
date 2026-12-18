"""Periodic reports from read-only snapshots · 基于只读快照的定时报告。"""

from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
from threading import Event, Thread
from time import monotonic
from traceback import walk_tb
from types import SimpleNamespace

from .engine import FLAT, position
from .exchange import ApiError, public
from .journal import Journal
from .log import log, say
from .reporting import FEE_WAIT, Equity, notify, summary
from .settings import Halt
from .spot import split

MINUTE = 60


def emit(key, text, *, send=True):
    say(text)
    if send:
        try:
            notify(key, text)
        except RuntimeError:
            say("企业微信发送失败，请检查群机器人与网络。")
            return False
    return True


def account_equity(api, journal):
    start, unit = journal.equity_start() or (None, "")
    try:
        amount, current_unit = api.equity()
    except Exception:
        return Equity(start, None, unit)
    return Equity(start if unit == current_unit else None, amount, current_unit)


def wallet_text(wallet, burn, *, en=False):
    def value(amount):
        if amount is None:
            return "unknown" if en else "未知"
        return f"{amount:f}"

    if en:
        state = {True: "on", False: "off", None: "unknown"}[burn]
        switch = f"BNB fee discount switch {state}"
        futures, cross = "Futures wallet", "Cross margin free"
    else:
        state = {True: "开", False: "关", None: "未知"}[burn]
        switch = f"BNB 抵扣开关 {state}"
        futures, cross = "合约钱包", "全仓可用"
    if wallet is None:
        return switch + ("\nWallet unavailable" if en else "\n钱包余额未知")
    if wallet.mode == "spot":
        name = "Spot BNB" if en else "现货可用 BNB"
        return f"{switch}\n{name} {value(wallet.bnb)}"
    amounts = [f"{futures} BNB {value(wallet.bnb)}"]
    if wallet.mode == "统一账户":
        amounts.append(f"{cross} BNB {value(wallet.cross_bnb)}")
    amounts.append(f"{futures} USDT {value(wallet.usdt)}")
    return switch + "\n" + " · ".join(amounts)


def _charges(journal, since, end):
    # A rebate can offset a charge in the net totals. Only positive fees identify payments.
    paid = defaultdict(D)
    start = max(journal.started, since)
    for fill in journal.fills:
        if start <= fill["time"] < end:
            fee = D(str(fill["commission"]))
            if fee > 0:
                paid[fill["commissionAsset"]] += fee
    return paid


def demo_report(cfg, now, rates, burn, equity, quote):
    """Two synthetic windows. No exchange client or persistent journal."""
    amount, unit = equity
    buy, sell, qty = quote
    period = (cfg.report_minutes or 5) * MINUTE * 1000
    start = now - 2 * period
    fills = []
    # Unequal windows keep the last interval distinct from the task total.
    for i in range(16):
        cross = cfg.allow_ioc and i in {2, 5, 8, 11, 15}
        close = max(buy / 2, buy - 2 * (sell - buy)) if cross else sell
        offset, index, rounds = (start, i, 9) if i < 9 else (start + period, i - 9, 7)
        legs = (
            (buy, 0, True),
            (sell, 0, True),
            (close, close - buy, not cross),
            (buy, sell - buy, True),
        )
        if cfg.spot:
            legs = (legs[0], legs[2])
        count = len(legs)
        for leg, (price, change, maker) in enumerate(legs):
            volume = price * qty
            fee = round(volume * rates[0 if maker else 1], 8)
            fills.append(
                dict(
                    time=offset + (count * index + leg + 1) * period // (count * rounds + 1),
                    quoteQty=volume,
                    maker=maker,
                    realizedPnl=change * qty,
                    commission=fee,
                    commissionAsset=cfg.unit,
                    fee_usdt=fee,
                )
            )
    journal = SimpleNamespace(started=start, fills=fills, funding=[], completed=16, working=False)
    return report(
        cfg,
        journal,
        now,
        now - period,
        FLAT,
        burn,
        "运行中",
        equity=Equity(amount, amount, unit),
        demo=True,
    )


def report(
    cfg, journal, now, since, inventory, burn, status, *, send=True, equity=None, demo=False
):
    text = summary(
        journal.fills,
        journal.funding,
        now,
        journal.started,
        since,
        cfg.symbol,
        cfg.target_usdt,
        journal.completed,
        journal.working,
        inventory,
        burn,
        status,
        language=cfg.report_language,
        loss_limit=cfg.max_loss_usdt,
        target_hours=cfg.target_hours,
        equity=equity,
        demo=demo,
        spot=cfg.spot,
    )
    if not send or not cfg.wecom_key:
        return emit("", text, send=False)
    fmt = "both" if demo else cfg.report_format
    image = None
    if fmt != "text":
        try:
            from .chart import render

            image = render(
                journal.fills,
                journal.funding,
                journal.started,
                since,
                now,
                cfg.symbol,
                cfg.target_usdt,
                completed=journal.completed,
                status=status,
                loss_limit=cfg.max_loss_usdt,
                target_hours=cfg.target_hours,
                equity=equity,
                demo=demo,
                period=(cfg.report_minutes or 5) * MINUTE * 1000,
                spot_delta=inventory[0] - inventory[1] if cfg.spot else None,
            )
        except Exception:
            if demo:
                raise Halt("模拟图生成失败，请检查绘图依赖") from None
            return emit(cfg.wecom_key, "图片未生成，改发文字。\n" + text)
    sent = emit(cfg.wecom_key, text, send=fmt != "chart")
    if image is None or (demo and not sent):
        return sent
    try:
        notify(cfg.wecom_key, image)
        return True
    except RuntimeError:
        if demo:
            say("模拟图片未确认送达，请检查群机器人与网络。")
            return False
        if fmt == "chart" or not sent:
            return emit(cfg.wecom_key, "图片未送达，改发文字。\n" + text)
        emit(cfg.wecom_key, "图片未送达，请检查绘图依赖及企业微信设置。")
        return sent


class Heartbeat:
    def __init__(self, path, identity, api, cfg, burn):
        self.path, self.identity = path, identity
        self.api, self.cfg, self.burn = api, cfg, burn
        self._last_burn, self._warning = burn, None
        self.since = api.now()
        self.fee_wait = Event()
        self._stop = Event()
        self._thread = Thread(target=self._run, name="report", daemon=True)

    def start(self):
        if self.cfg.report_minutes:
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self):
        period = self.cfg.report_minutes * MINUTE
        next_at = monotonic() + period
        while not self._stop.wait(max(0, next_at - monotonic())):
            self._tick()
            next_at += period
            if next_at <= monotonic():
                next_at = monotonic() + period

    def _wallet_notice(self, wallet, journal, end):
        paid = _charges(journal, self.since, end)
        bnb = wallet.bnb if wallet else None
        low = None if bnb is None else bnb <= 0 or bnb < self.cfg.bnb_min
        cross = wallet.cross_bnb if low else None
        state = (self.burn, low, None if cross is None else cross > 0)
        key = state, frozenset(paid)
        # A quiet window provides no new evidence about the fee currency.
        if self._warning == key or (self._warning and self._warning[0] == state and not paid):
            return
        en = self.cfg.report_language == "en"
        assets = paid.keys() - {"BNB"} if self.cfg.spot else paid.keys() & {"USDT"}
        if self.burn is None or (self.burn and low is None):
            title = "Check BNB status" if en else "BNB 状态待核对"
        elif self.burn and low and self.cfg.spot:
            title = "Low spot BNB" if en else "现货 BNB 不足"
        elif self.burn and low:
            title = "Low futures wallet BNB" if en else "合约钱包 BNB 不足"
        elif self.burn and assets:
            other = " + ".join(sorted(assets))
            title = f"{other} fees in this window" if en else f"本窗含 {other} 扣费"
        elif self._warning or self._last_burn != self.burn:
            title = "BNB status changed" if en else "BNB 状态变化"
            key = None
        else:
            return
        actual = " + ".join(f"{fee:f} {asset}" for asset, fee in sorted(paid.items()))
        if en:
            fees = f"Charged this window · {actual}" if paid else "No charges this window"
        else:
            fees = f"本窗实扣 · {actual}" if paid else "本窗未见扣费"
        details = wallet_text(wallet, self.burn, en=en)
        if emit(self.cfg.wecom_key, f"{self.cfg.symbol} · {title}\n{details}\n{fees}"):
            self._last_burn, self._warning = self.burn, key

    def _tick(self, retry=True):
        try:
            spot = self.cfg.symbol if self.cfg.spot else None
            with closing(
                Journal(self.path, self.identity, self.since, snapshot=True, spot_symbol=spot)
            ) as journal:
                end = self.api.now()
                journal.ingest(self.api, public, force=True)
                inventory = split(journal.spot_delta) if spot else position(self.api)
                try:
                    self.burn = self.api.burn()
                except Exception:
                    self.burn = None
                try:
                    if spot:
                        free = self.api.balances().get("BNB", (D(0), D(0)))[0]
                        wallet = SimpleNamespace(mode="spot", bnb=free, cross_bnb=None)
                    else:
                        wallet = self.api.wallet()
                except Exception:
                    wallet = None
                if self._stop.is_set():
                    return
                ok = report(
                    self.cfg,
                    journal,
                    end,
                    self.since,
                    inventory,
                    self.burn,
                    FEE_WAIT if self.fee_wait.is_set() else "运行中",
                    equity=account_equity(self.api, journal),
                )
                self._wallet_notice(wallet, journal, end)
                if ok:
                    self.since = end
        except Exception as exc:
            if not self._stop.is_set():
                frame, line = list(walk_tb(exc.__traceback__))[-1]
                module = frame.f_globals.get("__name__")
                reason = type(exc).__name__
                if isinstance(exc, ApiError):
                    reason += f"  code={exc.code}"
                elif type(exc) is RuntimeError and module == Journal.__module__:
                    reason = str(exc)
                log.warning("report  %s:%d  %s", frame.f_code.co_qualname, line, reason)
                # An IOC fill can be listed before the trading thread records its orderId.
                if retry:
                    return self._stop.wait(2) or self._tick(False)
                emit(self.cfg.wecom_key, f"{self.cfg.symbol} · 本期报告未完成，成交与敞口待核对。")
