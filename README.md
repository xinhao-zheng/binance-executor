# binance-perp-executor

A single-contract executor for Binance USDT perpetuals in Hedge Mode. A round closes only when both positions are flat, all orders have cleared and every fill matches the ledger.
币安 USDT 永续合约执行器，单合约、双向持仓。多空分别归零、委托清空、成交逐笔核平，一轮才结束。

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
└── DESIGN.md         # execution and accounting · 执行与核算
```

On the server, `~/perp` sits beside `~/binance-perp-executor/`. Installation creates `.venv/` in the project. The executor writes its SQLite ledger to `data/` and its log to `logs/run.log`.
服务器上，`~/perp` 与 `~/binance-perp-executor/` 同级。项目内的 `.venv/` 在部署时创建，`data/` 下的 SQLite 账本与 `logs/run.log` 在运行时生成。

[DESIGN.md](DESIGN.md) · Execution costs and unhedged intervals · 净损耗与单边敞口时长

---

## Install | 部署

**Windows PowerShell** · First deployment only. Replace `SERVER_IP` and run from the project root. Use the bundled `config.toml` with blank credentials. Git excludes it.
仅首次部署。替换 `SERVER_IP`，在项目根目录执行。使用交付包内凭据留空的 `config.toml`，Git 忽略该文件。已有任务见文末「续跑与升级」。

```powershell
$server = 'ubuntu@SERVER_IP'
ssh $server 'mkdir -m 700 binance-perp-executor'
if ($LASTEXITCODE -eq 0) {
    scp -r core main.py config.toml requirements.txt "${server}:binance-perp-executor/"
    if ($LASTEXITCODE -eq 0) { scp perp "${server}:perp" }
}
```

**Ubuntu 24.04** · Connect with `ssh $server`. Use Python 3.12 directly from `.venv`.
用 `ssh $server` 登录。后续命令在服务器执行，无需激活环境。

```bash
cd "$HOME/binance-perp-executor" &&
chmod 700 "$HOME/perp" &&
chmod 600 config.toml &&
sudo apt-get update &&
sudo apt-get install -y python3-venv ca-certificates tmux nano &&
/usr/bin/python3 -m venv .venv &&
.venv/bin/python -m pip install -r requirements.txt &&
.venv/bin/python -m pip check
```

---

## Configuration | 配置

```bash
cd "$HOME/binance-perp-executor" && nano config.toml
```

Use a dedicated Hedge Mode account. Restrict the HMAC key to the server IP and required permissions. Check leverage and collateral.
使用独立的双向持仓账户。HMAC 密钥限定服务器出口 IP，仅授必要权限。核对杠杆与保证金。

| Field · 字段 | Meaning · 含义 |
|---|---|
| `api_key` · `api_secret` | If either `MAKER_API_KEY` or `MAKER_API_SECRET` is set, both values come from the environment. · 任一环境变量存在时，两项密钥均从环境读取。 |
| `wecom_key` | Full WeCom webhook URL. Leave blank for local output. · 填完整群机器人地址，留空仅本地输出。 |

Verify the contract, turnover target, size per side and loss budget. Emergency market exits have no price cap. Losses can exceed the budget.
核对合约、成交目标、单侧金额与损耗预算。交付配置启用紧急市价平仓，成交价不限，损耗可能超出预算。

---

## Check | 自检

Read-only checks cover quotes (`preview`), positions and orders (`status`), and the account (`check`).
`preview` 免密钥查盘口，`status` 查持仓与委托，`check` 核对账户。三者均不下单。

```bash
cd "$HOME/binance-perp-executor" &&
.venv/bin/python -B main.py status &&
.venv/bin/python -B main.py check
```

`demo` sends WeCom real equity and simulated fills as text and a chart. Order permissions remain untested.
配置群机器人后，`demo` 发送一条文字、一张图。净值实读，成交模拟，不验证下单权限。

```bash
cd "$HOME/binance-perp-executor" && .venv/bin/python -B main.py demo
```

---

## Run | 实盘

**Live orders.** Start once after all checks pass. Watch the first round through settlement.
**以下命令可提交实盘委托。** 自检通过且多仓、空仓、普通委托、条件委托均为零后，启动一次。观察首轮直至核平。

```bash
~/perp start
```

| Action · 操作 | Command · 命令 |
|---|---|
| Session, positions and orders · 会话、持仓与委托 | `~/perp status` |
| View only · 只读查看 | `~/perp watch` |
| Detach · 保持后台运行 | `Ctrl+B`, then `d` · 松开后按 `d` |
| Request shutdown · 请求停机 | `~/perp stop` · `~/perp delete` |
| Follow the log · 查看日志 | `tail -F ~/binance-perp-executor/logs/run.log` |

The executor settles and exits at the target or on a risk stop. Both stop commands request cancellation and closure of verified task positions. The tool waits up to 120 seconds without forcing exit.
达标后核平末轮并退出，风控可提前停止。`stop` 与 `delete` 均请求撤单并尝试平掉已核实的任务余仓。等待退出超过 120 秒，终端提示超时，进程不会被强杀。

For an unrecognized session, use `tmux attach -t =perp`. Verify the trading window before pressing `Ctrl+C` once.
若工具无法识别会话，用 `tmux attach -t =perp` 核对交易窗口，确认后按一次 `Ctrl+C`，等待收尾。

---

## Recovery | 核查与恢复

Trading may continue after a missed report. Check Binance directly. WeCom delivery can fail, and the executor has no separate liquidation alert.
「本期报告未完成」时，交易可能仍在继续。先查币安持仓和委托。企业微信可能漏报，程序未单独监听交易所强平。

```bash
~/perp status
tail -n 30 ~/binance-perp-executor/logs/run.log
```

`status` returns 2 if either position or any order remains. After exit, verify the latest settlement log and all four zero counts before restarting. Equal long and short positions also give zero net exposure.
有持仓或委托时，`status` 返回 2。多空等量时净敞口也为零。重启前，查本次日志中的「空仓已核平」，逐项确认多仓、空仓、普通委托、条件委托均为零。

If recovery is needed, choose one command in `~/binance-perp-executor` after the worker exits.
需要恢复时，先确认原进程已退出，再到 `~/binance-perp-executor` 下选择一条命令。

| Command · 命令 | Effect · 作用 |
|---|---|
| `.venv/bin/python -B main.py recover` | **Live.** Cancel task orders, close verified residuals and exit. · **实盘。** 撤销任务委托，仅平已核实的任务余仓，随后退出。 |
| `.venv/bin/python -B main.py reconcile` | After manual closure, reconcile fills locally. · 手动平仓且无挂单后，核对成交，仅补记本地账本。 |

With an unfinished round, `start` only attempts recovery. Recheck the log and `status` before resuming.
有未结轮次时，`start` 仅尝试恢复，随后退出。续跑前复查日志和 `status`。

---

## Resume | 续跑与升级

**Command only.** Upload `perp` to `~/perp` over SFTP. The current session keeps running.
**仅更新快捷命令。** 通过 SFTP 将 `perp` 上传至 `~/perp`。另开 SSH 窗口执行，现有任务无需重启。

```bash
chmod 700 ~/perp && ~/perp status
```

**Trading code.** Stop and verify. Replace `main.py` and `core/` together. Keep `config.toml`, `data/`, `logs/` and `.venv/`. Reinstall changed dependencies. Repeat `status` and `check` before restarting.
**更新交易代码。** 先停机并核平。同步替换 `main.py` 与 `core/`，保留服务器的 `config.toml`、`data/`、`logs/` 和 `.venv/`。依赖有变时更新 `requirements.txt` 并重装依赖。通过 `status` 和 `check` 后再启动。

Account type, API key, symbol and batch identify the ledger. A new target or budget takes effect on restart. Prior fills and costs carry over.
账户类型、API Key、合约和任务名共同定位账本。修改目标或预算后重启，历史成交和损耗继续累计，当前损耗线按新参数重算。

---

## Encoding | 编码

UTF-8, no BOM, LF line endings. · UTF-8，无 BOM，LF 换行。
