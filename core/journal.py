"""Order journal and fee valuation · 委托账本与手续费折算。"""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing, nullcontext
from decimal import Decimal as D
from decimal import DecimalException
from pathlib import Path

from .exchange import ApiError
from .log import log
from .settings import Halt

MINUTE = 60_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
    id INTEGER PRIMARY KEY CHECK (id = 1), identity TEXT, started INTEGER,
    attempts INTEGER DEFAULT 0, completed INTEGER DEFAULT 0, working INTEGER DEFAULT 0,
    synced INTEGER, anchor INTEGER, funded INTEGER
);
CREATE TABLE IF NOT EXISTS orders (cid TEXT PRIMARY KEY, attempt INTEGER, oid TEXT UNIQUE, row TEXT);
CREATE INDEX IF NOT EXISTS by_attempt ON orders(attempt);
CREATE TABLE IF NOT EXISTS events (kind TEXT, ref TEXT, row TEXT, PRIMARY KEY(kind,ref));
CREATE TABLE IF NOT EXISTS bnb (minute INTEGER PRIMARY KEY, price TEXT, final INTEGER);
CREATE TABLE IF NOT EXISTS equity (
    id INTEGER PRIMARY KEY CHECK (id = 1), amount TEXT NOT NULL, unit TEXT NOT NULL
);
"""


def _closes(bars):
    """A malformed candle must not invalidate other minutes in the response."""
    prices = {}
    if not isinstance(bars, list):
        return prices
    for bar in bars:
        if not isinstance(bar, (list, tuple)) or len(bar) < 7:
            continue
        minute = bar[0]
        if type(minute) is not int or bar[6] != minute + MINUTE - 1:
            continue
        try:
            price = D(str(bar[4]))
        except DecimalException:
            continue
        if price.is_finite() and price > 0:
            prices[minute] = str(price)
    return prices


class Journal:
    def __init__(self, path, identity: str, now: int, *, snapshot=False):
        self.db = sqlite3.connect(":memory:" if snapshot else path)
        try:
            if snapshot:
                uri = Path(path).resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as source:
                    source.backup(self.db, pages=128)
            else:
                self.db.executescript(SCHEMA)
                with self.db:
                    self.db.execute(
                        "INSERT OR IGNORE INTO task(id, identity, started, synced, anchor, funded)"
                        " VALUES(1,?,?,?,?,?)",
                        (identity, now, now, now, now),
                    )
            self._identity = identity
            self._load()
        except Exception:
            self.close()
            raise

    def _load(self):
        state = self.db.execute("SELECT identity, started, attempts, completed, working FROM task")
        owner, self.started, self.attempts, self.completed, active = state.fetchone()
        if owner != self._identity:
            raise RuntimeError("账本与当前任务不匹配")
        self.working = bool(active)
        self.orders = {}
        if active:
            self.orders = {
                cid: json.loads(row)
                for cid, row in self.db.execute(
                    "SELECT cid, row FROM orders WHERE attempt=?", (self.attempts,)
                )
            }
        self.fills, self.funding = [], []
        self._qty = defaultdict(D)
        self._quote = defaultdict(D)
        self._pending = defaultdict(list)
        self.price_gap = False
        self.price_error = None
        self._rates = {m: (p, final) for m, p, final in self.db.execute("SELECT * FROM bnb") if p}
        for kind, row in self.db.execute("SELECT kind, row FROM events ORDER BY rowid"):
            self._record(kind, json.loads(row))

    def _write(self):
        # Manual reconciliation owns one transaction across save, ingest and finish.
        return nullcontext() if self.db.in_transaction else self.db

    def equity_start(self):
        row = self.db.execute("SELECT amount, unit FROM equity WHERE id=1").fetchone()
        return (D(row[0]), row[1]) if row else None

    def anchor_equity(self, amount, unit):
        # Older tasks cannot reconstruct their opening equity from current balances.
        if not self.attempts and not self.working:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO equity VALUES(1,?,?)", (str(amount), unit))

    def begin(self):
        if self.working:
            raise RuntimeError("上一轮尚未结算")
        with self.db:
            self.db.execute("UPDATE task SET working=1, attempts=attempts+1, anchor=synced")
        self.working = True
        self.attempts += 1
        self.orders.clear()

    def save(self, cid: str, row: dict):
        if not self.working:
            raise RuntimeError("当前无在途轮次")
        oid = str(row["orderId"]) if row["orderId"] else None
        old = self.orders.get(cid, {}).get("orderId")
        if old and str(old) != oid:
            raise RuntimeError("订单号与在途记录不符")
        verb = "INSERT INTO orders VALUES (?,?,?,?)"
        if cid in self.orders:
            verb += " ON CONFLICT(cid) DO UPDATE SET oid=excluded.oid, row=excluded.row"
        with self._write():
            self.db.execute(verb, (cid, self.attempts, oid, json.dumps(row)))
        self.orders[cid] = dict(row)

    def _record(self, kind, row):
        if kind == "income":
            self.funding.append(row)
            return
        self._qty[str(row["orderId"])] += D(row["qty"])
        self._quote[str(row["orderId"])] += D(row.get("quoteQty", "0"))
        asset = row["commissionAsset"]
        row["fee_usdt"] = row["commission"] if asset == "USDT" else None
        if not D(row["commission"]):
            row["fee_usdt"] = "0"
        elif asset == "BNB":
            minute = row["time"] // MINUTE * MINUTE
            price, final = self._rates.get(minute, (None, False))
            if price:
                row["fee_usdt"] = str(D(row["commission"]) * D(price))
            if not final:
                self._pending[minute].append(len(self.fills))
        self.fills.append(row)

    @property
    def priced_count(self):
        """Only the prefix preceding the first provisional BNB fee is stable."""
        return min((indices[0] for indices in self._pending.values()), default=len(self.fills))

    def ingest(self, client, public, force=False):
        self._ingest(client, public, force, manual=False)

    def _ingest(self, client, public, force, *, manual):
        end = client.now()
        synced, anchor, funded = self.db.execute(
            "SELECT synced, anchor, funded FROM task"
        ).fetchone()
        if end < synced:
            raise RuntimeError("交易所时间回退")
        left = max(self.started, synced - MINUTE)
        if manual or (self.working and not self.matched()):
            left = min(left, anchor)
        ranges = [("userTrades", left)]
        if force or funded == self.started or end - funded >= MINUTE:
            ranges.append(("income", max(self.started, funded - 10 * MINUTE)))
            funded = end
        fresh = []
        with self._write():
            for kind, start in ranges:
                rows = client.history(kind, start, end)
                if manual and kind == "userTrades":
                    rows = list(rows)
                    self._manual_orders(client.symbol, rows, anchor, end)
                for row in rows:
                    if type(row["time"]) is not int or not start <= row["time"] < end:
                        raise RuntimeError("回报时间越界")
                    if kind == "userTrades":
                        oid = str(row["orderId"])
                        if not self.db.execute(
                            "SELECT 1 FROM orders WHERE oid=?", (oid,)
                        ).fetchone():
                            raise RuntimeError("发现任务外成交或未确认委托，请核对账户")
                        qty, value = D(row["qty"]), D(row["quoteQty"])
                        if (
                            not qty.is_finite()
                            or qty <= 0
                            or not value.is_finite()
                            or value <= 0
                            or type(row["maker"]) is not bool
                            or not D(row["realizedPnl"]).is_finite()
                            or not D(row["commission"]).is_finite()
                            or not isinstance(row["commissionAsset"], str)
                            or not row["commissionAsset"]
                        ):
                            raise Halt("成交数量、金额、角色或费用无效")
                        ref = row["id"]
                    else:
                        if (
                            (manual and row["symbol"] != client.symbol)
                            or row["incomeType"] != "FUNDING_FEE"
                            or row["asset"] != "USDT"
                            or not D(row["income"]).is_finite()
                        ):
                            raise Halt("资金费记录异常")
                        ref = row["tranId"]
                    inserted = self.db.execute(
                        "INSERT OR IGNORE INTO events VALUES(?,?,?)",
                        (kind, str(ref), json.dumps(row)),
                    )
                    if inserted.rowcount:
                        fresh.append((kind, row.copy()))
            self.db.execute("UPDATE task SET synced=?, funded=?", (end, funded))
        for kind, row in fresh:
            self._record(kind, row)
        # Reuse the first quote within a minute. A closed minute still needs its close.
        due = any(m not in self._rates or m + MINUTE <= end for m in self._pending)
        if force or self.price_gap or due:
            self.price_fees(public, end)

    def _manual_orders(self, symbol, trades, anchor, end):
        """Admit only later closing fills that exactly offset this attempt, leg by leg."""
        close = {"LONG": "SELL", "SHORT": "BUY"}
        own = {str(o["orderId"]): o for o in self.orders.values() if o["orderId"]}
        fetched = defaultdict(D)
        remaining = dict.fromkeys(close, D(0))
        latest = None
        manual = defaultdict(list)
        seen = {}
        for row in trades:
            ref, oid = str(row["id"]), str(row["orderId"])
            if not all(i.isascii() and i.isdecimal() and i[0] != "0" for i in (ref, oid)):
                raise Halt("复核成交编号或订单号无效")
            if ref in seen:
                if row != seen[ref]:
                    raise Halt("同一成交编号的回报不一致")
                continue
            seen[ref] = row
            saved = self.db.execute(
                "SELECT row FROM events WHERE kind='userTrades' AND ref=?", (ref,)
            ).fetchone()
            if saved:
                if json.loads(saved[0]) != row:
                    raise Halt("复核成交与已入账记录不一致")
                if oid not in own:
                    continue  # Already settled in the lookback window.
            side, ps = row["side"], row["positionSide"]
            qty, price, value = D(row["qty"]), D(row["price"]), D(row["quoteQty"])
            if (
                row["symbol"] != symbol
                or type(row["time"]) is not int
                or not anchor <= row["time"] < end
                or side not in {"BUY", "SELL"}
                or ps not in close
                or ("buyer" in row and row["buyer"] is not (side == "BUY"))
                or any(not n.is_finite() or n <= 0 for n in (qty, price, value))
                or abs(qty * price - value) > D("0.000001")
                or type(row["maker"]) is not bool
                or not D(row["realizedPnl"]).is_finite()
                or not D(row["commission"]).is_finite()
                or row["commissionAsset"] not in {"USDT", "BNB"}
            ):
                raise Halt("复核成交的时间、合约、方向、金额或手续费异常")
            if oid in own:
                order = own[oid]
                if side != order["side"] or ps != order["positionSide"]:
                    raise Halt("本轮成交方向与委托不一致")
                fetched[oid] += qty
                remaining[ps] += -qty if side == close[ps] else qty
                latest = max(latest or 0, row["time"])
            else:
                if side != close[ps] or (manual[oid] and manual[oid][0]["positionSide"] != ps):
                    raise Halt("发现非纯平仓的任务外成交")
                manual[oid].append(row)
                remaining[ps] -= qty
        if any(fetched[oid] != D(o["executedQty"]) for oid, o in own.items()):
            raise Halt("本轮委托成交明细不完整或数量不符")
        if not manual or latest is None or any(remaining.values()):
            raise Halt("本轮程序成交与人工平仓数量未逐侧核平")
        for oid, rows in manual.items():
            if self.db.execute("SELECT 1 FROM orders WHERE oid=?", (oid,)).fetchone():
                raise Halt("人工平仓订单号与历史委托冲突")
            if min(row["time"] for row in rows) <= latest:
                raise Halt("人工平仓必须晚于本轮最后一笔程序成交")
            qty = sum(D(row["qty"]) for row in rows)
            value = sum(D(row["quoteQty"]) for row in rows)
            # Local aggregate of executed fills. The exchange client ID is unknown.
            self.save(
                "manual:" + oid,
                dict(
                    manual=True,
                    orderId=oid,
                    status="FILLED",
                    ioc=False,
                    side=rows[0]["side"],
                    positionSide=rows[0]["positionSide"],
                    qty=str(qty),
                    price=str(value / qty),
                    executedQty=str(qty),
                    cumQuote=str(value),
                ),
            )

    def reconcile_manual(self, client, public, verify_flat):
        """Reconcile a manually flattened attempt without submitting or canceling orders."""
        if not self.working:
            return 0
        before = len(self.orders)
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                active = self.db.execute("SELECT attempts, working FROM task").fetchone()
                if active != (self.attempts, 1):
                    self._load()
                    if not self.working:
                        return 0
                    raise Halt("待复核轮次已变化，请重新检查")
                self._ingest(client, public, True, manual=True)
                if not self.matched():
                    raise Halt("复核未能匹配本轮全部委托的数量和成交额")
                if self.price_gap or any(f["fee_usdt"] is None for f in self.fills):
                    raise Halt("复核手续费尚未折算")
                count = len(self.orders) - before
                verify_flat()
                self.finish()
                return count
        except BaseException as exc:
            self._load()
            if isinstance(exc, (DecimalException, KeyError, ValueError, TypeError)):
                raise Halt("复核成交记录格式异常") from None
            if type(exc) is RuntimeError and str(exc) in {"交易所时间回退", "回报时间越界"}:
                raise Halt(str(exc)) from None
            raise

    def price_fees(self, public, end):
        """Keep same-minute estimates for reporting. A failed refresh blocks entry."""
        self.price_gap = False
        self.price_error = None
        minutes = sorted(m for m in self._pending if m < end)
        i = 0
        while i < len(minutes):
            start = minutes[i]
            right = min(end, start + 500 * MINUTE)
            issue = "missing candle"
            try:
                bars = public(
                    "/fapi/v1/klines",
                    symbol="BNBUSDT",
                    interval="1m",
                    startTime=start,
                    endTime=right - 1,
                    limit=(right - start + MINUTE - 1) // MINUTE,
                )
            except (ApiError, OSError) as exc:
                bars = []
                issue = type(exc).__name__
                if isinstance(exc, ApiError):
                    if exc.code is not None:
                        issue += f" {exc.code}"
                    if not exc.transient_read:
                        self.price_error = exc
            prices = _closes(bars)
            with self._write():
                while i < len(minutes) and minutes[i] < right:
                    minute = minutes[i]
                    i += 1
                    price = prices.get(minute)
                    if price is None:
                        self.price_gap = True
                        log.warning("BNBUSDT  minute=%s  %s", minute, issue)
                        continue
                    final = minute + MINUTE <= end
                    self.db.execute(
                        "INSERT OR REPLACE INTO bnb VALUES (?,?,?)", (minute, price, final)
                    )
                    self._rates[minute] = (price, final)
                    for index in self._pending[minute]:
                        row = self.fills[index]
                        row["fee_usdt"] = str(D(row["commission"]) * D(price))
                    if final:
                        del self._pending[minute]
            if self.price_error:
                return

    def matched(self) -> bool:
        return all(
            D(o["executedQty"]) == self._qty.get(str(o["orderId"]), D(0))
            and (
                "cumQuote" not in o
                or abs(D(o["cumQuote"]) - self._quote.get(str(o["orderId"]), D(0))) <= D("0.000001")
            )
            for o in self.orders.values()
        )

    def finish(self):
        if not self.working or not self.matched():
            raise RuntimeError("本轮尚未对账")
        count = int(any(D(o["executedQty"]) > 0 for o in self.orders.values()))
        with self._write():
            self.db.execute("UPDATE task SET working=0, completed=completed+?", (count,))
        self.completed += count
        self.working = False
        self.orders.clear()

    def close(self):
        self.db.close()
