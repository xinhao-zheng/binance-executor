# Execution | 执行取舍

At equal turnover, a higher maker share reduces net cost only if fee savings exceed the added price loss.
成交额相同时，只有省下的手续费超过新增的价格损失，提高挂单占比才会降低净损耗。

At 400 USDT per side, a full futures round opens and closes both legs for about 1,600 USDT. A spot buy and sale total about 800 USDT. On a 400 USDT futures order, maker and taker rates of 0.0144% and 0.0360% differ by 0.0864 USDT. A 0.1% adverse move costs 0.40 USDT.
单侧 400 USDT，合约双侧开平一轮约成交 1,600 USDT，现货一买一卖约成交 800 USDT。合约挂单费率 0.0144%、吃单费率 0.0360% 时，单笔费差为 0.0864 USDT。单边逆向波动 0.1%，损失 0.40 USDT。

---

## Policy | 执行配置

[Stop and verify settlement](README.md#resume--续跑与升级) before switching. The letters name configurations in this document. Edit the existing fields in [config.toml](config.toml). E and G are replay benchmarks only.
切换前先用原配置[停机并核平](README.md#resume--续跑与升级)。字母只用于对照，在 [config.toml](config.toml) 中改写原有字段。E、G 仅供回放。

| Policy · 模式 | `quote_mode` | `entry_imbalance` | `allow_ioc` | `emergency_market` |
|---|---|---|---|---|
| **A** · Limit hedge · 限价补齐一次 | `"book"` | `"hedge"` | `true` | `true` |
| **B** · Reduce excess · 失衡减仓 | `"book"` | `"reduce"` | `true` | `true` |
| **C** · Limit exits only · 仅限价减仓 | `"book"` | `"reduce"` | `true` | `false` |
| **D** · Post only · 严格全挂单 | `"book"` | `"reduce"` | `false` | `false` |
| **E** · Market · 全部市价 | — | — | — | — |
| **F** · Wider quotes · 拉远报价 | `"edge"` | `"hedge"` | `true` | `true` |
| **G** · Legacy market hedge · 原版市价补齐 | — | — | — | — |

With 10 long and 6 short, A can add 4 short with one limit IOC if risk checks pass. B tries to close 4 long. After a full adjustment, both have zero net exposure. A still has 20 units to close, B has 12.
合约多 10、空 6 时，A 通过风控后可用一笔限价 IOC 补空 4，未补足的差额再减仓。B 只减多 4。足额成交后，两者净敞口均为零，A 仍需平仓 20，B 需平仓 12。

Spot uses a single inventory. A maps to B. If buys exceed sales by 4 XRP, deduct base-asset fees and round down to the lot step before selling the excess. IOC and market orders may only restore a verified difference.
现货只有一份库存，A 自动按 B 执行。若买入量比卖出量多 4 XRP，先扣除基础币手续费，再按数量步长向下取整，卖回差额。IOC 和市价单仅用于恢复已核实的库存差额。

C disables market exits. D also disables IOC, even on shutdown and recovery. Either may leave exposure. F widens paired quotes to cover two maker fees plus `edge_bps`. It follows A on futures and B on spot.
C 禁用市价，D 还禁用 IOC，停机和恢复时也不例外。两者均可能留下敞口。F 双侧报价预留两笔挂单费及 `edge_bps`，失衡时合约按 A、现货按 B 处理。

### Examples | 配置示例

The ZECUSDT template uses A with a 3,000,000 USDT target and a 1,000 USDT loss limit. These examples use `quote_mode = "book"`, `allow_ioc = true`, `emergency_market = true` and `entry_seconds = 30`. Use `fapi` for standard futures or `papi` for Portfolio Margin.
模板采用 ZECUSDT 合约 A，目标成交额 300 万 USDT，损耗上限 1,000 USDT。以下各组共用 `quote_mode = "book"`、`allow_ioc = true`、`emergency_market = true`、`entry_seconds = 30`。普通合约用 `fapi`，统一账户合约用 `papi`。

| Field · 字段 | Futures · 合约 A | Futures · 合约 B | Futures · 合约 D+ | Spot · 现货 B1 |
|---|---|---|---|---|
| `symbol` | `"ZECUSDT"` | `"ZECUSDT"` | `"ZECUSDT"` | `"XRPUSDC"` |
| `account` | `"papi"` | `"papi"` | `"papi"` | `"spot"` |
| `entry_imbalance` | `"hedge"` | `"reduce"` | `"reduce"` | `"reduce"` |
| `exposure_seconds` | 5 | 5 | 45 | 1 |
| `adverse_bps` | 8 | 8 | 16 | 8 |
| `exit_seconds` | 30 | 30 | 60 | 30 |

B1 changes only B’s exposure timer, from 5 s to 1 s. D+ retains B’s active exits and widens all three thresholds. Wide A applies the same thresholds to A. C, D and F retain the template thresholds. One basis point (bp) is 0.01%.
B1 仅将 B 的单边等待从 5 秒缩至 1 秒。D+ 保留 B 的主动退出，放宽三项阈值。宽 A 将相同阈值用于 A。C、D、F 沿用模板阈值。1 个基点（bp）为 0.01%。

**Spot E** · The XRP/USDC replay buys up to 400 USDC at market and immediately sells the filled XRP at market. Live spot entry always posts `LIMIT_MAKER`. No configuration enables E.
**现货 E** · XRP/USDC 回放按 400 USDC 上限市价买入，随即将买到的 XRP 市价卖出。实盘现货起始委托始终为 `LIMIT_MAKER`，没有切换到 E 的配置项。

**Task examples** · Set budgets before rebates in the quote currency. Change `batch` only for a new task.
**任务示例** · 预算以计价币为单位，按返佣前损耗设置。另开任务才换 `batch`。

| Field · 字段 | ZEC/USDT · Futures / 合约 | XRP/USDC · Spot / 现货 |
|---|---|---|
| `target_usdt` | `200_000` | `200_000` |
| `leg_usdt` | `400` | `400` |
| `max_loss_usdt` | `70` | `180` |
| `bnb_min` | `0` | `0.01` |
| `batch` | `"zec-01"` | `"xrp-01"` |

A positive `bnb_min` requires BNB discounts and the stated balance before entry. Actual fees come from fills.
`bnb_min` 为正时，报价前须确认已开启 BNB 抵扣且余额达标。实扣金额以成交回报为准。

---

## Settlement | 核平

`book` posts at the best bid and ask with GTX on futures and `LIMIT_MAKER` on spot. The template skips entry above an 8 bp spread. Repricing requires a quote age of 2 s and a midpoint move of 3 bp. After the first entry fill, price alone cannot trigger repricing.
`book` 在买一、卖一挂单，合约用 GTX，现货用 `LIMIT_MAKER`。模板在价差超过 8 个基点时暂停报价。挂单满 2 秒且中价移动达 3 个基点才允许改价。首笔成交后，开仓委托不再单凭中价变动改价。

**Exposure** · The timer starts when a fill creates an imbalance. If its sign persists across a poll, the timer and reference price carry over, including into exit. An adverse move of `adverse_bps` can trigger action before timeout, even before repricing is allowed. Each polling cycle adds a 0.6 s wait, so execution can lag the trigger.
**单边等待** · 造成失衡的成交启动计时。查单前后敞口同向，沿用原计时与参考价，转入收尾也不重置。逆向波动达到 `adverse_bps` 可提前处理。单边风控无需等满改价的 2 秒。每轮查询后等待 0.6 秒，实际处理可能晚于阈值。

**Deadlines** · With D+, an unmatched fill at 20 s leaves 10 s of entry time. At 30 s, cancel and post to reduce the excess. If still unmatched at 65 s, the 45 s exposure timer expires. The separate 60 s exit window covers both legs. Repricing resets neither clock.
**阶段时限** · 以 D+ 为例，第 20 秒首次失衡，开仓还剩 10 秒。第 30 秒撤余单，转挂单减仓。若仍同向失衡，第 65 秒达到单边 45 秒阈值。另计的 60 秒收尾时限由两侧共用。改价不重置计时。

**Active exits** · Cancel resting orders and verify positions or inventory first. A limit IOC fills within its price limit and cancels the remainder. `max_slip_bps` bounds the limit relative to the opposite best quote. A price breach, two empty exit IOCs or the IOC cap can trigger an uncapped market exit if enabled.
**主动退出** · 先撤余单，核对持仓或库存。限价 IOC 在限价内即时成交，余量撤销。`max_slip_bps` 限制 IOC 相对对手最优价的偏离。启用市价兜底后，价格越界、两次退出 IOC 零成交或达到次数上限时，可转市价，成交价不限。

A loss stop, shutdown or recovery can start settlement immediately. Each round permits at most 24 IOCs and 8 market orders across restarts. Unresolved orders and unmatched fills block new rounds.
触及损耗线、请求停机或恢复时，可立即收尾。每轮至多 24 笔 IOC、8 笔市价单，重启沿用计数。委托终态未明或成交未核平，禁止进入下一轮。

### Recovery | 异常恢复

Query by client ID or known spot order ID. Only futures may treat `-2013` as a rejection after 60 s without an exchange order ID. With a known ID, three consecutive `-2013` replies can trigger recovery. Resumption requires verified settlement and a nonzero cooldown. Transient read failures share two retries. The count resets when a normal trading round settles with at least one fill.
按客户端编号或已知现货订单号回查。未取得交易所订单号时，仅合约在提交超过 60 秒且仍返回 `-2013` 时可记为拒单。已有订单号后，连续三次返回 `-2013` 可触发恢复。核平且冷却时间非零才可续跑。各类可恢复查询中断共用两次续跑机会，正常成交并核平一轮后重置。

The Linux supervisor passes through exit codes 0, 1 and 2. Code 2 signals unverified settlement. Other exits trigger one recovery attempt. Network failure, rejected orders or host failure can leave exposure.
Linux 父进程原样返回退出码 0、1、2，其中 2 表示核平未获确认。其他退出状态触发一次恢复。断网、拒单或主机故障均可能留下敞口。

---

## Accounting | 核算

**Net cost = fees − trading P&L − signed funding.** Futures use realized P&L. Spot has no funding. Maker and taker shares use filled notional. Fees paid in BNB as a third asset use the fill minute’s price, revised at the minute close. Missing prices block new entries after settlement.
**净损耗 = 手续费 − 交易盈亏 − 资金费净收入。** 合约取已实现盈亏，现货无资金费。挂单与吃单占比按成交额计算。用第三币种 BNB 扣费时按成交分钟折算，收盘后校正。缺价时，核平后暂停开仓。

**Spot inventory** · Mark the change in base holdings at the last fill. Base fees reduce inventory and are valued at the fill price. Carry untradeable remainders. A balance mismatch blocks trading. Pair value includes price changes on the starting inventory and excludes third assets such as BNB.
**现货库存** · 库存差额按末笔成交价估值。基础币手续费从库存扣除，按成交价折算。不可交易的尾差结转，余额与账本不符即停。两币合计市值包含原持币涨跌，未计入两币以外的 BNB 余额，变动额可与交易净额不同。

**Loss limit** · Start with 1% of the budget, at least 1.5 quote units and at most the budget. Release the rest linearly with turnover. At 200,000 / 180, the allowance rises from 1.80 to 90.90 at halfway and 180 at target. Future rebates are excluded.
**损耗线** · 起始额度取预算的 1%，最低为 1.5 个计价币，最高不超过预算。余下额度按成交进度线性释放。目标 20 万、预算 180 时，起始额度 1.80，成交 10 万时为 90.90，达标时为 180。全程不预扣返佣。

Before quoting, reserve one maker and one taker fee on spot, two of each on futures. Futures `hedge` reserves room for price movement and IOC slippage. At 8 + 5 bp, the 400 cap permits 400 ÷ 1.0013 ≈ 399.48 per side before lot rounding. `reduce` uses 400. During execution, revalue an immediate exit.
报价前，现货预留一笔挂单和一笔吃单手续费，合约各两笔。合约 `hedge` 另为逆向波动与 IOC 滑点留出空间。按 8 + 5 个基点计算，单侧上限 400，按步长取整前可开 400 ÷ 1.0013 ≈ 399.48。`reduce` 按 400 计算。轮中按立即退出估算损耗。

Projected cost adds remaining turnover at the window or cumulative cost rate to the cost already incurred. Elapsed time includes pauses.
预计全程损耗 = 已发生损耗 + 剩余成交额 × 本窗或累计损耗率。累计用时含停机。

---

## Futures replay | 合约回放

[ZECUSDT aggregate trades · 聚合成交](https://data.binance.vision/?prefix=data/futures/um/daily/aggTrades/ZECUSDT/) · 2026-11-26 – 2026-12-11 · UTC+8 · [VIP 2 + BNB](https://www.binance.com/en/vip-institutional-services?tab=trader)

Quotes are inferred from trades at a one-tick spread. The baseline uses 400 USDT per side, 250 ms order latency, 3 ZEC ahead in queue and 3 ticks of taker slippage. A filled round adds 8 s, an empty attempt 3.5 s.
按聚合成交推算一档价差的盘口。基准单侧 400 USDT，报单延迟 250 毫秒，前方排队 3 ZEC，吃单额外滑点 3 档。成交轮另计 8 秒，空轮另计 3.5 秒。

### Completion | 达标与损耗

Passive orders can fill partially. The loss budget applies throughout. The 200,000 USDT run starts at 10:47:50 and 22:47:50 each day (70 USDT budget, 12 h observation). The 3,000,000 USDT run starts at 22:47:50 (1,000 USDT, 33 h). Windows overlap.
挂单可部分成交，损耗线全程生效。20 万组每天 10:47:50、22:47:50 起算，预算 70 USDT，观察 12 小时。300 万组每晚 22:47:50 起算，预算 1,000 USDT，观察 33 小时。各窗口有重叠。

| Policy · 模式 | 200k · 达标 | 3M · 达标 | Taker · 吃单额占比 | Net cost · 净损耗 (USDT) | Time · 耗时 (h) | Longest exposure · 最长单边 (s) |
|---|---:|---:|---:|---:|---:|---:|
| A | 27/32 | 16/16 | 17.6% | 854 | 13.49 | 7.0 |
| Wide A · 宽 A | 25/32 | 16/16 | 5.0% | 793 | 16.20 | 46.7 |
| B | 27/32 | 16/16 | 18.4% | 858 | 15.26 | 7.1 |
| C | 15/32 | 2/16 | — | — | — | — |
| D | 24/32 | 1/16 | — | — | — | — |
| D+ | 29/32 | 16/16 | 3.0% | 787 | 16.95 | 46.8 |
| F | 28/32 | 16/16 | 29.7% | 864 | 13.70 | 7.2 |

The last four columns cover policies that completed 3M on all 16 nights. Exposure is the maximum. The other three values are medians.
末四列仅比较 300 万组 16 晚均达标的配置。单边时长取最大值，其余取中位数。

At 200k, D left positions open in 8 windows. Doubling its exit window to 60 s removed the 4 timeouts but left 4 loss stops with open positions. D+ stopped flat in 3 windows on budget constraints. Its other 29 had median cost of 51.22 USDT and duration of 68.6 min.
20 万组中，D 有 8 次留仓。平仓时限延至 60 秒，4 次超时留仓消失，仍有 4 次触及损耗线后留仓。D+ 有 3 次因预算停机，均已空仓。其余 29 次的净损耗中位数为 51.22 USDT，耗时中位数为 68.6 分钟。

### D+ thresholds | D+ 逆向阈值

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

At 28 bp, 11 of 16 nights cost less than at 16 bp. All 16 took longer. In the 200k runs at 16 bp, raising the timer to 60 s left completions at 29/32 and raised the longest exposure from 46.6 to 61.6 s.
与 16 个基点相比，28 个基点有 11 晚损耗更低，16 晚耗时均更长。20 万组固定 16 个基点，将单边等待延至 60 秒，达标数仍为 29/32，最长单边敞口从 46.6 秒增至 61.6 秒。

### Limits | 合约样本边界

The earlier 3M replay assumed full fills and continued past the loss limit. D waited for the opposite fill. Its median cost of 792 USDT excludes the risk of unresolved exits. Median cost and time were 1,217 USDT and 4.7 h for E, 861 USDT and 9.2 h for G.
旧版 300 万回放假设整笔成交，触及损耗线后继续计算。D 持续等待另一侧成交，净损耗中位数 792 USDT 未计超时留仓风险。E 的净损耗与耗时中位数为 1,217 USDT、4.7 小时，G 为 861 USDT、9.2 小时。

At 16 bp, D+ reached 3M within 12 h on 0/16 nights at baseline and 11/16 with lower friction (100 ms latency, 1 ZEC ahead, 1 tick slippage, 6 s and 2.5 s overhead). The lowest median cost shifted from 28 to 50 bp.
D+ 取 16 个基点时，基准组在 12 小时内完成 300 万的次数为 0/16。将延迟降至 100 毫秒、排队量降至 1 ZEC、滑点降至 1 档，成交轮和空轮另计 6 秒和 2.5 秒，达标次数升至 11/16。净损耗中位数最低的阈值从 28 变为 50 个基点。

The model assumes full market fills and either full or zero IOC fills. It omits funding, market impact and API failures. Overlapping ZECUSDT windows cannot establish live completion probabilities or thresholds for another contract.
现版回放假设市价单全成，IOC 全成或零成交，未计资金费、市场冲击与接口故障。ZECUSDT 的重叠样本无法给出实盘达标概率。更换合约时须重新检验价格档、数量步长、价差与盘口深度。

---

## Spot replay | 现货回放

[Aggregate trades · 聚合成交](https://data.binance.vision/?prefix=data/spot/daily/aggTrades/) · 2026-12-02 – 2026-12-17 UTC · [VIP 2 + BNB](https://www.binance.com/en/fee/trading)

Each side quotes up to 400 in the quote currency. Modeled fees are 0.060% for makers and 0.07125% (USDC) or 0.075% (USDT) for takers. Automated runs pause for 10 s after three consecutive taker rounds.
金额以计价币为单位，单侧上限 400。模拟挂单费率为 0.060%，吃单费率为 0.07125%（USDC）或 0.075%（USDT）。自动执行组连续三轮吃单后暂停 10 秒。

### Spread | 价差与成交

Across the four pairs, order latency is 250 ms. Automated runs add 8 s per filled round. Amounts are medians across days. The first test covers 312 scenarios per pair at a fixed cost limit of 200 before rebates. The baseline assumes a one-tick spread, the median queue from 60 snapshots per pair and one extra tick per active fill.
四个交易对的对照实验均设报单延迟 250 毫秒，自动执行组每个成交轮另计 8 秒。金额取跨日中位数。首组每对 312 种情景，返佣前损耗线固定为 200。基准组按成交推定一档价差，排队量取每对 60 份快照的中位数，每笔吃单另付一档。

| Pair · 交易对 | D+ at 8 bp · 有成交天数 | Test cap · 对照上限 (bp) | B / D+ · 每万损耗 | D+ maker · 挂单额占比 |
|---|---:|---:|---:|---:|
| SOL/USDC | 16/16 | 8 | 9.20 / 9.28 | 75.3% |
| ALLO/USDT | 11/16 | 20 | 17.33 / 18.51 | 55.2% |
| XRP/USDC | 16/16 | 8 | 9.00 / 9.20 | 70.7% |
| KITE/USDT | 0/16 | 20 | 18.82 / 19.67 | 53.3% |

One KITE tick exceeded 8 bp throughout. The 20 bp cap tests sensitivity only. At the comparison caps, D+ raised maker share on 63 of 64 paired days and unit cost on 52.
KITE 全期一档即超过 8 个基点，延长挂单时间无效。20 个基点仅作敏感性检验。按对照上限比较，64 个配对日中，D+ 有 63 天挂单占比高于 B，52 天每万损耗也更高。

### Fee rebate | 返佣情景

The fixed-slippage and depth tables assume a 50% fee rebate. Price losses remain in full. On 280 in fees and 20 in price losses, the net cost is 160. Each policy column shows **turnover (10,000 quote units) / hours** at the first round end with cost after rebates ≥ 150. The live limit rises with turnover and excludes rebates.
固定滑点与盘口深度两表均假设实付手续费返还 50%，价格损失全额计入。手续费 280、价格损失 20，返佣后损耗为 160。各模式列为轮末返佣后损耗首次达到 150 时的**成交额（万）/ 耗时（小时）**。实盘损耗线随成交进度上升，不预扣返佣。

**Fixed slippage** · Same spread caps and queue estimates. Each active fill pays one extra tick.
**固定滑点** · 沿用对照价差上限和排队量，每笔吃单另付一档。

| Pair · 交易对 | B | B1 | D+ | E | Post then take · 0.5 s | Manual · 手工 |
|---|---:|---:|---:|---:|---:|---:|
| SOL/USDC | 25.24 / 3.47 | 26.38 / 3.94 | 24.72 / 5.73 | 24.43 / 1.00 | 24.47 / 1.17 | 24.51 / 0.85 |
| ALLO/USDT | 10.77 / 5.53 | 11.03 / 5.64 | 9.94 / 5.96 | 9.51 / 0.39 | 9.59 / 0.46 | 9.51 / 0.33 |
| XRP/USDC | 26.35 / 4.84 | 28.10 / 4.90 | 24.94 / 7.00 | 27.31 / 1.12 | 27.43 / 1.31 | 27.47 / 0.95 |
| KITE/USDT | 9.78 / 5.32 | 9.83 / 5.37 | 9.30 / 4.89 | 7.67 / 0.31 | 7.71 / 0.37 | 7.59 / 0.27 |

The last three columns model sequential buys and sells outside the engine. E crosses both sides. The 0.5 s case posts each leg, cancels, then takes the remainder. Manual assumes market fills 2 s apart every 10 s.
末三列只作对照，均先买后卖。E 两侧直接吃单。短挂组每侧挂 0.5 秒，撤单后吃余量。手工组假设每 10 秒一轮，买卖相隔 2 秒，均吃单。

With a turnover target of 300,000 instead of the 150 stop, SOL/USDC cost 179 USDC in 4.18 h under B and 184 USDC in 6.87 h under D+ after rebates.
取消 150 停止线，改测 SOL/USDC 成交 30 万。B 与 D+ 返佣后损耗中位数分别为 179、184 USDC，耗时中位数为 4.18、6.87 小时。

### Displayed depth | 盘口深度

[Ten levels · 现货十档](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md#partial-book-depth-streams) · 2026-12-18 16:51:04–17:06:04 UTC+8 · Local receipt time · 本地接收时间

Keep the same 16 trading days and 150 net threshold. Every 250 ms, use displayed depth for spreads, queue estimates and active fills, with no added tick. Reuse the 15-minute sample at eight offsets per day. Take medians across offsets, then days. Coverage measures when both best quotes could each fill 400.
沿用 16 日成交与返佣后 150 阈值。每 250 毫秒取最新十档，估算价差和排队量，吃单逐档计价，不另加滑点。每天从八个起点循环套用这 15 分钟盘口，先取日内中位数，再取跨日中位数。双侧足额指买一、卖一各能成交 400 的时间占比。

| Pair · 交易对 | Coverage · 双侧足额 | B | B1 | D+ | E | Manual · 手工 |
|---|---:|---:|---:|---:|---:|---:|
| SOL/USDC | 99.6% | 29.48 / 4.11 | 31.22 / 4.75 | 26.69 / 6.11 | 33.87 / 1.39 | 33.83 / 1.17 |
| ALLO/USDT | 0.0% | 13.08 / 5.50 | 13.47 / 5.71 | 12.06 / 6.30 | 11.94 / 0.49 | 11.92 / 0.42 |
| XRP/USDC | 94.6% | 29.92 / 5.41 | 32.02 / 5.62 | 26.66 / 7.31 | 35.63 / 1.46 | 35.59 / 1.23 |
| KITE/USDT | 43.1% | 15.15 / 6.24 | 15.32 / 6.56 | 13.01 / 6.23 | 13.75 / 0.56 | 13.71 / 0.48 |

**XRP/USDC** · E pays slippage on both sides. B1 can fill passively. Adding one tick to each active fill in the depth replay reduces turnover from 356,300 to 272,500 for E and from 320,200 to 281,100 for B1. The ranking reverses at the same rebate.
**XRP/USDC** · E 买卖两侧都承担滑点，B1 部分挂单成交。只在十档回放中给每笔吃单再加一档，E 的成交额从 35.63 万降至 27.25 万，B1 从 32.02 万降至 28.11 万。返佣比例未变，两者排序反转。

### Budget check | 预算复核

Both checks apply the pre-rebate loss limit at round end and reserve the next round’s fees before the BNB discount (0.70 USDC for a full XRP/USDC round). They omit intraround stops.
两组均在轮末检查返佣前损耗，按 BNB 抵扣前费率预留下轮手续费（XRP/USDC 满额一轮 0.70 USDC），未模拟轮内止损。

**200,000 / 70** · The futures budget was tested on spot B and D+ with an 8 bp spread cap on all four pairs and a second cap of 20 bp on ALLO and KITE. Of 192 windows, 42 had no fills. All 150 active windows stopped early, 116 for insufficient fee reserves.
**20 万 / 70** · 沿用合约预算，测试现货 B、D+。四对价差上限均取 8 个基点，ALLO、KITE 加测 20 个基点。192 个窗口中 42 个无成交，其余 150 个均提前停止，其中 116 个不足以预留下轮手续费。

**200,000 / 180** · In the XRP/USDC depth replay, B and B1 each completed 120/128 windows. With one extra tick per active fill, B fell to 48/128 and B1 to 116/128.
**20 万 / 180** · XRP/USDC 十档回放中，B 和 B1 均达标 120/128 次。每笔吃单多付一档，B 降至 48/128，B1 降至 116/128。

### B1 sensitivity | B1 参数敏感性

XRP/USDC · `entry_seconds` 30 → 15 · `hold_seconds` 2 → 1 · `poll_seconds` 0.6 → 0.3 · `reprice_bps` 3 → 2 · `adverse_bps` 8 → 4

Both settings keep the 1 s exposure timer. This replay uses two overlapping 12 h windows per day and checks the pre-rebate limit within rounds. It infers quotes from trades at a one-tick spread, with 600 USDC ahead in queue, 48 ms order latency and 0.175 ticks of extra slippage per active fill.
两组单边等待均为 1 秒。每天取两个重叠的 12 小时窗口，轮内检查返佣前损耗。按聚合成交推定一档价差，假设前方排队 600 USDC，报单延迟 48 毫秒，每笔吃单另计 0.175 档滑点。

| Target / limit · 目标 / 预算 (USDC) | B1 · 达标 | Adjusted · 联调达标 | Δ orders · 报单次数 | Δ time · 耗时 (s) | Δ cost · 返佣后损耗 (USDC) |
|---|---:|---:|---:|---:|---:|
| 100,000 / 90 | 30/32 | 29/32 | +86 | −40 | −0.44 |
| 200,000 / 180 | 31/32 | 31/32 | +161 | −39 | −1.07 |

Each Δ is the median paired difference (adjusted − B1) across windows both completed. Orders include rejected submissions. Costs assume a 50% fee rebate.
差值仅取两组均达标的窗口，逐窗相减（联调组 − B1）后取中位数。报单次数含拒单，损耗按实付手续费返还 50% 估算。

At 200,000, both settings had a median maker share of 50.4% and median fees of 131.16 USDC. More submissions did not improve completion counts at either target. The spot example retains B1.
20 万组中，两种配置的挂单额占比中位数均为 50.4%，手续费中位数均为 131.16 USDC。两个目标下，报单次数增加，达标次数均未增加。现货示例保留 B1。

### Limits | 现货样本边界

Within the 15-minute sample alone, each 10,000 cost B / D+ / E 4.25 / 3.47 / 4.47 on SOL and 3.76 / 3.16 / 4.24 on XRP. E simulated about 60,000 per pair. ALLO and KITE traded just 14,464 and 11,974. Their projected times omit market impact.
只回放采样期的同步成交，B / D+ / E 每万损耗在 SOL 为 4.25 / 3.47 / 4.47，在 XRP 为 3.76 / 3.16 / 4.24。E 每对模拟成交约 6 万，同期 ALLO、KITE 实际仅成交 1.45 万、1.20 万。忽略市场冲击会低估两对的耗时。

Repeating 15 minutes of depth cannot establish all-day liquidity. The B1 comparison uses an assumed queue size and overlapping windows. Completion counts do not estimate live probabilities.
重复套用 15 分钟的盘口无法证明全天深度稳定。B1 对照采用假定排队量，回放窗口相互重叠。达标次数不能直接换算为实盘概率。
