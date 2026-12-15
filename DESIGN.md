# Execution | 执行取舍

Once one side fills, an adverse move can cost more than the fee saved by waiting for a maker fill on the other side.
一侧成交后，单边敞口的损失可能超过另一侧挂单省下的手续费。

---

## Exposure | 单边敞口

At 400 USDT per side, a full round generates about 1,600 USDT of turnover. On a 400 USDT fill, the difference between a 0.0144% maker fee and a 0.0360% taker fee is 0.0864 USDT. A 0.1% adverse move on the exposed side costs 0.40 USDT.
单侧 400 USDT，双侧满额开平一轮约成交 1,600 USDT。按挂单 0.0144%、吃单 0.0360% 计算，一笔 400 USDT 的费差为 0.0864 USDT。单侧持仓逆向波动 0.1%，损失 0.40 USDT。

With 10 long and 6 short, `hedge` can open 4 short with one limit IOC if risk checks pass, then reduce any residual gap. `reduce` attempts to close 4 long. Full fills leave zero net exposure in both cases, with 20 or 12 units still to close.
多 10、空 6 时，`hedge` 通过风控后可用一笔限价 IOC 补空 4，未补足的差额再减仓。`reduce` 只尝试平多 4。足额成交后，两者净敞口均为零，仍需平仓的总量分别为 20 和 12。

---

## Policy | 执行配置

