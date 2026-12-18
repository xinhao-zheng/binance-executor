"""Fill accounting and WeCom delivery · 成交核算与企业微信投递。"""

import base64
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from http.client import HTTPException
from math import ceil
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .settings import loss_threshold

LOCAL = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
ACTIVE = {"运行中", "运行", "做市中", "running", "active"}
FEE_WAIT = "暂停开仓 · 等待 BNB 折算"
FORECAST_STATES = ACTIVE | {FEE_WAIT.lower(), "异常停止", "收到停止信号", "stopped", "error"}
REPORT_STATES = {
    FEE_WAIT: "PAUSED · BNB PRICING",
    "净损耗触发停机": "LOSS LIMIT",
    "达到成交额目标": "TARGET REACHED",
    "连续吃单触发停机": "TAKER LIMIT",
    "达到尝试上限": "ATTEMPT LIMIT",
    "收到停止信号": "STOPPED",
    "市价收尾后停止": "STOPPED · MARKET EXIT",
    "剩余额低于最小一轮": "BELOW MINIMUM SIZE",
    "恢复检查完成，已停止": "RECOVERY COMPLETE",
    "异常停止": "STOPPED · ERROR",
}


def _amount(value):
    result = D(str(value))
    if not result.is_finite():
        raise ValueError("金额无效")
    return result


@dataclass(frozen=True, slots=True)
class Equity:
    start: D | None
    current: D | None
    unit: str

    @property
    def delta(self) -> D | None:
        if self.start is None or self.current is None:
            return None
        return self.current - self.start

    def amounts(self, en=True):
        missing = "Unavailable" if en else "暂不可用"
        change = self.delta
        return (
            f"{self.start:,.2f}" if self.start is not None else missing,
            f"{self.current:,.2f}" if self.current is not None else missing,
            f"{change:+,.2f}" if change is not None else missing,
        )

    def render(self, en=True, *, spot=False):
        start, current, change = self.amounts(en)
        if en:
            name = "Pair value" if spot else "Account equity"
            return f"{name} · {self.unit} · Current {current}\nStart {start} · Change {change}"
        name = "交易对资产价值" if spot else "账户净值"
        return f"{name} · {self.unit} · 当前 {current}\n启动时 {start} · 变动 {change}"


@dataclass(slots=True)
class Totals:
    volume: D = D(0)
    maker: D = D(0)
    count: int = 0
    pnl: D = D(0)
    funding: D = D(0)
    fees: D | None = D(0)
    assets: dict[str, D] = field(default_factory=lambda: defaultdict(D))

    @property
    def net(self) -> D | None:
        return None if self.fees is None else self.pnl + self.funding - self.fees

    def render(self, language="zh", spot_quote=None):
        ratio = "—"
        if self.volume:
            pct = self.maker * 100 / self.volume
            ratio = f"{pct:.2f}% / {100 - pct:.2f}%"
        quote = spot_quote or "USDT"
        raw = " + ".join(f"{v:f} {a}" for a, v in sorted(self.assets.items())) or f"0 {quote}"
        estimate = bool(self.assets.keys() - {quote})
        en = language == "en"
        unit = quote if en or spot_quote else "U"
        pending = "Pending" if en else "待折算"
        if self.fees is None:
            raw += " · Pending" if en else " · 折算待补"
        elif estimate:
            if en:
                raw = f"≈ {self.fees:.6f} {unit}\n{raw}"
            else:
                raw += f" · 折合 ≈{self.fees:.6f} {unit}"
        prefix = ("≈ " if en else "≈") if estimate else ""
        net = pending if self.net is None else f"{prefix}{self.net:+.6f} {unit}"
        if self.net is not None and self.volume:
            net += (" · Net cost " if en else " · 净损耗率 ") + f"{-self.net / self.volume:.4%}"
        if en:
            fills = "fill" if self.count == 1 else "fills"
            funding = "" if spot_quote else f" · Funding {self.funding:+.6f}"
            label = "Trading P&L" if spot_quote else "Realized"
            return (
                f"{self.volume:,.2f} {unit} · {self.count:,} {fills}\n"
                f"Maker / Taker  {ratio}\n"
                f"Fees  {raw}\n"
                f"{label} {self.pnl:+.6f}{funding}\n"
                f"Net P&L  {net}"
            )
        funding = "" if spot_quote else f" · 资金费 {self.funding:+.6f} U"
        label = "交易盈亏" if spot_quote else "已实现"
        return (
            f"{self.volume:,.2f} {unit} · {self.count} 笔 · 挂 / 吃 {ratio}\n"
            f"手续费 {raw}\n"
            f"{label} {self.pnl:+.6f} {unit}{funding} · 净额 {net}"
        )


