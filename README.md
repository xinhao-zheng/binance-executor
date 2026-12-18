# binance-executor

One Binance symbol per task. USDT perpetuals close both legs in Hedge Mode. Spot restores the starting inventory, carrying any untradeable remainder. Both require zero open orders and matched fills.
每个任务只交易一个标的。USDT 永续合约逐侧平仓，现货恢复起始库存并结转不可交易的尾差。两者均须清空委托、逐单核平成交量与金额。

---

## Layout | 目录

```text
.
├── core/             # orders, ledger and reports · 委托、账本与报告
├── main.py           # checks, execution and recovery · 自检、执行与恢复
├── perp              # tmux controls · 会话控制
├── config.toml       # task and credentials · 任务参数与凭据
├── requirements.txt  # Matplotlib
├── README.md         # deployment and operation · 部署与操作
├── DESIGN.md         # execution and accounting · 执行与核算
└── LICENSE           # MIT
```

Run `~/perp` from any directory. `~/binance-executor/` holds the environment (`.venv/`), SQLite ledger (`data/`) and log (`logs/run.log`).
任意目录均可调用 `~/perp`。项目位于 `~/binance-executor/`，内含虚拟环境 `.venv/`、SQLite 账本目录 `data/` 和日志 `logs/run.log`。

[Configuration examples · 配置示例](DESIGN.md#examples--配置示例) · [Futures replay · 合约回放](DESIGN.md#futures-replay--合约回放) · [Spot replay · 现货回放](DESIGN.md#spot-replay--现货回放)

---

## Install | 部署

**Windows PowerShell** · For a new server, replace `SERVER_IP` and run from the project root. Upload a blank credential template. For an existing task, see [Resume](#resume--续跑与升级) or [Migration](#migration--目录迁移).
新服务器首次部署时，替换 `SERVER_IP`，在项目根目录执行。上传的模板须留空凭据。已有任务见[续跑与升级](#resume--续跑与升级)或[目录迁移](#migration--目录迁移)。

```powershell
$server = 'ubuntu@SERVER_IP'
ssh $server 'mkdir -m 700 binance-executor'
if ($LASTEXITCODE -eq 0) {
    scp -r core main.py config.toml requirements.txt "${server}:binance-executor/"
    if ($LASTEXITCODE -eq 0) { scp perp "${server}:perp" }
}
```

**Ubuntu 24.04 · Python 3.12** · Connect with `ssh $server` or Termius. If SFTP placed `perp` inside the project, first run `install -m 700 ~/binance-executor/perp ~/perp`.
用 `ssh $server` 或 Termius 登录。若用 SFTP 将 `perp` 一并传入项目目录，先执行一次 `install -m 700 ~/binance-executor/perp ~/perp`。

```bash
cd "$HOME/binance-executor" &&
chmod 700 "$HOME/perp" &&
chmod 600 config.toml &&
sudo apt-get update &&
sudo apt-get install -y python3-venv ca-certificates tmux nano &&
/usr/bin/python3 -m venv .venv &&
.venv/bin/python -m pip install -r requirements.txt &&
.venv/bin/python -m pip check
```

`700` lets only the owner run `~/perp`. `600` grants only the owner read/write access to `config.toml`. The executor rejects any group or public access to the file.
`700` 仅允许所有者执行 `~/perp`。`600` 仅允许所有者读写 `config.toml`。若同组或其他用户仍有权限，程序拒绝访问账户。

---

## Configuration | 配置

```bash
cd "$HOME/binance-executor" && nano config.toml
```

The credentials in `config.toml` are blank by default. Enter credentials only on the server. Use a dedicated account, restrict the HMAC key to the server IP and grant only the permissions required.
`config.toml` 中的凭据默认为空。仅在服务器填写凭据。使用独立账户，限制 HMAC 密钥的出口 IP，只授必要权限。

| Field · 字段 | Meaning · 含义 |
|---|---|
| `account` | `papi` Portfolio Margin · 统一账户合约 / `fapi` standard or Multi-Assets · 普通或联合保证金合约 / `spot` cash · 现货 |
| `api_key` · `api_secret` | Setting either `MAKER_API_KEY` or `MAKER_API_SECRET` overrides both fields. `~/perp start` requires matching values in SSH and tmux. · 任一环境变量存在时，两项均从环境读取。`~/perp start` 要求 SSH 与 tmux 中的这两项一致。 |
| `wecom_key` | Full WeCom webhook URL. Leave blank for local output. · 填完整群机器人地址，留空仅本地输出。 |

**Futures** · The template uses ZECUSDT with policy A. Verify Hedge Mode, leverage and collateral.
**合约** · 模板采用 ZECUSDT 的 A 模式。核对双向持仓、杠杆和保证金。

**Spot** · Set `account = "spot"` and a USDT or USDC pair such as `symbol = "XRPUSDC"`. Spot maps `hedge` to `reduce`. Fund both sides before the first attempt. At 400 per side, allow about 400 USDC and 400 USDC worth of XRP, plus a buffer for fees and buybacks. Other trades or transfers of XRP break inventory reconciliation.
**现货** · 设 `account = "spot"`，填写 USDT 或 USDC 交易对，如 `symbol = "XRPUSDC"`。现货将 `hedge` 按 `reduce` 处理。单侧 400 时，首次试单前备足约 400 USDC 和等值约 400 USDC 的 XRP，另留手续费与回购余量。任务期间另行交易或划转 XRP 会导致库存不符。

**Budget** · Changing markets preserves `target_usdt`, `leg_usdt` and `max_loss_usdt`. Review all three in the quote currency against the [examples](DESIGN.md#examples--配置示例). The loss limit excludes rebates. Market exits have no price cap and can exceed the limit. `target_hours` only tracks progress.
**预算** · 切换市场会保留 `target_usdt`、`leg_usdt` 和 `max_loss_usdt`。按[配置示例](DESIGN.md#examples--配置示例)逐项核对，USDC 交易对的三项金额均按 USDC 计算。损耗线不预扣返佣。市价收尾不限价，损耗可能超限。`target_hours` 只跟踪进度。

---

## Check | 自检

`~/perp status` checks the session, positions or inventory, and open orders. `main.py check` checks account settings and quotes. Neither submits orders or verifies order placement.
`~/perp status` 查会话、持仓或库存及委托，`main.py check` 核对账户设置和盘口。两者均不下单，无法验证实际下单权限。

```bash
cd "$HOME/binance-executor" &&
~/perp status &&
.venv/bin/python -B main.py check
```

With a webhook and `report_start = true`, both `check` and live startup require WeCom to acknowledge the notification.
配置群机器人且 `report_start = true` 时，`check` 和实盘启动都需要企业微信确认收件。

Optional checks from the project directory · 在项目目录内按需执行

| Command · 命令 | Output · 输出 |
|---|---|
| `.venv/bin/python -B main.py preview` | Public quotes, no key required. · 免密钥查盘口。 |
| `.venv/bin/python -B main.py demo` | Requires a webhook. Sends real balances and simulated fills. · 需配置企业微信。发送模拟图文，资产实读，成交模拟。 |

---

## Run | 实盘

**First spot run** · For a new task, try `leg_usdt = 20` and `max_attempts = 1` if the pair allows that size. Repeat [Check](#check--自检). One attempt may submit several orders or get no fills. The count persists across restarts.
**现货首轮** · 新任务可在交易规则允许时先设 `leg_usdt = 20`、`max_attempts = 1`，重新[自检](#check--自检)。一次尝试可能涉及多笔委托，也可能零成交。重启沿用累计次数。

**Live orders** · Start once after the old session exits and checks pass. Require no open orders, both futures legs flat or spot inventory reconciled. Verify a filled round and settlement before increasing size or removing the attempt limit (`0`).
**实盘委托** · 确认原会话已退出、自检通过、无挂单。合约多空分别归零，现货库存与账本相符。只启动一次。确认实际成交并核平后，再提高单侧金额或取消次数限制（`0`）。

```bash
~/perp start
```

| Action · 操作 | Command · 命令 |
|---|---|
| Session and account · 会话与账户 | `~/perp status` |
| View only · 只读查看 | `~/perp watch` |
| Detach · 保持后台运行 | `Ctrl+B`, then `d` · 松开后按 `d` |
| Request shutdown · 请求停机 | `~/perp stop` · `~/perp delete` |
| Follow the log · 查看日志 | `tail -F ~/binance-executor/logs/run.log` |

On target, risk stop or shutdown, the executor cancels task orders and attempts to settle verified exposure under the [exit rules](DESIGN.md#settlement--核平). `stop` and `delete` wait up to 120 s and never force termination.
达标、触发风控停机或收到停机请求后，程序停止开新单，尝试撤销任务余单，按[退出规则](DESIGN.md#settlement--核平)处理已核实的敞口。`stop` 与 `delete` 最多等 120 秒，超时不强杀。

From `watch`, detach before running `~/perp stop`. If the tool cannot identify the worker, use `tmux attach -t =perp`, verify the trading window and press `Ctrl+C` once.
在 `watch` 中，先按 `Ctrl+B`，松开后按 `d`，再执行 `~/perp stop`。若无法识别交易进程，用 `tmux attach -t =perp` 进入交互窗口，核对后按一次 `Ctrl+C`，等待收尾。

---

## Recovery | 核查与恢复

Trading may continue after a missed report. Check positions and orders on Binance. WeCom delivery can fail. The executor has no separate liquidation alert.
收到「本期报告未完成」时，交易可能仍在继续。先查币安持仓和委托。企业微信可能漏报，程序未单独监听交易所强平。

```bash
~/perp status
tail -n 30 ~/binance-executor/logs/run.log
```

`status` returns 2 for open orders, futures positions, an unfinished spot round or an inventory mismatch. Verify the latest settlement log. Equal long and short positions still require closure.
有挂单、合约持仓、现货未结轮次或库存不符时，`status` 返回 2。重启前核对本次日志中的「空仓已核平」或「库存已核平」。合约多空等量仍须分别平仓。

For an unfinished round, wait for the worker to exit. Choose one command in `~/binance-executor`.
若有未结轮次，先确认原进程已退出，再到 `~/binance-executor` 下选择一条命令。

| Command · 命令 | Effect · 作用 |
|---|---|
| `.venv/bin/python -B main.py recover` | **Live** · Cancel task orders and attempt settlement, then exit. **实盘** · 尝试撤销任务委托并处理已核实的敞口，随后退出。 |
| `.venv/bin/python -B main.py reconcile` | After settlement with no open orders, reconcile the local ledger. · 平仓或恢复库存且无挂单后，仅核对并补记本地账本。 |

For a spot request without an order ID, `reconcile` can clear a single pending record after 60 s only if the original ID is absent and order history, fills and inventory agree. It never resubmits.
现货仅剩一笔无订单号的待确认委托时，提交满 60 秒后可用 `reconcile` 复核。仅在原编号查无此单、订单历史、成交与库存均核实后结案，不补发委托。

With an unfinished round, `start` only attempts recovery. Recheck the log and `status` before resuming.
有未结轮次时，`start` 仅尝试恢复，随后退出。续跑前复查日志和 `status`。

---

## Resume | 续跑与升级

**Same task** · Keep `data/` and the same `account`, effective `api_key`, `symbol` and `batch`. Changing the webhook preserves progress. A new target or budget recalculates the loss limit on restart.
**原任务续跑** · 保留 `data/`，确保 `account`、实际使用的 `api_key`、`symbol` 和 `batch` 不变，成交和损耗继续累计。更换群机器人不影响进度。修改目标或预算后，重启时重算损耗线。

**Configuration** · Stop and verify settlement under the original settings. `status` follows the configured symbol and task. Stopping preserves permissions. Restore them after replacing `config.toml`.
**更换配置** · 用原配置停机并核平。切换后 `status` 只查新配置对应的标的和任务。正常停机不改变权限。重新上传 `config.toml` 后，执行下列命令恢复权限。

```bash
chmod 600 ~/binance-executor/config.toml
```

**Trading code** · If a task is running, run `~/perp stop` and verify settlement before replacing files. Update `main.py`, `core/` and `~/perp` from the same version. Keep `config.toml`, `data/`, `logs/` and `.venv/`. Update `requirements.txt` and reinstall dependencies if they change.
**更新交易代码** · 如有运行中的任务，先用旧版 `~/perp stop` 停机并核平。用同一版本替换 `main.py`、`core/` 和 `~/perp`，保留服务器的 `config.toml`、`data/`、`logs/` 和 `.venv/`。依赖有变时更新 `requirements.txt` 并重装依赖。

```bash
chmod 700 ~/perp && ~/perp status
```

**Restart** · Repeat [Check](#check--自检), then run `~/perp start` once.
**重新启动** · 重复[自检](#check--自检)，通过后执行一次 `~/perp start`。

### Migration | 目录迁移

**Once per legacy server** · Use the old `~/perp` to stop any active session. Verify settlement and run `~/perp status` with the old configuration. Move the project with its ledger. Keep the shortcut and tmux session name `perp`.
**旧服务器仅一次** · 如有会话，用旧版 `~/perp stop` 停机。保留原配置，核对收尾日志并执行 `~/perp status`。确认核平后连同账本迁移。快捷命令和 tmux 会话名仍为 `perp`。

```bash
cd "$HOME" &&
test ! -e binance-executor &&
mv -T binance-perp-executor binance-executor &&
cd binance-executor &&
mv -T .venv .venv.previous
```

Upload `core/`, `main.py`, `requirements.txt` and `perp` to `~/binance-executor/`. Keep the server’s `config.toml`, `data/` and `logs/`. Rebuild the environment at the new path, then repeat [Check](#check--自检).
将新版 `core/`、`main.py`、`requirements.txt` 和 `perp` 上传到 `~/binance-executor/`。保留服务器的 `config.toml`、`data/` 与 `logs/`。在新路径重建环境，再执行[自检](#check--自检)。

```bash
cd "$HOME/binance-executor" &&
install -m 700 perp "$HOME/perp" &&
chmod 600 config.toml &&
/usr/bin/python3 -m venv .venv &&
.venv/bin/python -m pip install -r requirements.txt &&
.venv/bin/python -m pip check
```

---

## Encoding | 编码

UTF-8, no BOM, LF line endings. · UTF-8，无 BOM，LF 换行。

---

## License | 许可

MIT (see `LICENSE`). · MIT（见 `LICENSE`）。
