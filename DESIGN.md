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

[config.toml](config.toml) ships with A. After [shutdown and settlement](README.md#resume--续跑与升级), match all four fields in one row. E and G are replay benchmarks only.
[config.toml](config.toml) 默认采用 A。[停机并核平](README.md#resume--续跑与升级)后，按同一行核对四项。E、G 仅供回放，无法通过配置切换。

| Policy · 执行方式 | `quote_mode` | `entry_imbalance` | `allow_ioc` | `emergency_market` |
|---|---|---|---|---|
| **A** · Limit hedge · 限价补齐一次 | `"book"` | `"hedge"` | `true` | `true` |
| **B** · Reduce excess · 失衡减仓 | `"book"` | `"reduce"` | `true` | `true` |
| **C** · Limit exits only · 仅限价减仓 | `"book"` | `"reduce"` | `true` | `false` |
| **D** · Post only · 严格全挂单 | `"book"` | `"reduce"` | `false` | `false` |
| **E** · Market · 全部市价 | — | — | — | — |
| **F** · Wider quotes · 扩大报价间距 | `"edge"` | `"hedge"` | `true` | `true` |
| **G** · Legacy market hedge · 原版市价补齐 | — | — | — | — |

A, B and D can share the same cap, timers, thresholds and loss budget. A and B allow limit IOC and emergency market exits. C removes the market fallback. D also disables IOC, even on shutdown or recovery. Positions may remain open.
A、B、D 可沿用同一组单侧上限、时限、阈值和损耗预算。A、B 允许限价 IOC 平仓和市价兜底。C 取消市价兜底。D 还禁用 IOC，停机与恢复时也不能主动成交，可能留仓。

`book` joins the best bid and ask. F uses A’s exit rules and widens paired quotes by reserving two maker fees plus 1 bp (`edge_bps`). GTX posts only. IOC fills immediately within its limit and cancels the remainder.
`book` 挂买一、卖一。F 沿用 A 的平仓规则，双侧报价预留两笔挂单费和 1 个基点（`edge_bps`）。GTX 只挂单。限价 IOC 在限价内即时成交，余量撤销。

With `hedge`, the default reserve covers an adverse move of 8 bp and IOC slippage of 5 bp. Before lot rounding, a 400 USDT cap allows 400 ÷ 1.0013 ≈ 399.48 USDT per side. `reduce` uses the full 400 USDT.
`hedge` 默认预留 8 个基点的逆向波动和 5 个基点的 IOC 滑点。单侧上限为 400 USDT 时，按数量步长取整前可开 400 ÷ 1.0013 ≈ 399.48 USDT。`reduce` 按 400 USDT 计算。

---

## Settlement | 核平

By default, entry and exit each allow 30 s for passive orders. The loop waits 0.6 s between checks. Repricing requires a quote age of 2 s and a midpoint move of 3 bp. Once entry fills begin, price alone cannot trigger repricing.
默认开、平仓挂单时限各 30 秒，每轮查询后等待 0.6 秒。挂单满 2 秒且中价变动达 3 个基点才允许改价。开仓首笔成交后，单凭中价变动不再改价。

An entry imbalance triggers action after 5 s or an adverse move of 8 bp, whichever comes first. Cancellation, verification and execution take additional time. The trigger does not bound exposure duration.
开仓失衡持续 5 秒或价格逆向变动 8 个基点，先到者触发处理。撤单、核验和成交另需时间，单边敞口可能超过 5 秒。

Cancel resting orders and verify both positions before reducing exposure. `max_slip_bps` limits IOC prices relative to the opposite best quote. Where enabled, a price breach, two empty exit IOCs or the IOC cap can trigger a market close without a price limit. Each round allows at most 24 IOCs and 8 market orders across restarts.
先撤余单，核对双向持仓，只减已确认的余量。`max_slip_bps` 限制 IOC 相对对手最优价的偏离。启用市价兜底后，价格越界、两次平仓 IOC 零成交或达到 IOC 次数上限时，可转为市价平仓，成交价不限。每轮至多 24 笔 IOC、8 笔市价单，重启沿用计数。

The executor queries uncertain orders by client ID and retries cancellation only for confirmed open orders. It records `-2013` as a local rejection only if the exchange order ID is unknown and the recorded submission is over 60 s old. Unresolved orders or unmatched fills block the next round.
委托状态不明时，按原客户端编号回查。确认挂单仍有效才重试撤单。仅当未取得交易所订单号、距已记录的提交时间超过 60 秒且回查仍返回 `-2013` 时，本地才记为拒单。委托终态未明或成交未核平，禁止进入下一轮。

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

Both studies infer quotes from trades and assume a one-tick spread. The baseline assumes 400 USDT per side, 250 ms latency, 3 ZEC ahead in queue and 3 ticks of extra taker slippage. A filled round adds 8 s, an empty attempt 3.5 s. Both omit funding and size-dependent market impact.
两组回放均从成交记录推算盘口，假设买卖价差为 1 档。基准单侧上限 400 USDT，报单延迟 250 毫秒，前方排队 3 ZEC，吃单额外滑点 3 档。成交轮另计 8 秒，空轮另计 3.5 秒。均未模拟资金费和随单量变化的市场冲击。

### 3,000,000 USDT · Policy comparison | 执行对照

Start at 22:47:50 each night. This model excludes partial fills and continues past the loss limit to compare equal turnover. The last column is the maximum over 16 nights. Other figures are medians.
每晚 22:47:50 起算。此模型不计部分成交，触及损耗线后仍算至同一目标。末列取 16 晚最大值，其余数值取中位数。

| Policy · 编号 | Taker · 吃单额占比 | Net cost · 净损耗 (USDT) | Time · 耗时 (h) | Longest exposure · 最长单边敞口 (s) |
|---|---:|---:|---:|---:|
| **A** | 16.3% | 857 | 12.8 | 7.5 |
| **B** | 17.2% | 857 | 14.4 | 7.5 |
| **C** | — | — | — | — |
| **D** | 0.0% | 792 | 11.2 | 96.7 |
| **E** | 100.0% | 1,217 | 4.7 | — |
| **F** | 27.1% | 865 | 13.3 | 7.2 |
| **G** | 16.2% | 861 | 9.2 | 38.9 |

B was replayed separately under the same assumptions. C was not tested. D waits for the opposite fill in this model. E assumes simultaneous market fills. G uses a market hedge after a 30-tick adverse move or a timeout (30 s entry, 45 s exit).
B 为同条件补充回放，C 未测试。本表的 D 等待另一侧成交。E 假设双侧市价同步成交。G 在逆向移动 30 档或超时后市价补齐，开、平仓时限分别为 30 秒和 45 秒。

Median costs for A and B both round to 857 USDT. A’s median time was 1.6 h shorter. D’s median cost was 65 USDT lower than A’s, while the longest exposure rose from 7.5 to 96.7 s. A and G also differ in repricing and cooldown, so their 4 USDT gap cannot isolate the effect of order type.
A、B 的净损耗中位数取整后均为 857 USDT，A 的耗时中位数短 1.6 小时。D 比 A 少耗 65 USDT，最长单边敞口从 7.5 秒延至 96.7 秒。A、G 的改价和冷却规则也不同，不能把 4 USDT 的差距单独归因于补单方式。

For A, caps of 300, 400, 600 and 800 USDT gave median times of 16.9, 12.8, 8.7 and 6.6 h. Median cost stayed within 857–864 USDT. Doubling the exposed amount doubles the loss on the same adverse move.
A 的单侧上限取 300、400、600、800 USDT，耗时中位数依次为 16.9、12.8、8.7、6.6 小时，净损耗中位数在 857–864 USDT 之间。实际单边敞口翻倍，同幅逆向波动下的损失也翻倍。

In a separate 14-night replay without queueing, shortening the imbalance timer from 5 s to 3 s raised taker share from 15.9% to 21.2%.
另一次 14 晚回放未模拟排队。单边等待从 5 秒缩至 3 秒，吃单占比从 15.9% 升至 21.2%。

### 200,000 USDT · Sensitivity | 参数敏感性

This replay uses the current engine, partial fills and a 70 USDT loss budget. Two starts per day (10:47:50 and 22:47:50) give 32 windows. Among windows A and B both completed, the median cost difference (B − A) was +1.71 USDT in the morning (13 pairs) and −0.77 USDT in the evening (12 pairs).
本组用现版程序回放，计入部分成交，损耗预算为 70 USDT。每天 10:47:50、22:47:50 各起算一次，共 32 个窗口。只比较 A、B 均完成的窗口，净损耗差（B − A）中位数上午为 +1.71 USDT（13 组），晚间为 −0.77 USDT（12 组）。

D now posts a closing order for the excess. Extending `exit_seconds` from 30 s to 60 s reduced timeouts with open positions from 4 to 0. Loss stops still left positions open in 4 of 32 windows at each setting. The longest observed exposure rose from 37.0 to 54.6 s. Open positions may persist beyond observation.
现版 D 挂单减掉多余仓位。`exit_seconds` 从 30 秒延至 60 秒，超时留仓由 4 个窗口降至 0 个。两组仍各有 4 个窗口触及损耗线后留仓。最长单边敞口从 37.0 秒延至 54.6 秒，留仓时观测值仅为下限。

**Limits.** This ZECUSDT sample cannot establish optimal settings. For another contract, reassess tick size, lot size, spread and depth. At a fixed cap and fee tier, compare net cost per 10,000 USDT, hourly turnover and the longest unhedged interval.
**局限。** 结果仅限于这组 ZECUSDT 样本，不能据此判定参数最优。更换合约时，按价格档、数量步长、价差与盘口深度重新检验阈值。固定单侧上限和费率档位，比较每万 USDT 成交的净损耗、每小时成交额和最长单边敞口时长。