def totals(fills, funding, *, base=None) -> Totals:
    result = Totals() if base is None else replace(base, assets=base.assets.copy())
    for row in fills:
        qty = _amount(row["quoteQty"])
        if qty <= 0 or type(row["maker"]) is not bool:
            raise ValueError("成交额或成交角色无效")
        result.volume += qty
        result.maker += qty * row["maker"]
        result.count += 1
        result.pnl += _amount(row["realizedPnl"])
        fee = _amount(row["commission"])
        if fee:
            asset = row["commissionAsset"]
            result.assets[asset] += fee
            value = row.get("fee_usdt", fee if asset == "USDT" else None)
            if value is None:
                result.fees = None
            elif result.fees is not None:
                result.fees += _amount(value)
    for row in funding:
        if row["asset"] != "USDT" or row["incomeType"] != "FUNDING_FEE":
            raise ValueError("资金费单位或类型无效")
        result.funding += _amount(row["income"])
    return result


def _stamp(ms):
    return datetime.fromtimestamp(ms // 1000, LOCAL).strftime("%m-%d %H:%M:%S")


def _duration(seconds):
    minutes, secs = divmod(seconds, 60)
    hours, mins = divmod(minutes, 60)
    days, hrs = divmod(hours, 24)
    units = ((days, "d"), (hrs, "h"), (mins, "m"), (secs, "s"))
    return " ".join(f"{n}{unit}" for n, unit in units if n) or "0s"


@dataclass(frozen=True, slots=True)
class Projection:
    minutes: int
    finish: str
    cost: D | None

    @property
    def duration(self):
        return _duration(self.minutes * 60)

    def amount(self, en=True):
        if self.cost is None:
            return "Pending" if en else "待折算"
        if self.cost < 0:
            return f"Gain {-self.cost:,.2f}" if en else f"净赚 {-self.cost:,.2f}"
        return f"Cost {self.cost:,.2f}" if en else f"净损耗 {self.cost:,.2f}"


def projections(window, total, now, started, since, target, completed, status):
    """Apply each observed rate only to the volume still outstanding."""
    remaining = target - total.volume
    if status.lower() not in FORECAST_STATES or completed < 2 or remaining <= 0 or now <= started:
        return None, None

    def estimate(sample, start):
        if not sample.volume or start >= now:
            return None
        minutes = ceil(remaining * (now - start) / (sample.volume * 60_000))
        try:
            finish = datetime.fromtimestamp(now / 1000, LOCAL) + timedelta(minutes=minutes)
            stamp = finish.strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            stamp = "—"
        cost = None
        if total.net is not None and sample.net is not None:
            cost = -total.net - remaining * sample.net / sample.volume
        return Projection(minutes, stamp, cost)

    return estimate(window, max(started, since)), estimate(total, started)


def above_limit(estimates, limit):
    return limit is not None and any(
        item and item.cost is not None and item.cost >= limit for item in estimates
    )


@dataclass(frozen=True, slots=True)
class Plan:
    hours: int
    planned: D
    filled: D
    required: D | None

    @property
    def gap(self):
        return round(self.filled - self.planned, 2)

    def direction(self, en=True):
        if self.gap < 0:
            return "Behind" if en else "落后"
        if self.gap > 0:
            return "Ahead" if en else "领先"
        return "On pace" if en else "进度正常"

    def render(self, en=True, unit=None):
        unit = unit or ("USDT" if en else "U")
        title = f"{self.hours}H PLAN" if en else f"{self.hours} 小时计划"
        if self.required is None:
            return title + (" · Elapsed" if en else " · 计划时间已到")
        gap = self.direction(en)
        if self.gap:
            gap += f" {abs(self.gap):,.2f} {unit}"
        if en:
            return (
                f"{title} · By now {self.planned:,.2f} {unit} · Filled {self.filled:,.2f} {unit}\n"
                f"{gap} · Required {self.required:,.2f} {unit}/h"
            )
        return (
            f"{title} · 应成交 {self.planned:,.2f} {unit} · 已成交 {self.filled:,.2f} {unit}\n"
            f"{gap} · 剩余需 {self.required:,.2f} {unit}/小时"
        )


def progress(now, started, target, hours, filled, status) -> Plan | None:
    """Wall-clock plan from task start, including pauses and empty windows."""
    if hours <= 0 or target <= 0 or target <= filled or status.lower() not in FORECAST_STATES:
        return None
    duration = hours * HOUR_MS
    elapsed = max(0, now - started)
    if elapsed >= duration:
        return Plan(hours, target, filled, None)
    planned = D(target) * elapsed / duration
    required = max(D(0), target - filled) * HOUR_MS / (duration - elapsed)
    return Plan(hours, planned, filled, required)


def summary(
    fills: list[dict],
    funding: list[dict],
    now: int,
    started: int,
    since: int,
    symbol: str,
    target: D,
    completed: int,
    working: bool,
    inventory: tuple[D, D],
    burn: bool | None,
    status: str,
    *,
    language: str = "zh",
    loss_limit: D | None = None,
    target_hours: int = 0,
    equity: Equity | None = None,
    demo: bool = False,
    spot: bool = False,
) -> str:
    def period(start):
        return totals(
            (row for row in fills if start <= int(row["time"]) < now),
            (row for row in funding if start <= int(row["time"]) < now),
        )

    window, total = period(max(started, since)), period(started)
    recent, overall = projections(window, total, now, started, since, target, completed, status)
    long, short = map(abs, inventory)
    remaining = max(D(0), target - total.volume)
    rounds = completed + int(working)
    en = language == "en"
    quote = symbol[-4:] if spot else None
    unit = quote or ("USDT" if en else "U")
    heading = ""
    if demo:
        heading = "SIMULATION · NO LIVE ORDERS\n" if en else "模拟交易 · 未发送实盘订单\n"
        source = "Equity" if en else "净值"
        if spot:
            source = "Pair value" if en else "交易对资产价值"
        heading += (
            f"Read-only check passed · {source} read once · Fills and projections simulated\n"
            if en
            else f"只读自检通过 · {source}实读一次 · 成交及预测均为模拟\n"
        )
    balance = f"{equity.render(en, spot=spot)}\n\n" if equity is not None else ""
    active = status.lower() in ACTIVE
    forecast = "ETA unavailable" if en else "剩余时间与轮数暂不估算"
    if target > 0 and remaining == 0:
        forecast = "Target reached" if en else "成交额已达标"
    elif overall:
        left = ceil(remaining * rounds / total.volume)
        if en:
            noun = "round" if left == 1 else "rounds"
            forecast = f"ETA {overall.duration} · ≈ {left:,} {noun} left"
            condition = "IF UNINTERRUPTED" if active else "IF RESUMED AT REPORT TIME"
            forecast += f"\n\nAT TARGET · {condition} · UTC+8"
        else:
            hours, mins = divmod(overall.minutes, 60)
            days, hrs = divmod(hours, 24)
            duration = " ".join(
                f"{n} {unit}" for n, unit in ((days, "天"), (hrs, "小时"), (mins, "分钟")) if n
            )
            forecast = f"预计还需 {duration} · 约 {left:,} 轮（按累计均速与轮均额）"
            condition = "假设持续运行" if active else "假设在报告时刻恢复"
            forecast += f"\n\n预计达标时间与全程净损耗 · {condition} · UTC+8"
        for name, item in (
            ("Window" if en else "本窗", recent),
            ("Total" if en else "累计", overall),
        ):
            if item:
                forecast += f"\n{name}  {item.finish} · {item.amount(en)}"
                if item.cost is not None:
                    forecast += f" {unit}"
            else:
                forecast += f"\n{name}  —"
        if above_limit((recent, overall), loss_limit):
            forecast += (
                f"\nProjected cost meets or exceeds the {loss_limit:,.2f} {unit} loss limit"
                if en
                else f"\n预计净损耗达到或超过 {loss_limit:,.2f} {unit} 停机线"
            )
    plan = progress(now, started, target, target_hours, total.volume, status)
    if plan:
        forecast = f"{plan.render(en, unit)}\n{forecast}"
    if loss_limit is not None and remaining > 0 and status.lower() in FORECAST_STATES:
        limit = loss_threshold(loss_limit, target, total.volume)
        if limit < loss_limit:
            limits = (
                f"Loss limit · Current {limit:,.2f} / Task {loss_limit:,.2f} {unit}"
                if en
                else f"净损耗线 · 当前 {limit:,.2f} / 全程 {loss_limit:,.2f} {unit}"
            )
            forecast = f"{limits}\n{forecast}"
    mixed = not demo and burn and window.assets.get(quote or "USDT", 0) > 0
    if spot:
        label = "Inventory change" if en else "库存变化"
        exposure = f"{label} {long - short:+f} {symbol[:-4]}"
        symbol += " · SPOT" if en else " · 现货"
    elif en:
        exposure = f"Long {long:f} · Short {short:f} · Exposure {long - short:+f}"
    else:
        exposure = f"多 {long:f} · 空 {short:f} · 净敞口 {long - short:+f}"
    if en:
        state = "RUNNING" if active else REPORT_STATES.get(status, "STOPPED")
        if demo:
            state = "SAMPLE REPORT"
        discount = {True: "on", False: "off", None: "unknown"}[burn]
        if mixed:
            discount += f" · {unit} fees in this window"
        noun = "round" if completed == 1 else "rounds"
        phase = f"Round {rounds:,} in progress" if working else f"{completed:,} {noun} complete"
        seconds = round((now - since) / 1000)
        elapsed = f"{seconds // 60} MIN" if seconds % 60 == 0 else _duration(seconds).upper()
        return (
            f"{heading}{symbol} · {state} · {_stamp(now)} UTC+8\n\n"
            f"{balance}"
            f"LAST {elapsed} · {window.render('en', quote)}\n\n"
            f"TOTAL · {total.render('en', quote)}\n\n"
            f"Target {target:,.2f} {unit}\nRemaining {remaining:,.2f} {unit}\n"
            f"{phase}\n{forecast}\n\n"
            f"{exposure}\n"
            f"BNB fee switch {discount}"
        )
    if demo:
        status = "单次预览"
    discount = {True: "开", False: "关", None: "未知"}[burn]
    if mixed:
        discount += f" · 本窗含 {quote or 'USDT'} 扣费"
    phase = f"第 {rounds} 轮进行中" if working else f"已完成 {completed} 轮"
    return (
        f"{heading}{symbol} · {status} · {_stamp(now)} UTC+8\n"
        f"{balance}"
        f"本窗自 {_stamp(since)} · {window.render('zh', quote)}\n\n"
        f"累计自 {_stamp(started)} · {total.render('zh', quote)}\n\n"
        f"目标 {target:,.2f} {unit} · 剩余 {remaining:,.2f} {unit} · {phase}\n{forecast}\n"
        f"{exposure} · BNB 抵扣开关 {discount}"
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def notify(key, content):
    if not key:
        return
    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?" + urlencode({"key": key})
    if isinstance(content, bytes):
        if len(content) > 2 * 1024 * 1024:
            raise RuntimeError("图片超过企业微信限制")
        kind = "image"
        payload = {
            "base64": base64.b64encode(content).decode("ascii"),
            "md5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
        }
    else:
        if len(content.encode("utf-8")) > 2048:
            raise RuntimeError("文字超过企业微信限制")
        kind, payload = "text", {"content": content}
    body = json.dumps({"msgtype": kind, kind: payload}, ensure_ascii=False)
    data = body.encode("utf-8")
    req = Request(url, data, {"Content-Type": "application/json"})  # noqa: S310 — fixed HTTPS host
    try:
        with build_opener(_NoRedirect()).open(req, timeout=4) as response:
            result = json.load(response)
            if isinstance(result, dict) and result.get("errcode") == 0:
                return
    except (OSError, HTTPException, ValueError):
        pass
    raise RuntimeError("企业微信未确认收件")
