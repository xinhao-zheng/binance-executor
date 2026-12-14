# Execution | 执行取舍

Once one side fills, an adverse price move can cost more than the fee saved by waiting for a maker fill on the other side.
一侧已成交，另一侧仍在排队。此时若价格逆向变动，损失可能超过挂单省下的手续费。

---

## Exposure | 单边敞口

A full round opens and closes both sides. At 400 USDT per side it generates about 1,600 USDT of turnover. On one 400 USDT fill, the fee difference between 0.0144% and 0.0360% is 0.0864 USDT. A 0.1% adverse move on that open side costs 0.40 USDT.
双侧满额开平一轮，单侧 400 USDT 对应约 1,600 USDT 成交额。按挂单 0.0144%、吃单 0.0360% 计算，一笔 400 USDT 的费差为 0.0864 USDT。若只成交一侧，价格逆向变动 0.1% 就损失 0.40 USDT。

`book` joins the best bid and ask. `edge` allows for two maker fees plus `edge_bps`. GTX posts only. A limit IOC takes available liquidity within the limit and cancels the rest.
`book` 挂买一、卖一。`edge` 预留双边挂单费与 `edge_bps`。GTX 只挂单。限价 IOC 在限价内立即成交，余量撤销。

The polling loop waits 0.6 s between checks. Repricing requires 2 s and a 3 bp midpoint move. Once an entry fills in part, a price move alone no longer triggers a requote. Entry and exit each allow 30 s for passive orders. An imbalance triggers action after 5 s or an adverse 8 bp move, whichever comes first. Requests and verification take additional time.
每次轮询后等待 0.6 秒。挂满 2 秒且中价移动 3 个基点才允许改价。开仓已有成交后，单凭中价变动不再改价。开、平仓挂单时限各为 30 秒。单边敞口持续 5 秒或逆向移动 8 个基点即处理，取先到者。请求与核验另需时间。

With 10 long and 6 short, `hedge` attempts one IOC to open 4 short, then reduces any remaining gap. `reduce` closes 4 long directly. Full fills leave 20 or 12 units to unwind at zero net exposure.
多 10、空 6 时，`hedge` 尝试限价补空 4，未补足就减掉剩余差额。`reduce` 直接平多 4。若两种委托均能足额成交，净敞口都归零，待平数量分别为 20 和 12。

---

## Replay | 回放对照

**ZECUSDT · 3,000,000 USDT · 400 USDT per side / 单侧 · VIP 2 + BNB**

The legacy policy uses a market order after a 30-tick adverse move or a stage timeout (30 s entry, 45 s exit). The limit hedge allows one entry IOC within 5 bp of the opposite quote.
原版在价格逆向移动 30 档或超时后市价补齐，开、平仓时限分别为 30 秒和 45 秒。现版开仓仅补一次 IOC，限价相对对手最优价最多偏离 5 个基点。

| Execution · 执行 | Taker · 吃单额占比 | Cost · 净损耗 USDT | Time · 小时 | Longest gap · 最长单边秒数 |
|---|---:|---:|---:|---:|
| Market · 全部市价 | 100.0% | 1,217 | 4.7 | — |
| Post only · 全部挂单 | 0.0% | 792 | 11.2 | 96.7 |
| Wider quotes · 拉远报价 | 27.1% | 865 | 13.3 | 7.2 |
| Legacy market hedge · 原版市价补齐 | 16.2% | 861 | 9.2 | 38.9 |
| Limit hedge · 现版限价补齐 | 16.3% | 857 | 12.8 | 7.5 |

Figures are medians across 16 nights except for the longest gap. Market fills are assumed simultaneous. The replay continues past the loss limit to compare equal turnover.
除最长单边取样本最大值外，其余各列取 16 晚中位数。全市价假设两侧同步成交。为比较等额成本，回放触线后仍算至目标，实盘可提前停止。

Post-only execution saved 65 USDT in median cost. Its longest unhedged interval was 96.7 s, against 7.5 s for the limit hedge. Neither figure bounds future exposure.
相较限价补齐，全挂单的净损耗中位数低 65 USDT，最长单边从 7.5 秒延至 96.7 秒。实盘可能更长。

