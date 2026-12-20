"""Account checks and task control · 账户自检与任务控制。"""

import hashlib
import os
import signal
import sqlite3
import sys
from contextlib import closing, contextmanager
from decimal import Decimal as D
from itertools import chain, repeat
from threading import Event

from .engine import FINAL, FLAT, Engine, clear_book, fee_reserve, position
from .exchange import ApiError, Exchange, public
from .heartbeat import Heartbeat, account_equity, demo_report, emit, report, wallet_text
from .journal import Journal
from .log import log, say
from .reporting import totals
from .settings import ROOT, Halt, WideSpread
from .spot import SpotEngine, check_funds, free, split, wallet_note


@contextmanager
def exclusive(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    with (folder / "worker.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Halt("当前项目已有进程运行或无法加锁") from None
        yield


def identity(cfg):
    key = "\n".join((cfg.account, cfg.api_key, cfg.symbol, cfg.batch))
    return hashlib.sha256(key.encode()).hexdigest()


def safe(exc):
    if isinstance(exc, ApiError):
        hints = {
            -1003: "请求频率受限，检查币安返回的限制和解除时间",
            -1015: "下单频率受限，暂停提交",
            -1021: "请校准服务器时间",
            -1022: "请核对 HMAC Secret 与签名",
            -2014: "请检查 API Key 格式",
            -2015: "请核对 API Key、账户类型、出口 IP 和权限",
            -2019: "保证金不足",
            -4061: "请核对双向持仓模式",
        }
        return f"{exc} · {hints[exc.code]}" if exc.code in hints else str(exc)
    if isinstance(exc, Halt):
        return str(exc)
    if type(exc) is RuntimeError and str(exc).startswith(
        ("发现任务外", "成交数量", "账本与", "回报时间", "交易所时间")
    ):
        return str(exc)
    return f"数据或运行异常 · {type(exc).__name__}"


def preview(api, cfg, rules, rates=None):
    book = api.book()
    bid, ask = D(book["bidPrice"]), D(book["askPrice"])
    if abs(api.now() - book["time"]) > 5000:
        raise Halt("盘口过期")
    fallback = (D("0.001"), D("0.001")) if cfg.spot else (D("0.0002"), D("0.0005"))
    maker, taker = rates or fallback
    passive = "LIMIT_MAKER" if cfg.spot else "GTX"
    buy, sell = rules.quotes(bid, ask, maker, cfg.edge_bps, cfg.quote_mode)
    qty = rules.size(buy, sell, cfg.entry_cap(), cfg.target_usdt or None)
    unit = cfg.amount_unit
    text = (
        f"{cfg.symbol} · {cfg.account} · 买一 {bid:f} / 卖一 {ask:f}\n"
        f"价格档 {rules.tick:f} · 数量步长 {rules.step:f} · 最小名义 {rules.notional:f} {unit}\n"
        f"{'账户' if rates else '示例'}费率 · 挂 {maker:.4%} / 吃 {taker:.4%}\n"
        f"{passive} 参考买卖价 {buy:f} / {sell:f} · 每侧 {qty:f} · 目标 {cfg.target_usdt:f} {unit}"
    )
    say(text)
    spread = 20000 * (ask - bid) / (bid + ask)
    if cfg.spot and spread > cfg.max_spread_bps:
        say(f"当前价差 {spread:.2f} bp 超过 {cfg.max_spread_bps} bp，暂不报价")
    if not qty:
        raise Halt("目标低于当前一轮最小预计成交额")
    if cfg.emergency_market and rules.market_size(qty) != qty:
        raise Halt("单侧数量不满足紧急市价平仓规则，请检查数量上下限和步长")
    return buy, sell, qty


def discount_state(api):
    try:
        burn = api.burn()
    except ApiError:
        burn = None
    return burn, {True: "开", False: "关", None: "未知"}[burn]


def status(api, cfg):
    """A position check must work while the entry checks would refuse to trade."""
    if cfg.spot:
        assets = api.balances()
        orders = len(api.open_orders())
        say(f"{cfg.symbol} · 现货只读 · 委托 {orders}")
        say(wallet_note(cfg, assets, discount_state(api)[0]))
        tag = identity(cfg)
        path = ROOT / "data" / f"{cfg.symbol}-{tag[:16]}.sqlite3"
        if path.is_file():
            with closing(Journal(path, tag, api.now(), snapshot=True, spot_symbol=cfg.symbol)) as j:
                if j.working:
                    say("本轮尚未核平，请核对委托与库存")
                    return 2
                if j.base_start is not None:
                    delta = sum(assets.get(cfg.symbol[:-4], FLAT)) - j.base_start
                    say(f"库存变化 {delta:+f} · 账本差额 {j.spot_delta:+f} {cfg.symbol[:-4]}")
                    if delta != j.spot_delta:
                        return 2
        return 2 if orders else 0
    long, short = position(api)
    say(f"{cfg.symbol} · 只读 · 多 {long:f} · 空 {short:f} · 净敞口 {long - short:+f}")
    orders, algo = len(api.open_orders()), len(api.algo_orders())
    say(f"普通委托 {orders} · 条件委托 {algo}")
    wallet = api.wallet()
    say(wallet_text(wallet, discount_state(api)[0]))
    return 2 if long or short or orders or algo else 0


def balances(api, cfg):
    if cfg.spot:
        assets = api.balances()
        burn, _ = discount_state(api)
        if cfg.bnb_min and (not burn or free(assets, "BNB") < cfg.bnb_min):
            raise Halt(f"未确认抵扣或现货 BNB 低于 {cfg.bnb_min:f}，暂停报价")
        return burn, wallet_note(cfg, assets, burn)
    wallet = api.wallet()
    burn, _ = discount_state(api)
    note = wallet_text(wallet, burn)
    if wallet.available <= 0:
        raise Halt(f"{wallet.mode} · 无可用保证金\n{note}")
    if cfg.bnb_min and (burn is not True or wallet.bnb is None or wallet.bnb < cfg.bnb_min):
        raise Halt(f"未确认抵扣或合约 BNB 低于 {cfg.bnb_min:f}，暂停新仓\n{note}")
    if wallet.bnb is None or wallet.bnb <= 0 or burn is not True:
        note += "\n可能扣 USDT · 以成交手续费币种为准"
    return burn, f"{wallet.mode} · 可用保证金为正\n{note}"


def startup(cfg, rates, wallet, check):
    action = "只读自检通过" if check else "实盘自检通过"
    policy = "限价补齐一次" if cfg.entry_imbalance == "hedge" else "减掉差额"
    if not cfg.allow_ioc:
        policy = "仅挂单减仓"
    state = "双向持仓 · 空仓 · 无挂单"
    if cfg.spot:
        state = "现货 · 无挂单"
        policy = "恢复库存" if cfg.allow_ioc else "仅挂单恢复库存"
    fallback = "允许市价兜底，价格不限" if cfg.emergency_market else "禁止市价"
    unit = cfg.amount_unit
    target = f"{cfg.target_usdt:,.2f} {unit}" if cfg.target_usdt else "未填，禁止开仓"
    pause = f"等待 {cfg.cooldown_seconds} 秒后继续" if cfg.cooldown_seconds else "停机"
    attempts = f"{cfg.max_attempts:,}" if cfg.max_attempts else "不限"
    tail = "允许最小轮次补足" if cfg.finish_target else "不足一轮即停"
    fees = cfg.target_usdt * max(D(0), rates[0])
    pace = ""
    if cfg.target_hours and cfg.target_usdt:
        hourly = cfg.target_usdt / cfg.target_hours
        pace = f"\n计划 {cfg.target_hours} 小时 · 需 {hourly:,.2f} {unit}/小时"
        if cfg.report_minutes:
            pace += (
                f" · 每 {cfg.report_minutes} 分钟 {hourly * cfg.report_minutes / 60:,.2f} {unit}"
            )
    notice = (
        f"\n全挂手续费参考 {fees:,.2f} {unit}，未计价差与折扣，可能提前停机"
        if fees > cfg.max_loss_usdt
        else ""
    )
    return (
        f"{cfg.symbol} · {action}\n"
        f"{state}\n{wallet}\n"
        f"报价 {cfg.quote_mode} · 开仓失衡 {policy} · 平仓 {fallback}\n"
        f"挂 / 吃费率 {rates[0]:.4%} / {rates[1]:.4%}\n"
        f"目标 {target} · 单侧上限 {cfg.leg_usdt:f} {unit} · {tail}{pace}\n"
        f"净损耗线 · 起始 {cfg.loss_limit(D(0)):,.2f} {unit} · 全程上限 {cfg.max_loss_usdt:,.2f} {unit}\n"
        f"连续吃单 {cfg.max_taker_rounds} 轮 · {pause} · 尝试次数 {attempts}"
        f"{notice}"
    )


def preflight(api, cfg, rules, check, *, demo=False):
    clear_book(api)
    if not cfg.spot and position(api) != FLAT:
        raise Halt("该合约已有持仓，请先核对账户")
    burn, wallet = balances(api, cfg)
    rates = api.commission()
    equity = api.equity()
    quote = preview(api, cfg, rules, rates)
    buy, sell, qty = quote
    if cfg.spot:
        check_funds(cfg, api.balances(), buy, qty)
    reserve = fee_reserve(qty, sell, *rates, spot=cfg.spot)
    if check and cfg.target_usdt and cfg.loss_limit(D(0)) <= reserve:
        raise Halt(f"起始损耗额度不足 · 首轮预留手续费 {reserve:.4f} {cfg.amount_unit}")
    if demo or (cfg.report_format != "text" and cfg.wecom_key):
        try:
            from . import chart  # noqa: F401
        except Exception:
            raise Halt(
                "图表依赖不可用，请安装 requirements.txt 或设 report_format 为 text"
            ) from None
    amount, unit = equity
    label = "两币合计" if cfg.spot else "账户净值"
    message = startup(cfg, rates, wallet, check) + f"\n{label} {amount:,.2f} {unit}"
    if not emit(cfg.wecom_key, message, send=cfg.report_start and not demo):
        raise Halt("启动通知未送达，已取消本次启动")
    return rates, burn, equity, quote


def wait(bot, seconds):
    for _ in range(seconds):
        if bot.stopping:
            return False
        bot.sleep(1)
    return not bot.stopping


def cooldown(bot, reason):
    seconds = bot.cfg.cooldown_seconds
    if bot.j.working or bot.verify() != FLAT:
        raise Halt("暂停前无法确认空仓，停止开仓")
    state = "库存已核平，" if bot.cfg.spot else "空仓"
    say(f"{reason} · {state}等待 {seconds} 秒后复查")
    if wait(bot, seconds):
        bot.j.ingest(bot.api, public)


def refresh_account(bot):
    api = bot.api
    api.sync()
    if not bot.cfg.spot and not api.hedged():
        raise Halt("双向持仓状态变化，停止交易")
    balances(api, bot.cfg)
    bot.maker, bot.taker = api.commission()


def wait_for_prices(bot):
    """Return the last account refresh time, if a longer pause required one."""
    j = bot.j
    if j.working or bot.verify() != FLAT:
        raise Halt("等待折算前无法确认空仓")
    delays = chain((1, 2, 4, 8, 15), repeat(30))
    for attempt, delay in enumerate(delays, start=1):
        if attempt == 4 and not bot.stopping:
            emit(bot.cfg.wecom_key, f"{bot.cfg.symbol} · 空仓等待 BNB 折算 · 补价后自动复核")
        if not wait(bot, delay):
            return
        j.price_fees(public, bot.api.now())
        if j.price_error:
            raise j.price_error
        if j.price_gap:
            continue
        if attempt < 4 or bot.stopping:
            return
        refresh_account(bot)
        if j.working or bot.verify() != FLAT:
            raise Halt("折算恢复后无法确认空仓，禁止开仓")
        j.ingest(bot.api, public, force=True)
        if j.price_error:
            raise j.price_error
        if j.price_gap:
            continue
        emit(bot.cfg.wecom_key, f"{bot.cfg.symbol} · BNB 折算恢复 · 重新核算损耗")
        return bot.api.now()


def trade(bot, fee_wait=None):
    api, cfg, j = bot.api, bot.cfg, bot.j
    unit = cfg.amount_unit
    fee_wait = fee_wait or Event()
    if cfg.target_usdt <= 0:
        raise Halt("实盘必须指定正数 target_usdt")
    j.ingest(api, public, force=True)
    last_sync = api.now()
    taker_streak = 0
    settled = totals((), ())
    funded = 0
    while not bot.stopping:
        if j.price_error:
            raise j.price_error
        # Pending BNB prices can change even in a round with no new fills.
        end = j.priced_count
        settled = totals(j.fills[settled.count : end], j.funding[funded:], base=settled)
        funded = len(j.funding)
        stats = totals(j.fills[end:], (), base=settled)
        if not cfg.spot and stats.assets.keys() - {"USDT", "BNB"}:
            raise Halt("手续费币种不支持，停止开仓")
        priced = not j.price_gap and stats.net is not None
        if bot.loss_hit or (priced and stats.net <= -cfg.loss_limit(stats.volume)):
            net = "待折算" if stats.net is None else f"{stats.net:+.6f} {unit}"
            say(f"累计净额 {net} · 当前损耗线 {cfg.loss_limit(stats.volume):.2f} {unit}")
            return "净损耗触发停机"
        if stats.volume >= cfg.target_usdt:
            return "达到成交额目标"
        if cfg.max_attempts and j.attempts >= cfg.max_attempts:
            return "达到尝试上限"
        if taker_streak >= cfg.max_taker_rounds and not cfg.cooldown_seconds:
            return "连续吃单触发停机"
        if j.price_gap:
            fee_wait.set()
            try:
                last_sync = wait_for_prices(bot) or last_sync
            finally:
                fee_wait.clear()
            continue
        if stats.net is None:
            raise Halt("手续费尚未折算，暂停开仓")
        if taker_streak >= cfg.max_taker_rounds:
            cooldown(bot, f"连续 {taker_streak} 轮吃单")
            taker_streak = 0
            continue
        if api.now() - last_sync > 600_000:
            refresh_account(bot)
            last_sync = api.now()
        elif cfg.bnb_min:
            balances(api, cfg)
        try:
            traded = bot.cycle(cfg.target_usdt - stats.volume, stats.net)
        except WideSpread as exc:
            if not cfg.cooldown_seconds:
                raise
            cooldown(bot, str(exc))
            continue
        if not traded:
            return "收到停止信号" if bot.stopping else "剩余额低于最小一轮"
        recent = j.fills[stats.count :]
        current = totals(recent, j.funding[funded:])
        volume = stats.volume + current.volume
        if recent:
            taker_streak = taker_streak + 1 if any(not f["maker"] for f in recent) else 0
        pnl = f"{current.net:+.6f}" if current.net is not None else "待折算"
        say(
            f"尝试 {j.attempts} · 完成 {j.completed} 轮 · "
            f"本轮 {current.volume:.2f} {unit} · 吃单 {current.volume - current.maker:.2f} {unit} · "
            f"净额 {pnl} · 累计 {volume:.2f} {unit} · 当前损耗线 {cfg.loss_limit(volume):.2f} {unit}"
        )
        if bot.market_used:
            result = f"库存差额 {j.spot_delta:+f} {cfg.symbol[:-4]}" if cfg.spot else "多空归零"
            emit(cfg.wecom_key, f"{cfg.symbol} · 市价收尾完成 · {result} · 成交已核平")
            if not cfg.cooldown_seconds:
                return "市价收尾后停止"
            if not bot.stopping and not bot.loss_hit and volume < cfg.target_usdt:
                cooldown(bot, "市价收尾")
                taker_streak = 0
                continue
        if not bot.stopping and volume < cfg.target_usdt:
            bot.sleep(float(cfg.poll_seconds))
    return "收到停止信号"


def run_checked(bot, fee_wait=None):
    """Only transient reads can resume. An ambiguous submission is always a Halt."""
    failures = 0
    while True:
        completed = bot.j.completed
        try:
            return trade(bot, fee_wait)
        except ApiError as exc:
            failures = 1 if bot.j.completed > completed else failures + 1
            if not exc.transient_read or failures >= 3 or not bot.cfg.cooldown_seconds:
                raise
            bot.recover()
            if bot.verify() != FLAT or bot.j.working:
                raise Halt("网络恢复后尚未核平，禁止开仓")
            if bot.stopping or bot.loss_hit:
                return "收到停止信号" if bot.stopping else "净损耗触发停机"
            emit(bot.cfg.wecom_key, f"{bot.cfg.symbol} · 查询中断 · 已核平，冷却后复查")
            cooldown(bot, "查询中断")
            if bot.stopping:
                return "收到停止信号"
            refresh_account(bot)


def session(api, cfg, rules, rates, burn, path, tag, recover_only, equity):
    if recover_only and not path.is_file():
        raise Halt("未找到当前任务的账本，请核对原配置与 data 目录")
    spot_symbol = cfg.symbol if cfg.spot else None
    with closing(Journal(path, tag, api.now(), spot_symbol=spot_symbol)) as j:
        engine = SpotEngine if cfg.spot else Engine
        bot = engine(api, cfg, rules, j, rates)

        def stop(*_):
            bot.stopping = True

        for sig in STOP_SIGNALS:
            signal.signal(sig, stop)
        heartbeat = Heartbeat(path, tag, api, cfg, burn)
        recovering = j.working or recover_only
        if recovering:
            say("进入恢复模式 · 仅处理账本已有委托，不开新仓")
        else:
            j.anchor_equity(*equity)
            heartbeat.start()
        error = None
        try:
            if recovering:
                bot.recover(restart=True)
                bot.verify()
                reason = "恢复检查完成，已停止"
            else:
                reason = run_checked(bot, heartbeat.fee_wait)
        except Exception as exc:
            error = safe(exc)
            reason = "异常停止"
            blocked = isinstance(exc, ApiError) and exc.code in {-2015, -1003, -1015}
            if not recovering and j.working and not blocked:
                try:
                    bot.recover()
                except Exception as cleanup:
                    error += " · 收尾未完成 " + safe(cleanup)
        finally:
            heartbeat.stop()
        if j.working:
            try:
                long, short = bot.inventory()
                exposure = f"账本多 {long:f} · 空 {short:f} · 未确认委托 {len(bot.live())}"
                if cfg.spot:
                    exposure = f"库存差额待核实 · 未确认委托 {len(bot.live())}"
            except Exception:
                exposure = "账本待核对"
            emit(
                cfg.wecom_key,
                f"{cfg.symbol} · 未核平 · {error or reason}\n{exposure}\n"
                "立即查交易所持仓和委托 · 禁止重开",
            )
            return 2
        if error:
            emit(cfg.wecom_key, f"{cfg.symbol} · {reason} · {error}")
        try:
            if j.price_error is None:
                j.ingest(api, public, force=True)
            inventory = bot.verify()
            if inventory != FLAT:
                raise Halt("收尾后仍有仓位")
            final = totals(j.fills, j.funding)
            volume = final.volume
            if not error and (j.price_gap or final.net is None):
                error = "手续费折算未核实，净额待核对"
                emit(cfg.wecom_key, f"{cfg.symbol} · {reason} · {error}")
            if not error and final.net <= -cfg.loss_limit(volume):
                reason = "净损耗触发停机"
            log.info(
                "stop  %s  %s  attempts=%s  completed=%s",
                cfg.symbol,
                reason,
                j.attempts,
                j.completed,
            )
            if reason in {"净损耗触发停机", "连续吃单触发停机", "达到尝试上限"} and (
                not cfg.report_final or cfg.report_format == "chart"
            ):
                emit(cfg.wecom_key, f"{cfg.symbol} · {reason}")
            unit = cfg.amount_unit
            state = "空仓已核平"
            if cfg.spot:
                inventory = split(j.spot_delta)
                state = f"库存差额 {j.spot_delta:+f} {cfg.symbol[:-4]} · 库存已核平"
            log.info("settlement=verified")
            say(
                f"{reason} · {state} · 成交 {volume:,.2f} / {cfg.target_usdt:,.2f} {unit} · "
                f"剩余 {max(D(0), cfg.target_usdt - volume):,.2f} {unit}"
            )
            report(
                cfg,
                j,
                api.now(),
                heartbeat.since,
                inventory,
                heartbeat.burn,
                reason,
                send=cfg.report_final,
                equity=account_equity(api, j),
            )
        except Exception as exc:
            emit(cfg.wecom_key, "终报无法核实，请立即核查账户 · " + safe(exc))
            return 2
        return 1 if error else 0


def check_futures(api, cfg):
    # Only the read-only command may probe the other account interface.
    source = cfg.account
    try:
        hedged = api.hedged()
    except ApiError as exc:
        if exc.code != -2015:
            raise
        source = "papi" if source == "fapi" else "fapi"
        api = Exchange(source, cfg.api_key, cfg.api_secret, cfg.symbol, read_only=True)
        api.sync()
        hedged = api.hedged()
    if source != cfg.account or not hedged:
        _, discount = discount_state(api)
        direction = "双向持仓" if hedged else "单向持仓，请开启双向"
        hint = f"请核对 account = {source}" if source != cfg.account else ""
        try:
            account, *_ = api.margin()
        except ApiError as exc:
            account = safe(exc)
        raise Halt(
            " · ".join(filter(None, (source, account, direction, f"BNB 抵扣{discount}", hint)))
        )


def check(api, cfg, rules, *, demo=False):
    if not cfg.spot:
        check_futures(api, cfg)
    rates, burn, equity, quote = preflight(api, cfg, rules, True, demo=demo)
    if demo:
        if not demo_report(cfg, api.now(), rates, burn, equity, quote):
            return 1
        say("模拟完成 · 企业微信已确认文字和图片 · 未下单")
    scope = "下单权限" if cfg.spot else "下单权限、占用保证金"
    say(f"未下单。实际{scope}及成交情况以交易所为准。")
    return 0


def reconcile(api, cfg, path, tag, rules=None):
    def verify_flat():
        if cfg.spot:
            if SpotEngine(api, cfg, rules, j, FLAT).verify() != FLAT:
                raise Halt("人工调整后仍有可交易的库存差额")
            return
        clear_book(api)
        if position(api) != FLAT:
            raise Halt("交易所仍有持仓，不能按手动平仓结算")

    if not api.read_only or not path.is_file():
        raise Halt("手动平仓复核需要只读接口和原任务账本")
    if not cfg.spot:
        verify_flat()
    spot_symbol = cfg.symbol if cfg.spot else None
    with closing(Journal(path, tag, api.now(), spot_symbol=spot_symbol)) as j:
        if cfg.spot:
            clear_book(api)
            if not j.working:
                raise Halt("现货账本没有未结轮次")
        unresolved = [o["status"] for o in j.orders.values() if o["status"] not in FINAL]
        if unresolved and not (cfg.spot and unresolved == ["PENDING"]):
            raise Halt("原委托终态不明，请核对交易所订单记录")
        count = j.reconcile_manual(api, public, verify_flat)
        state = "库存已核平" if cfg.spot else "空仓已核平"
        say(f"{cfg.symbol} · {state} · 补记人工平仓单 {count} 笔 · 未下单")
    return 0


STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
if hasattr(signal, "SIGHUP"):
    STOP_SIGNALS += (signal.SIGHUP,)


def supervised(start, cleanup):
    """On Linux the parent retains the lock and only recovers a dead worker."""
    if sys.platform != "linux":
        return start()
    pid = os.fork()
    if not pid:
        try:
            code = start()
        except BaseException as exc:
            say("交易进程异常 · " + safe(exc))
            code = 70
        os._exit(code)

    def forward(sig, _frame):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass

    previous = {sig: signal.signal(sig, forward) for sig in STOP_SIGNALS}
    try:
        _, status = os.waitpid(pid, 0)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    code = os.waitstatus_to_exitcode(status)
    if code in {0, 1, 2}:
        return code
    say(f"交易进程异常退出 {code} · 仅检查原任务并收尾")
    return cleanup() or 1


def live(api, cfg, rules, mode):
    if mode not in {"run", "recover", "reconcile"}:
        raise Halt("未知的实盘指令")
    if not cfg.spot and not api.hedged():
        raise Halt("账户未开启双向持仓，程序不修改账户设置")
    tag = identity(cfg)
    folder = ROOT / "data"
    path = folder / f"{cfg.symbol}-{tag[:16]}.sqlite3"
    with exclusive(folder):
        for other in folder.glob("*.sqlite3"):
            if other != path:
                with closing(sqlite3.connect(other)) as db:
                    if db.execute("SELECT working FROM task").fetchone() == (1,):
                        raise Halt(f"尚有未结算任务 {other.name}，请使用原配置恢复")
        if mode == "reconcile":
            return reconcile(api, cfg, path, tag, rules)
        recover_only = mode == "recover"
        if path.exists():
            with closing(sqlite3.connect(path)) as db:
                recover_only |= db.execute("SELECT working FROM task").fetchone() == (1,)

        def recover():
            api.sync()
            if not cfg.spot and not api.hedged():
                raise Halt("恢复时持仓模式异常，请立即核实持仓")
            return session(api, cfg, rules, (D(0), D(0)), None, path, tag, True, None)

        if recover_only:
            return recover()
        if cfg.target_usdt <= 0:
            raise Halt("请填写正数 target_usdt，当前未开仓")

        def start():
            try:
                rates, burn, equity, _ = preflight(api, cfg, rules, False)
            except Exception as exc:
                emit(cfg.wecom_key, f"{cfg.symbol} · 实盘自检失败 · {safe(exc)}")
                return 1
            return session(api, cfg, rules, rates, burn, path, tag, False, equity)

        def cleanup():
            code = recover()
            if not code:
                emit(cfg.wecom_key, f"{cfg.symbol} · 交易进程异常退出 · 守护进程已核平并停止")
            return code

        return supervised(start, cleanup)
