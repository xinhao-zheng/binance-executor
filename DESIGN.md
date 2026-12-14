# Execution | 执行取舍

Once one side fills, an adverse price move can cost more than the fee saved by waiting for a maker fill on the other side.
一侧已成交，另一侧仍在排队。此时若价格逆向变动，损失可能超过挂单省下的手续费。

---

## Exposure | 单边敞口

A full round opens and closes both sides. At 400 USDT per side it generates about 1,600 USDT of turnover. On one 400 USDT fill, the fee difference between 0.0144% and 0.0360% is 0.0864 USDT. A 0.1% adverse move on that open side costs 0.40 USDT.
双侧满额开平一轮，单侧 400 USDT 对应约 1,600 USDT 成交额。按挂单 0.0144%、吃单 0.0360% 计算，一笔 400 USDT 的费差为 0.0864 USDT。若只成交一侧，价格逆向变动 0.1% 就损失 0.40 USDT。

`book` joins the best bid and ask. `edge` allows for two maker fees plus `edge_bps`. GTX posts only. A limit IOC takes available liquidity within the limit and cancels the rest.
`book` 挂买一、卖一。`edge` 预留双边挂单费与 `edge_bps`。GTX 只挂单。限价 IOC 在限价内立即成交，余量撤销。

Under the repository settings, the loop waits 0.6 s between checks. Repricing requires a quote age of 2 s and a midpoint move of 3 bp. After the first entry fill, price alone no longer triggers a requote.
按仓库配置，每次轮询后等待 0.6 秒。挂单满 2 秒且中价移动 3 个基点才允许改价。开仓首笔成交后，单凭中价变动不再改价。

Entry and exit each allow 30 s for passive orders. An entry imbalance triggers action after 5 s or an adverse move of 8 bp, whichever comes first. Cancellation, verification and execution take additional time.
开、平仓挂单时限各为 30 秒。开仓失衡持续 5 秒或价格逆向移动 8 个基点，先到者触发处理。撤单、核验和成交另需时间。

With 10 long and 6 short, `hedge` may submit one IOC to open 4 short if risk checks pass. It then tries to reduce any remaining gap. `reduce` only attempts to close 4 long. Full fills leave 20 or 12 units to unwind at zero net exposure.
多 10、空 6 时，`hedge` 通过风控后最多用一笔 IOC 补空 4，差额未补足再尝试减仓。`reduce` 只尝试平多 4。若均足额成交，净敞口都归零，待平数量分别为 20 和 12。

---

## Policy | 执行配置