A is the repository default. After [shutdown and settlement](README.md#resume--续跑与升级), check the four fields in [config.toml](config.toml) and the thresholds below. E and G are replay benchmarks only.
仓库模板默认采用 A。[停机并核平](README.md#resume--续跑与升级)后，按下表核对 [config.toml](config.toml) 的四项配置及对应阈值。E、G 仅供回放。

| Policy · 执行方式 | `quote_mode` | `entry_imbalance` | `allow_ioc` | `emergency_market` |
|---|---|---|---|---|
| **A** · Limit hedge · 限价补齐一次 | `"book"` | `"hedge"` | `true` | `true` |
| **B** · Reduce excess · 失衡减仓 | `"book"` | `"reduce"` | `true` | `true` |
| **C** · Limit exits only · 仅限价减仓 | `"book"` | `"reduce"` | `true` | `false` |
| **D** · Post only · 严格全挂单 | `"book"` | `"reduce"` | `false` | `false` |
| **E** · Market · 全部市价 | — | — | — | — |
| **F** · Wider quotes · 扩大报价间距 | `"edge"` | `"hedge"` | `true` | `true` |
| **G** · Legacy market hedge · 原版市价补齐 | — | — | — | — |

C disables market exits. D also disables IOC, even on shutdown or recovery. Both can leave positions open.
C 禁用市价。D 还禁用 IOC，停机和恢复时也不例外。两者均可能留仓。

**D+** uses B’s four settings. **Wide A** uses A’s. Only the three thresholds below change. Both keep `entry_seconds = 30`.
**D+** 沿用 B 的四项配置，**宽 A** 沿用 A。两者只改下表三项，均保留 `entry_seconds = 30`。

| Policy · 配置 | `exposure_seconds` | `adverse_bps` | `exit_seconds` |
|---|---:|---:|---:|
| A–D, F · 默认 | 5 | 8 | 30 |
| D+ · Wide A / 宽 A | 45 | 16 | 60 |

`book` joins the best bid and ask. F uses A’s exit rules and widens paired quotes by reserving two maker fees plus 1 bp (`edge_bps`). GTX posts only. IOC fills immediately within its limit and cancels the remainder.
`book` 挂买一、卖一。F 沿用 A 的平仓规则，双侧报价预留两笔挂单费和 1 个基点（`edge_bps`）。GTX 只挂单。限价 IOC 在限价内即时成交，余量撤销。

With `hedge`, the default reserve covers an adverse move of 8 bp and IOC slippage of 5 bp. Before lot rounding, a 400 USDT cap allows 400 ÷ 1.0013 ≈ 399.48 USDT per side. `reduce` uses the full 400 USDT.
`hedge` 默认预留 8 个基点的逆向波动和 5 个基点的 IOC 滑点。单侧上限为 400 USDT 时，按数量步长取整前可开 400 ÷ 1.0013 ≈ 399.48 USDT。`reduce` 按 400 USDT 计算。

---

## Settlement | 核平

By default, entry and exit each allow 30 s for passive orders. The loop waits 0.6 s between checks. Repricing requires a quote age of 2 s and a midpoint move of 3 bp. Once entry fills begin, price alone cannot trigger repricing.
默认开、平仓挂单时限各 30 秒，每轮查询后等待 0.6 秒。挂单满 2 秒且中价变动达 3 个基点才允许改价。开仓首笔成交后，单凭中价变动不再改价。

At the entry deadline, wide A may hedge once. D+ posts a closing order for the excess. Both start the 45 s timer at the unmatched fill. An adverse move of 16 bp (0.16%) from that price triggers an earlier check.
开仓到期仍有差额，宽 A 可补仓一次，D+ 转挂单减仓。单边等待从造成失衡的成交起算，满 45 秒触发复核。相对该笔成交价逆向变动 16 个基点（0.16%）可提前触发复核。

If the imbalance has the same sign before and after an order check, the timer and reference price carry over. The timer carries into the exit phase. Both legs share the exit deadline.
一轮查单前后若敞口同向，沿用原计时与参考价。转入平仓不重置单边计时。两侧共用平仓时限。

Repricing resets neither clock. A loss stop, shutdown or recovery can start settlement immediately. Cancellation, verification and execution take additional time.
改价不重置计时。触及损耗线、请求停机或进入恢复时，可立即收尾。撤单、核验和成交另需时间。

Cancel resting orders and verify both positions before reducing exposure. `max_slip_bps` limits IOC prices relative to the opposite best quote. Where enabled, a price breach, two empty exit IOCs or the IOC cap can trigger a market close without a price limit. Each round allows at most 24 IOCs and 8 market orders across restarts.
先撤余单，核对双向持仓，只减已确认的余量。`max_slip_bps` 限制 IOC 相对对手最优价的偏离。启用市价兜底后，价格越界、两次平仓 IOC 零成交或达到 IOC 次数上限时，可转为市价平仓，成交价不限。每轮至多 24 笔 IOC、8 笔市价单，重启沿用计数。

The executor queries uncertain orders by client ID and retries cancellation only for confirmed open orders. It records `-2013` as a local rejection only if the exchange order ID is unknown and the recorded submission is over 60 s old. Unresolved orders or unmatched fills block the next round.
委托状态不明时，按原客户端编号回查。确认挂单仍有效才重试撤单。仅当未取得交易所订单号、距已记录的提交时间超过 60 秒且回查仍返回 `-2013` 时，本地才记为拒单。委托终态未明或成交未核平，禁止进入下一轮。

If the exchange order ID is known, three consecutive `-2013` responses to order queries can trigger recovery. Resumption requires both legs flat, no open orders, matched fills and a nonzero cooldown. Transient reads share two recovery attempts per run.
已取得交易所订单号后，连续三次查单返回 `-2013`，可尝试恢复。确认多空归零、无挂单、成交核平后，冷却复查。每次运行各类可恢复查询中断共用两次续跑机会，冷却为零时不续跑。

On Linux the parent passes through exit codes 0, 1 and 2. Code 2 signals unverified settlement. Other exits trigger one recovery attempt. Network failure, rejected orders or host failure can leave positions open.
Linux 父进程原样返回退出码 0、1、2，其中 2 表示核平未获确认。其他退出状态触发一次恢复。断网、拒单或主机故障均可能留下仓位。

---

## Accounting | 核算

**Net cost = fees − realized P&L − signed funding.** Maker and taker shares use filled notional. BNB fees use the fill minute’s price, revised at the minute close. Missing prices block new entries after settlement.
**净损耗 = 手续费 − 已实现盈亏 − 资金费净收入。** 挂单与吃单占比按成交额计算。BNB 手续费按成交分钟折算，收盘后校正。缺价时，核平后暂停开仓。

The initial allowance is 1% of the budget, floored at 1.5 USDT and capped at the budget. Turnover releases the balance linearly. Entry requires room for two maker and two taker fees. During the round, the executor estimates the cost of closing immediately.
起始额度取预算的 1%，最低 1.5 USDT，最高不超过预算。余下额度按成交进度线性释放。开仓前预留两笔挂单和两笔吃单手续费，轮中按立即平仓估算损耗。

Projected cost adds the remaining turnover at the window or cumulative cost rate to the cost already incurred. Elapsed time includes pauses. Equity also reflects collateral prices, transfers and unrealized P&L.
预计全程净损耗 = 已发生净损耗 + 剩余成交额 × 本窗或累计净损耗率。累计用时含停机。账户净值还受抵押物价格、转账与浮动盈亏影响。

---

## Replay | 回放对照

[ZECUSDT aggregate trades · 聚合成交](https://data.binance.vision/?prefix=data/futures/um/daily/aggTrades/ZECUSDT/) · 2026-11-26 – 2026-12-11 · UTC+8 · [VIP 2 + BNB](https://www.binance.com/en/vip-institutional-services?tab=trader)

Quotes are inferred from trades at a one-tick spread. The baseline uses 400 USDT per side, 250 ms order latency, 3 ZEC ahead in queue and 3 ticks of taker slippage. A filled round adds 8 s, an empty attempt 3.5 s.
按聚合成交推算一档价差的盘口。基准单侧 400 USDT，报单延迟 250 毫秒，前方排队 3 ZEC，吃单额外滑点 3 档。成交轮另计 8 秒，空轮另计 3.5 秒。

### Current engine | 现版执行

Passive orders can fill partially. The loss budget applies throughout. The 200,000 USDT run starts at 10:47:50 and 22:47:50 each day (70 USDT budget, 12 h observation). The 3,000,000 USDT run starts at 22:47:50 (1,000 USDT, 33 h). Windows overlap.
挂单可部分成交，损耗线全程生效。20 万组每天 10:47:50、22:47:50 起算，预算 70 USDT，观察 12 小时。300 万组每晚 22:47:50 起算，预算 1,000 USDT，观察 33 小时。各窗口有重叠。

| Policy · 配置 | 200k · 达标 | 3M · 达标 | Taker · 吃单额占比 | Net cost · 净损耗 (USDT) | Time · 耗时 (h) | Longest exposure · 最长单边 (s) |
|---|---:|---:|---:|---:|---:|---:|
| A | 27/32 | 16/16 | 17.6% | 854 | 13.49 | 7.0 |
| Wide A · 宽 A | 25/32 | 16/16 | 5.0% | 793 | 16.20 | 46.7 |
| B | 27/32 | 16/16 | 18.4% | 858 | 15.26 | 7.1 |
| C | 15/32 | 2/16 | — | — | — | — |
| D | 24/32 | 1/16 | — | — | — | — |
| D+ | 29/32 | 16/16 | 3.0% | 787 | 16.95 | 46.8 |
| F | 28/32 | 16/16 | 29.7% | 864 | 13.70 | 7.2 |

The last four columns cover 3M runs that finished on all 16 nights. Exposure is the maximum, the rest are medians.
末四列仅比较 300 万组 16 晚均达标的配置。单边时长取最大值，其余取中位数。

At 200k, D left positions open in 8 windows. Doubling its exit window to 60 s removed the 4 timeouts but left 4 loss stops with open positions. D+ stopped flat in 3 windows on budget constraints. Its other 29 had median cost of 51.22 USDT and duration of 68.6 min.
20 万组中，D 有 8 次留仓。平仓时限延至 60 秒，4 次超时留仓消失，仍有 4 次触及损耗线后留仓。D+ 有 3 次因预算停机，均已空仓。其余 29 次的净损耗中位数为 51.22 USDT，耗时中位数为 68.6 分钟。

### D+ · Adverse move | 逆向阈值

With timers fixed at 45 s and 60 s, all 11 thresholds (12–80 bp) completed 16/16 nights at 3M. The last four columns show 3M results for six thresholds. Early reduction counts filled rounds where price triggered the first active reduction before timeout. Cost and time are medians. P99 is the 99th percentile of cost per filled round.
单边等待 45 秒，平仓时限 60 秒。11 档阈值（12–80 个基点）在 300 万组均完成 16 晚。下表节选六档，末四列取自 300 万组。提前减仓率按逆向波动触发首次主动减仓的成交轮占比计算。净损耗与耗时取中位数，P99 取单轮净损耗的第 99 百分位。

| `adverse_bps` | 200k · 达标 | Early reduction · 提前减仓率 | Net cost · 净损耗 (USDT) | Time · 耗时 (h) | P99 · 单轮 (USDT) |
|---:|---:|---:|---:|---:|---:|
| 16 | 29/32 | 10.6% | 787 | 16.95 | 1.22 |
| 20 | 25/32 | 6.8% | 786 | 17.60 | 1.32 |
| 24 | 26/32 | 4.3% | 787 | 17.70 | 1.40 |
| 28 | 25/32 | 3.0% | 777 | 17.78 | 1.52 |
| 40 | 25/32 | 1.0% | 784 | 17.94 | 1.66 |
| 80 | 22/32 | 0.1% | 786 | 17.81 | 1.56 |

At 28 bp, 11 of 16 nights cost less than at 16 bp. All 16 took longer. At 16 bp, extending the exposure timer to 60 s left 200k completions at 29/32 and raised the longest exposure from 46.6 to 61.6 s.
与 16 个基点相比，28 个基点有 11 晚损耗更低，16 晚耗时均更长。固定 16 个基点，将单边等待延至 60 秒，20 万组达标数仍为 29/32，最长单边敞口从 46.6 秒增至 61.6 秒。

### Scope | 口径与局限

The earlier 3M replay assumed full fills and continued past the loss limit. D waited for the opposite fill. Its median cost of 792 USDT excludes the risk of unresolved exits. Median cost and time were 1,217 USDT and 4.7 h for E, 861 USDT and 9.2 h for G.
旧版 300 万回放假设整笔成交，触及损耗线后继续计算。D 持续等待另一侧成交，净损耗中位数 792 USDT 未计超时留仓风险。E 的净损耗与耗时中位数为 1,217 USDT、4.7 小时，G 为 861 USDT、9.2 小时。

At 16 bp, D+ reached 3M within 12 h on 0/16 nights at baseline and 11/16 with lower friction (100 ms latency, 1 ZEC ahead, 1 tick slippage, 6 s and 2.5 s overhead). The lowest median cost shifted from 28 to 50 bp.
D+ 取 16 个基点时，基准组在 12 小时内完成 300 万的次数为 0/16。将延迟降至 100 毫秒、排队量降至 1 ZEC、滑点降至 1 档，成交轮和空轮另计 6 秒和 2.5 秒，达标次数升至 11/16。净损耗中位数最低的阈值从 28 变为 50 个基点。

The current model assumes full market fills and excludes partial IOC fills. It omits funding, market impact and API failures. Overlapping ZECUSDT windows cannot establish live completion probabilities or thresholds for another contract.
现版回放假设市价单全成，IOC 全成或零成交，未计资金费、市场冲击与接口故障。ZECUSDT 的重叠样本无法给出实盘达标概率。更换合约时须重新检验价格档、数量步长、价差与盘口深度。