At 300, 400, 600 and 800 USDT per side, median time for the limit hedge fell from 16.9 to 12.8, 8.7 and 6.6 hours. Median cost stayed within 857–864 USDT. Doubling size doubles the loss on the same unhedged move.
现版单侧取 300、400、600、800 USDT，耗时依次为 16.9、12.8、8.7、6.6 小时，净损耗中位数落在 857–864 USDT。单侧金额翻倍，同幅逆向波动下的单边损失也翻倍。

> [Binance aggregate trades](https://data.binance.vision/?prefix=data/futures/um/daily/aggTrades/ZECUSDT/) · 2026-11-26 – 2026-12-11 · 22:47:50 UTC+8 · [Fees · 费率](https://www.binance.com/en/vip-institutional-services?tab=trader)
>
> Slow scenario · 250 ms latency, 3 ZEC ahead, 3 ticks of extra taker slippage, 8 s per filled round and 3.5 s per empty attempt.
>
> 偏慢档 · 报单延迟 250 毫秒，前方排队 3 ZEC，吃单额外滑点 3 档。成交轮另计 8 秒，空轮另计 3.5 秒。

In a separate 14-night replay without queueing, shortening the imbalance timer from 5 s to 3 s raised taker share from 15.9% to 21.2%.
另一次 14 晚回放未模拟排队。单边等待从 5 秒缩至 3 秒，吃单占比从 15.9% 升至 21.2%。

**Limits.** The model assumes a one-tick spread and omits partial fills, funding and size-dependent impact. Repricing and cooldown differ between versions. The 4 USDT gap cannot isolate the effect of order type.
**边界。** 回放假设买卖价差一档，未模拟部分成交、资金费和随单量变化的市场冲击。两版改价和冷却规则也有差异，无法把 4 USDT 的差距单独归因于补单方式。

---

## Settlement | 核平

Cancel outstanding orders and verify both positions before reducing exposure. With `emergency_market` enabled, a price breach, two empty exit IOCs or the IOC limit can trigger a market close. Each round allows at most 24 IOCs and 8 market orders. Restarting preserves both counts.
先撤余单，核对双向持仓，只减已确认的余量。启用 `emergency_market` 后，价格越界、两次平仓 IOC 零成交或用尽 IOC 次数可触发市价平仓。每轮至多 24 笔 IOC、8 笔市价单，重启沿用计数。

An order with unknown status is checked by its original ID and counts as rejected if Binance cannot find it a minute after submission. An unresolved fill blocks the next round. On Linux the parent passes through exit codes 0, 1 and 2. For any other exit it attempts recovery once. Network failure, rejected orders or host failure can leave positions open.
委托结果不明时按原编号核查，提交一分钟后币安仍查不到即视为被拒。成交未核平，禁止进入下一轮。Linux 父进程收到退出码 0、1、2 时原样返回，包括「未核平」时的 2。其他退出状态才触发一次恢复。断网、拒单或主机故障均可能留下仓位。

---

## Accounting | 核算

**Net cost = fees − realized P&L − signed funding.** Maker and taker shares use filled notional. BNB fees use the price for the fill minute and are revised at the minute close. Missing prices pause new entries after settlement.
**净损耗 = 手续费 − 已实现盈亏 − 资金费净收入。** 挂吃占比按成交额计算。BNB 手续费按成交分钟折算，收盘后校正。缺价时核平后暂停开仓，补价再复核。

The initial allowance is 1% of the budget, floored at 1.5 USDT and capped at the budget. Turnover releases the balance linearly. Entry requires room for two maker and two taker fees. A round also checks the estimated cost of closing immediately.
起始额度取预算的 1%，最低 1.5 USDT，最高不超过预算。余下额度按成交进度线性释放。开仓前预留两笔挂单和两笔吃单手续费，轮中按立即平仓估算损耗。

Projected cost adds the remaining turnover times the observed cost rate to the cost already incurred. Cumulative time includes pauses. Equity also reflects collateral prices, transfers and unrealized P&L.
预计全程净损耗 = 已发生净损耗 + 剩余成交额 × 本窗或累计净损耗率。累计用时含停机。账户净值还受抵押物价格、转账与浮动盈亏影响。

Across contracts, hold size and fee tier fixed. Compare net cost per 10,000 USDT of turnover, hourly turnover and the longest unhedged interval.
跨合约比较时，固定单侧金额和费率档位，核对每万 USDT 成交的净损耗、每小时成交额与最长单边敞口时长。