A is the policy in [config.toml](config.toml). The letters label comparisons. Match the four fields in one row after [stopping and verifying settlement](README.md#resume--续跑与升级). E and G exist only in replay.
[config.toml](config.toml) 采用 A。字母仅用于对照。[停机并核平](README.md#resume--续跑与升级)后，按同一行核对四项。E、G 仅供回放。

| Policy · 编号 | `quote_mode` | `entry_imbalance` | `allow_ioc` | `emergency_market` |
|---|---|---|---|---|
| **A** | `"book"` | `"hedge"` | `true` | `true` |
| **B** | `"book"` | `"reduce"` | `true` | `true` |
| **C** | `"book"` | `"reduce"` | `true` | `false` |
| **D** | `"book"` | `"reduce"` | `false` | `false` |
| **F** | `"edge"` | `"hedge"` | `true` | `true` |

The four fields govern quotes, imbalance handling and exits. The cap, timers and loss budget are independent settings. At a 400 USDT cap, `hedge` reserves 8 bp for adverse movement and 5 bp for the IOC price limit. Before lot rounding, the entry cap is 400 ÷ 1.0013 ≈ 399.48 USDT. `reduce` uses 400 USDT.
四项决定报价、失衡处理和平仓方式。单侧上限、时限和损耗预算独立设定，切换时无需联动调整。单侧上限取 400 USDT 时，`hedge` 为逆向波动和 IOC 限价分别预留 8 和 5 个基点。按数量步长取整前，开仓上限为 400 ÷ 1.0013 ≈ 399.48 USDT。`reduce` 按 400 USDT 计算。

Only F uses `edge_bps = 1`. The IOC limit (`max_slip_bps = 5`) is measured from the opposite best quote. Market orders can only close verified positions and have no price cap.
仅 F 用到 `edge_bps = 1`。`max_slip_bps = 5` 限制 IOC 相对对手最优价的偏离。市价单只平已核实的持仓，成交价不限。

A, B and F allow IOC and emergency market exits. C has no market fallback. D also disables IOC exits, even during shutdown and recovery.
A、B、F 允许限价 IOC 平仓和市价兜底。C 无市价兜底。D 还禁用 IOC，停机与恢复时也无法主动吃单平仓。

---

## Replay | 回放对照

**ZECUSDT · 3,000,000 USDT · 400 USDT cap per side / 单侧上限 · VIP 2 + BNB**

| Execution · 执行 | Taker · 吃单额占比 | Cost · 净损耗 USDT | Time · 小时 | Max gap · 最长单边敞口 (s) |
|---|---:|---:|---:|---:|
| **A** · Limit hedge · 限价补齐一次 | 16.3% | 857 | 12.8 | 7.5 |
| **B** · Passive entry · 挂单开仓，失衡减仓 | 17.2% | 857 | 14.4 | 7.5 |
| **C** · Limit exits · 限价减仓，无市价兜底 | — | — | — | — |
| **D** · Post only · 全挂单参考 | 0.0% | 792 | 11.2 | 96.7 |
| **E** · Market · 全部市价 | 100.0% | 1,217 | 4.7 | — |
| **F** · Wider quotes · 扩大报价间距 | 27.1% | 865 | 13.3 | 7.2 |
| **G** · Legacy market hedge · 原版市价补齐 | 16.2% | 861 | 9.2 | 38.9 |

The longest gap is the maximum over 16 nights. Other figures are medians. B is a supplemental simulation under the same assumptions. C was not tested. Replays continue past the loss limit to compare equal turnover. Live execution may stop earlier.
最长单边敞口取 16 晚最大值，其余各列取中位数。B 为同条件补充模拟，C 未单独回放。为比较等额成本，回放触及损耗线后仍算至目标，实盘可提前停止。

In replay, D waits for the other side to fill. In live execution, D posts a closing order for the excess and may stop with a position open. E assumes simultaneous market fills. G crosses at market after a 30-tick adverse move or a timeout (30 s entry, 45 s exit).
D 在回放中等待另一侧成交，实盘则挂单减掉多余仓位，停机时仍可能留仓。E 假设两侧市价同步成交。G 在逆向移动 30 档或超时后市价补齐，开、平仓时限分别为 30 秒和 45 秒。

> [Binance aggregate trades](https://data.binance.vision/?prefix=data/futures/um/daily/aggTrades/ZECUSDT/) · 2026-11-26 – 2026-12-11 · 22:47:50 UTC+8 · [Fees · 费率](https://www.binance.com/en/vip-institutional-services?tab=trader)
>
> Slow scenario · 250 ms latency, 3 ZEC ahead, 3 ticks of extra taker slippage, 8 s per filled round and 3.5 s per empty attempt.
>
> 偏慢档 · 报单延迟 250 毫秒，前方排队 3 ZEC，吃单额外滑点 3 档。成交轮另计 8 秒，空轮另计 3.5 秒。

**Comparison.** A and B hold the cap and triggers fixed to compare imbalance handling. Both median costs round to 857 USDT. Median time was 1.6 h shorter for A. D reduced median cost by 65 USDT relative to A, while the longest gap rose from 7.5 to 96.7 s.
**对照。** A、B 固定单侧上限和触发阈值，只比较失衡处理。两者净损耗中位数取整后均为 857 USDT，A 的耗时中位数短 1.6 小时。D 比 A 少耗 65 USDT，最长单边敞口从 7.5 秒延至 96.7 秒。

For A, caps of 300, 400, 600 and 800 USDT gave median times of 16.9, 12.8, 8.7 and 6.6 h. Median cost stayed within 857–864 USDT. Doubling the exposed amount doubles the loss on the same adverse move.
A 的单侧上限取 300、400、600、800 USDT，耗时中位数依次为 16.9、12.8、8.7、6.6 小时，净损耗中位数在 857–864 USDT 之间。实际单边敞口翻倍，同幅逆向波动下的损失也翻倍。

In a separate 14-night replay without queueing, shortening the imbalance timer from 5 s to 3 s raised taker share from 15.9% to 21.2%.
另一次 14 晚回放未模拟排队。单边等待从 5 秒缩至 3 秒，吃单占比从 15.9% 升至 21.2%。

**Limits.** The model assumes a one-tick spread and omits partial fills, funding and size-dependent impact. A and G also differ in repricing and cooldown. Their 4 USDT gap cannot isolate the effect of order type. The sample cannot establish optimal settings.
**局限。** 回放假设买卖价差一档，未模拟部分成交、资金费和随单量变化的市场冲击。A、G 的改价和冷却规则也有差异，无法把 4 USDT 的差距单独归因于补单方式。样本不足以证明参数最优。

---

## Settlement | 核平

Cancel outstanding orders and verify both positions before reducing exposure. With `emergency_market` enabled, a price breach, two empty exit IOCs or the IOC limit can trigger a market close. Each round allows at most 24 IOCs and 8 market orders. Restarting preserves both counts.
先撤余单，核对双向持仓，只减已确认的余量。启用 `emergency_market` 后，价格越界、两次平仓 IOC 零成交或用尽 IOC 次数可触发市价平仓。每轮至多 24 笔 IOC、8 笔市价单，重启沿用计数。

The executor queries an unresolved order by its original client ID. It records a local rejection on `-2013` only if no exchange order ID is known and more than 60 s have elapsed since submission. Unresolved fills block the next round.
委托状态不明时，按原客户端编号回查。仅当未取得交易所订单号、提交已超过 60 秒且回查仍返回 `-2013` 时，本地才记为拒单。成交未核平，禁止进入下一轮。

On Linux the parent passes through exit codes 0, 1 and 2, including 2 for unverified settlement. For any other exit it attempts recovery once. Network failure, rejected orders or host failure can leave positions open.
Linux 父进程原样返回退出码 0、1、2。未核平时返回 2。其他退出状态才触发一次恢复。断网、拒单或主机故障均可能留下仓位。

---

## Accounting | 核算

**Net cost = fees − realized P&L − signed funding.** Maker and taker shares use filled notional. BNB fees use the price for the fill minute and are revised at the minute close. Missing prices pause new entries after settlement.
**净损耗 = 手续费 − 已实现盈亏 − 资金费净收入。** 挂吃占比按成交额计算。BNB 手续费按成交分钟折算，收盘后校正。缺价时核平后暂停开仓，补价再复核。

The initial allowance is 1% of the budget, floored at 1.5 USDT and capped at the budget. Turnover releases the balance linearly. Entry requires room for two maker and two taker fees. A round also checks the estimated cost of closing immediately.
起始额度取预算的 1%，最低 1.5 USDT，最高不超过预算。余下额度按成交进度线性释放。开仓前预留两笔挂单和两笔吃单手续费，轮中按立即平仓估算损耗。

Projected cost adds the remaining turnover times the observed cost rate to the cost already incurred. Cumulative time includes pauses. Equity also reflects collateral prices, transfers and unrealized P&L.
预计全程净损耗 = 已发生净损耗 + 剩余成交额 × 本窗或累计净损耗率。累计用时含停机。账户净值还受抵押物价格、转账与浮动盈亏影响。

Across contracts, hold the cap per side and fee tier fixed. Compare net cost per 10,000 USDT of turnover, hourly turnover and the longest unhedged interval.
跨合约比较时，固定单侧上限和费率档位，核对每万 USDT 成交的净损耗、每小时成交额与最长单边敞口时长。
