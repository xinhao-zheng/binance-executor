"""Execution charts · 成交与盈亏图表。"""

from bisect import bisect_right
from datetime import datetime
from decimal import Decimal as D
from io import BytesIO
from math import isfinite, nan

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import MaxNLocator

from .reporting import (
    ACTIVE,
    LOCAL,
    REPORT_STATES,
    Equity,
    above_limit,
    progress,
    projections,
    totals,
)
from .settings import BPS, loss_threshold

BG, PANEL, GRID = "#0B0E1A", "#101529", "#2A3150"
WHITE, TEXT, MUTED = "#F2F5FC", "#B8C5E0", "#96A6C5"
CYAN, MINT, PINK, RED = "#00E5F2", "#54DCAD", "#E892C6", "#FF758A"
MONO = "DejaVu Sans Mono"


def _series(fills, funding, start, end):
    # Right-edge sampling keeps each fill at or after its timestamp.
    bins = {}
    step = max(1, (end - start + 479) // 480)
    for i, rows in enumerate((fills, funding)):
        for row in rows:
            t = min(end, start + ((int(row["time"]) - start) // step + 1) * step)
            bins.setdefault(t, ([], []))[i].append(row)
    maker = taker = gross = net = D(0)
    points = [(start, 0, 0, 0, 0)]
    for t in sorted(bins):
        delta = totals(*bins[t])
        maker += delta.maker
        taker += delta.volume - delta.maker
        gross += delta.pnl
        net = net + delta.net if net is not None and delta.net is not None else None
        points.append(
            (
                t,
                float(maker),
                float(taker),
                float(gross),
                float(net) if net is not None else float("nan"),
            )
        )
    points.append((end, *points[-1][1:]))
    return tuple(zip(*points))


def _pulse(fills, funding, started, since, now, period):
    """Net cost of each report window in basis points, placed at the window close."""
    edges = [now, max(started, since)]
    while edges[-1] > started:
        edges.append(max(started, edges[-1] - period))
    edges.reverse()
    groups = [([], []) for _ in edges[1:]]
    for i, rows in enumerate((fills, funding)):
        for row in rows:
            groups[bisect_right(edges, int(row["time"])) - 1][i].append(row)
    rates = []
    for group in groups:
        acc = totals(*group)
        live = acc.volume and acc.net is not None
        rates.append(float(-acc.net * BPS / acc.volume) if live else nan)
    return edges[1:], rates


def _bounds(rates, *anchors):
    """Frame the usual band. An isolated spike may leave the panel."""
    values = sorted(v for v in rates if isfinite(v))
    trim = len(values) // 20
    band = [*values[trim : trim + 1], *values[len(values) - 1 - trim :][:1], *anchors]
    low, high = min(band, default=0.0), max(band, default=0.0)
    pad = (high - low) * 0.3 or 1.0
    return low - pad, high + pad


def _stamp(ms, fmt):
    return datetime.fromtimestamp(ms / 1000, LOCAL).strftime(fmt)


def _window(ms):
    seconds = max(0, round(ms / 1000))
    if seconds < 60:
        return f"{seconds} SEC"
    if seconds < 3600:
        minutes, remainder = divmod(seconds, 60)
        return f"{minutes} MIN" + (f" {remainder} SEC" if remainder else "")
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours} H" + (f" {minutes} MIN" if minutes else "")


def _rows(acc, unit="USDT", inventory=None):
    share = acc.maker / acc.volume if acc.volume else None
    estimate = "≈ " if acc.assets.keys() - {unit} else ""
    return (
        f"{acc.volume:,.2f}",
        f"{share:.2%} / {1 - share:.2%}" if share is not None else "—",
        f"{acc.pnl:+,.6f}",
        f"{estimate}{acc.fees:,.6f}" if acc.fees is not None else "Pending",
        inventory if inventory is not None else f"{acc.funding:+,.6f}",
        f"{estimate}{acc.net:+,.6f}" if acc.net is not None else "Pending",
    )


def _axis(fig, bottom, start, end, *, height=0.158, timeline=False):
    ax = fig.add_axes((0.137, bottom, 0.81, height), facecolor=PANEL)
    ax.set_xlim(start, end)
    ticks = [start + (end - start) * i // 4 for i in range(5)]
    fmt = "%m-%d %H:%M" if end - start >= 86_400_000 else "%H:%M:%S"
    labels = [_stamp(t, fmt) for t in ticks] if timeline else []
    if len(set(labels)) < len(labels):
        labels = []
    ax.set_xticks(ticks, labels, fontsize=10)
    if labels:
        ax.get_xticklabels()[-1].set_ha("right")
        ax.get_xticklabels()[0].set_ha("left")
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
    ax.yaxis.set_major_formatter(lambda n, _: f"{n:.3g}" if abs(n) < 1000 else f"{n / 1000:g}k")
    ax.tick_params(colors=MUTED, length=0, pad=8, labelsize=10)
    ax.spines[:].set_visible(False)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color=GRID, lw=0.65, alpha=0.7)
    return ax


def render(
    fills,
    funding,
    started,
    since,
    now,
    symbol,
    target,
    *,
    demo=False,
    completed=0,
    status="running",
    loss_limit=None,
    target_hours=0,
    equity: Equity | None = None,
    period=300_000,
    spot_delta: D | None = None,
) -> bytes:
    """Use the same half-open intervals and fee valuations as the text report."""
    spot = spot_delta is not None
    unit = symbol[-4:] if spot else "USDT"
    fills, funding = (
        [r for r in rows if started <= int(r["time"]) < now] for rows in (fills, funding)
    )
    total = totals(fills, funding)
    window = totals(*([r for r in rows if int(r["time"]) >= since] for rows in (fills, funding)))
    estimates = projections(window, total, now, started, since, target, completed, status)
    projected = estimates[1] is not None
    volume_y, pnl_y, height = (0.424, 0.222, 0.139) if projected else (0.474, 0.243, 0.158)
    # Keep the 13-inch report at its original size. The equity row extends it upward
    # and the rate panel extends it downward by one panel pitch.
    lift = volume_y - pnl_y
    extra = 1 if equity is not None else 0
    scale = 13 / (13 * (1 + lift) + extra)
    fig = Figure(figsize=(10, 13 * (1 + lift) + extra), dpi=120, facecolor=BG)
    canvas = FigureCanvasAgg(fig)

    def label(x, y, text, size, color=TEXT, *, right=False, bold=False, mono=False):
        fig.text(
            x,
            (y + lift) * scale,
            text,
            fontsize=size,
            color=color,
            fontfamily=MONO if mono else "DejaVu Sans",
            fontweight="bold" if bold else "normal",
            ha="right" if right else "left",
            va="center",
        )

    def rule(y, color=GRID, width=1, height=0.001):
        fig.add_artist(
            Rectangle(
                (0.05, (y + lift) * scale), 0.9 * width, height * scale, color=color, linewidth=0
            )
        )

    header = 0.956 + extra / 13
    title = f"{symbol} · SPOT" if spot else symbol
    label(0.05, header, title, min(25, 380 / max(1, len(title))), WHITE, bold=True)
    active = status.lower() in ACTIVE
    if demo or not active:
        state = "SIMULATION" if demo else REPORT_STATES.get(status, "STOPPED")
        color = MINT if state == "TARGET REACHED" else PINK
        label(0.95, header + 0.011, state, 11, color, right=True, bold=True)
    label(
        0.95,
        header - 0.014 if demo or not active else header,
        _stamp(now, "%Y-%m-%d  %H:%M:%S  UTC+8"),
        11.5,
        MUTED,
        right=True,
        mono=True,
    )

    if equity is not None:
        start, current, change = equity.amounts()
        delta = equity.delta
        ink = TEXT if not delta else MINT if delta > 0 else RED
        label(0.05, 0.984, "Pair value" if spot else "Account equity", 14.5, WHITE, bold=True)
        label(0.05, 0.956, equity.unit, 12, MUTED, bold=True)
        for x, title, amount, color in (
            (0.468, "Start", start, TEXT),
            (0.715, "Current", current, WHITE),
            (0.95, "Change", change, ink),
        ):
            prominent = title == "Current"
            size = min(17 if prominent else 14, 250 / len(amount))
            label(x, 0.984, title, 12, MUTED, right=True, bold=True)
            label(x, 0.956, amount, size, color, right=True, bold=prominent, mono=True)
        rule(0.93)

    fraction = total.volume / D(str(target)) if target else D(0)
    goal = f"{target:,.2f}".removesuffix(".00") if target else "—"
    volume = f"{total.volume:,.2f} / {goal} {unit}"
    label(0.05, 0.900, volume, min(16, 520 / len(volume)), WHITE, mono=True)
    label(0.95, 0.900, f"{fraction:.2%}" if target else "—", 17, CYAN, right=True, mono=True)
    rule(0.874, height=0.003)
    rule(0.874, CYAN, float(min(fraction, 1)), 0.003)

    title_y, row_y, gap = (0.838, 0.798, 0.035) if projected else (0.816, 0.768, 0.046)
    plan = progress(now, started, target, target_hours, total.volume, status)
    if plan:
        if plan.required is None:
            label(0.05, 0.845, plan.render(), 13, MUTED, bold=True)
        else:
            color = RED if plan.gap < 0 else MINT
            for x, title, value, ink in (
                (0.05, f"{plan.hours}H PLAN", plan.planned, WHITE),
                (0.412, "FILLED", plan.filled, WHITE),
                (0.655, plan.direction().upper(), abs(plan.gap), color),
                (0.95, f"REQUIRED · {unit}/h", plan.required, WHITE),
            ):
                amount = f"{value:,.2f}"
                label(x, 0.855, title, 11.5, MUTED, right=x > 0.05, bold=True)
                label(x, 0.832, amount, min(14, 198 / len(amount)), ink, right=x > 0.05, mono=True)
        title_y, row_y, gap = (0.797, 0.763, 0.028) if projected else (0.79, 0.747, 0.042)
    label(0.05, title_y, unit, 12, MUTED, bold=True)
    balance = f"Δ {symbol[:-4]}" if spot else "Funding"
    pnl = "Trading" if spot else "Realized"
    names = ("Volume", "Maker / Taker", f"{pnl} P&L", "Fees", balance, "Net P&L")
    for i, name in enumerate(names):
        label(0.05, row_y - i * gap, name, 14.5, WHITE if i == 5 else TEXT, bold=i == 5)
    rule(row_y + 0.020)
    rule(row_y - 4.5 * gap)
    for x, title, acc in ((0.578, _window(now - since), window), (0.95, "TOTAL", total)):
        label(x, title_y, title, 12, MUTED, right=True, bold=True)
        inventory = None
        if spot:
            inventory = f"{spot_delta:+f}" if acc is total else "—"
        for i, amount in enumerate(_rows(acc, unit, inventory)):
            color = WHITE
            if i == 5 and acc.net:
                color = MINT if acc.net > 0 else RED
            label(
                x,
                row_y - i * gap,
                amount,
                min(14, 235 / len(amount)),
                color,
                right=True,
                bold=i == 5,
                mono=True,
            )

    if projected:
        rule(0.600)
        heading = "AT TARGET · IF UNINTERRUPTED" if active else "IF RESUMED AT REPORT TIME"
        label(0.05, 0.577, heading, 12, MUTED, bold=True)
        if loss_limit is not None:
            warning = above_limit(estimates, loss_limit)
            current = loss_threshold(loss_limit, target, total.volume)
            limits = (
                f"Loss limit  {current:,.2f} now  /  {loss_limit:,.2f} {unit}"
                if current < loss_limit
                else f"Loss limit  {loss_limit:,.2f} {unit}"
            )
            label(
                0.95,
                0.577,
                limits,
                min(12, 515 / len(limits)),
                PINK if warning else MUTED,
                right=True,
                bold=warning,
            )
        label(0.05, 0.543, "Net result", 14.5, WHITE, bold=True)
        label(0.05, 0.508, "Time left", 14.5)
        label(0.05, 0.473, "Finish · UTC+8", 14.5)
        for x, item in zip((0.578, 0.95), estimates):
            amount = item.amount() if item else "—"
            color = WHITE
            if item and item.cost:
                color = RED if item.cost > 0 else MINT
            label(
                x,
                0.543,
                amount,
                min(14, 230 / len(amount)),
                color,
                right=True,
                bold=True,
                mono=True,
            )
            duration = item.duration if item else "—"
            label(x, 0.508, duration, min(14, 230 / len(duration)), WHITE, right=True, mono=True)
            label(x, 0.473, item.finish if item else "—", 13.2, WHITE, right=True, mono=True)

    end = max(now, started + 1)
    xs, maker, taker, gross, net = _series(fills, funding, started, end)
    label(0.05, volume_y, "Cumulative volume", 15, WHITE, bold=True)
    label(0.81, volume_y, "Maker", 12.5, MINT, right=True)
    label(0.95, volume_y, "Taker", 12.5, PINK, right=True)
    bottom = volume_y - height - 0.026 + lift
    ax = _axis(fig, bottom * scale, started, end, height=height * scale)
    ax.stackplot(xs, maker, taker, step="post", colors=[MINT, PINK], alpha=0.50, linewidth=0)
    ax.step(xs, maker, where="post", color=MINT, lw=1.2)
    ax.set_ylim(0, max(1, float(total.volume) * 1.07))

    label(0.05, pnl_y, "Cumulative P&L", 15, WHITE, bold=True)
    label(0.81, pnl_y, pnl, 12.5, TEXT, right=True)
    label(0.95, pnl_y, "Net", 12.5, CYAN, right=True)
    ax = _axis(fig, (0.058 + lift) * scale, started, end, height=height * scale)
    ax.axhline(0, color=MUTED, lw=0.7, alpha=0.55)
    ax.step(xs, gross, where="post", color=TEXT, lw=1.35, ls="--")
    ax.step(xs, net, where="post", color=CYAN, lw=1.7)
    ax.fill_between(xs, net, 0, step="post", color=CYAN, alpha=0.08)

    def bp(acc):
        return -acc.net * BPS / acc.volume if acc.volume and acc.net is not None else None

    budget = loss_limit * BPS / target if loss_limit and target else None
    overall = bp(total)
    rate_y = pnl_y - lift
    label(0.05, rate_y, "Net cost · bp", 15, WHITE, bold=True)
    legend = [("Window", bp(window), TEXT), ("Total", overall, CYAN)]
    if budget is not None:
        legend.append(("Budget", budget, RED))
    for x, (name, value, color) in zip((0.95, 0.81, 0.67), reversed(legend)):
        label(x, rate_y, name if value is None else f"{name}  {value:.2f}", 12.5, color, right=True)
    times, pulse = _pulse(fills, funding, started, since, now, period)
    trend = [-n * float(BPS) / (m + t) if m + t else nan for m, t, n in zip(maker, taker, net)]
    ax = _axis(fig, 0.058 * scale, started, end, height=height * scale, timeline=True)
    ax.axhline(0, color=MUTED, lw=0.7, alpha=0.55)
    if budget is not None:
        ax.axhline(float(budget), color=RED, lw=0.9, ls=(0, (4, 3)), alpha=0.8)
    ax.plot(times, pulse, color=TEXT, lw=0.9, alpha=0.85)
    ax.step(xs, trend, where="post", color=CYAN, lw=1.7)
    ax.set_ylim(*_bounds(pulse, *(float(v) for v in (budget, overall) if v is not None)))

    buf = BytesIO()
    canvas.print_png(buf)
    return buf.getvalue()
