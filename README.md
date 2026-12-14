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
├── DESIGN.md         # execution and accounting · 执行与核算
└── LICENSE           # MIT
```

Run `~/perp` from any directory on the server. The project lives in `~/binance-perp-executor/`, with its environment in `.venv/`, SQLite ledger in `data/` and log in `logs/run.log`.
服务器上可在任意目录调用 `~/perp`。项目位于 `~/binance-perp-executor/`，内含虚拟环境 `.venv/`、SQLite 账本目录 `data/` 和日志 `logs/run.log`。

[DESIGN.md](DESIGN.md) · Execution policies, net cost and unhedged intervals · 执行配置、净损耗与单边敞口时长

---

## Install | 部署

**Windows PowerShell** · First deployment only. Replace `SERVER_IP` and run from the project root. Keep credentials blank in Git. Fill them in on the server.
仅首次部署。替换 `SERVER_IP`，在项目根目录执行。仓库中的 `config.toml` 保留空白凭据，只在服务器上填写。已有任务见文末「续跑与升级」。

```powershell
$server = 'ubuntu@SERVER_IP'
ssh $server 'mkdir -m 700 binance-perp-executor'
if ($LASTEXITCODE -eq 0) {
    scp -r core main.py config.toml requirements.txt "${server}:binance-perp-executor/"
    if ($LASTEXITCODE -eq 0) { scp perp "${server}:perp" }
}
```

**Ubuntu 24.04 · Python 3.12** · Connect with `ssh $server` or Termius. If SFTP placed `perp` inside the project, run `install -m 700 ~/binance-perp-executor/perp ~/perp` once.
用 `ssh $server` 或 Termius 登录，无需激活虚拟环境。若用 SFTP 将 `perp` 一并传入项目目录，先执行一次 `install -m 700 ~/binance-perp-executor/perp ~/perp`。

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
| `api_key` · `api_secret` | Setting either `MAKER_API_KEY` or `MAKER_API_SECRET` overrides both fields. Keep SSH and tmux credentials identical. · 任一环境变量存在时，两项密钥均从环境读取。确认 SSH 与 tmux 使用同一对密钥。 |
| `wecom_key` | Full WeCom webhook URL. Leave blank for local output. · 填完整群机器人地址，留空仅本地输出。 |

Verify the contract, turnover target, cap per side and loss budget. The repository settings allow emergency market exits with no price cap. Losses can exceed the budget.
核对合约、成交目标、单侧上限和损耗预算。仓库配置允许紧急市价平仓，成交价不限，损耗可能超出预算。

---

## Check | 自检

`~/perp status` shows the session, positions and orders. Use `main.py check` for the account or `main.py preview` for public quotes. All three are read-only on Binance.
`~/perp status` 查会话、持仓与委托。`main.py check` 核对账户与盘口，`main.py preview` 免密钥查盘口。三者均不下单。

```bash
cd "$HOME/binance-perp-executor" &&
~/perp status &&
.venv/bin/python -B main.py check
```

With a webhook and `report_start = true`, both `check` and live startup require WeCom to confirm delivery.
填有群机器人地址且 `report_start = true` 时，企业微信未确认收件，`check` 或实盘启动会失败。

`demo` sends WeCom real equity and simulated fills as text and a chart. Order permissions remain untested.
配置群机器人后，`demo` 发送一条文字、一张图。净值实读，成交模拟，不验证下单权限。

```bash
cd "$HOME/binance-perp-executor" && .venv/bin/python -B main.py demo
```

---

## Run | 实盘

**Live orders.** After checks pass, confirm both positions and both order counts are zero. Start once and watch the first round through settlement.
**实盘委托。** 自检通过后，确认多仓、空仓、普通委托、条件委托均为零。启动一次，观察首轮直至核平。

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

At the target or a risk stop, the executor stops opening positions and attempts to settle the round. `stop` and `delete` request the same shutdown. Both wait up to 120 s without forcing exit.
达标或触发风控停机后，程序停止开仓，尝试核平本轮。`stop` 与 `delete` 均请求停机，最多等待 120 秒，超时不强杀进程。

Shutdown and recovery attempt to cancel task orders and close verified positions under the [configured exit rules](DESIGN.md#policy--执行配置). Check positions and orders after exit.
停机与恢复时，程序尝试撤销任务余单，按[当前平仓规则](DESIGN.md#policy--执行配置)平掉已核实的任务余仓。进程退出后仍须核对持仓与委托。

From `watch`, detach and run `~/perp stop`. If the tool cannot identify the worker, use `tmux attach -t =perp`, verify the trading window and press `Ctrl+C` once.
`watch` 只读。按 `Ctrl+B`，松开后按 `d`，再执行 `~/perp stop`。若工具无法识别进程，用 `tmux attach -t =perp` 进入交互窗口，核对后按一次 `Ctrl+C`，等待收尾。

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
| `.venv/bin/python -B main.py recover` | **Live.** Attempt to cancel task orders and close verified residuals, then exit. · **实盘。** 尝试撤销任务委托并平掉已核实的任务余仓，随后退出。 |
| `.venv/bin/python -B main.py reconcile` | After manual closure, reconcile fills locally. · 手动平仓且无挂单后，核对成交，仅补记本地账本。 |

With an unfinished round, `start` only attempts recovery. Recheck the log and `status` before resuming.
有未结轮次时，`start` 仅尝试恢复，随后退出。续跑前复查日志和 `status`。

---

## Resume | 续跑与升级

**Same task.** After settlement, repeat [Check](#check--自检). Once the old session has exited and checks pass, run `~/perp start` once. Stopping preserves file permissions.
**原任务续跑。** 确认上次已核平、原会话已退出，重复[自检](#check--自检)。通过后执行一次 `~/perp start`。正常停机不改变文件权限。

**Configuration.** Stop and verify under the original settings. Uploading `config.toml` can change its permissions. Restore owner-only read and write access before resuming.
**更换配置。** 先用原配置停机并核平。重新上传 `config.toml` 可能改变权限，上传后恢复为仅文件所有者可读写，再按原任务续跑。

```bash
chmod 600 ~/binance-perp-executor/config.toml
```

**Command only.** Upload `perp` to `~/perp` over SFTP. The current session keeps running.
**仅更新快捷命令。** 通过 SFTP 将 `perp` 上传至 `~/perp`。另开 SSH 窗口执行，现有任务无需重启。

```bash
chmod 700 ~/perp && ~/perp status
```

**Trading code.** Stop and verify. Replace `main.py` and `core/` together. Keep `config.toml`, `data/`, `logs/` and `.venv/`. Reinstall changed dependencies. Repeat `status` and `check` before restarting.
**更新交易代码。** 先停机并核平。同步替换 `main.py` 与 `core/`，保留服务器的 `config.toml`、`data/`、`logs/` 和 `.venv/`。依赖有变时更新 `requirements.txt` 并重装依赖。通过 `status` 和 `check` 后再启动。

Keep `data/`, `account`, `api_key`, `symbol` and `batch` to resume the same ledger. Changing the webhook preserves progress. A new target or budget recalculates the loss limit on restart.
保留 `data/`，且 `account`、`api_key`、`symbol`、`batch` 不变，历史成交和损耗继续累计。只改企业微信地址不影响进度。修改目标或预算后，重启时按新参数重算损耗线。

---

## Encoding | 编码

UTF-8, no BOM, LF line endings. · UTF-8，无 BOM，LF 换行。

---

## License | 许可

MIT (see `LICENSE`). · MIT（见 `LICENSE`）。
