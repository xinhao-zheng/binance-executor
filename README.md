# binance-perp-executor

A single-contract executor for Binance USDT perpetuals in Hedge Mode. A round ends only when both positions are flat, no orders remain and filled quantities and values match the ledger.
币安 USDT 永续合约执行器，单合约、双向持仓。多空分别归零、委托清空、成交数量与金额逐单核平，一轮才结束。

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

Run `~/perp` from any directory. `~/binance-perp-executor/` holds the environment (`.venv/`), SQLite ledger (`data/`) and log (`logs/run.log`).
任意目录均可调用 `~/perp`。项目位于 `~/binance-perp-executor/`，内含虚拟环境 `.venv/`、SQLite 账本目录 `data/` 和日志 `logs/run.log`。

[DESIGN.md](DESIGN.md) · Policies, settlement and replay · 执行配置、核平与回放

---

## Install | 部署

**Windows PowerShell** · For a new server, replace `SERVER_IP` and run from the project root. Upload a blank credential template. For an existing task, see [Resume](#resume--续跑与升级).
新服务器首次部署时，替换 `SERVER_IP`，在项目根目录执行。上传的模板须留空凭据。已有任务见[续跑与升级](#resume--续跑与升级)。

```powershell
$server = 'ubuntu@SERVER_IP'
ssh $server 'mkdir -m 700 binance-perp-executor'
if ($LASTEXITCODE -eq 0) {
    scp -r core main.py config.toml requirements.txt "${server}:binance-perp-executor/"
    if ($LASTEXITCODE -eq 0) { scp perp "${server}:perp" }
}
```

**Ubuntu 24.04 · Python 3.12** · Connect with `ssh $server` or Termius. If SFTP placed `perp` inside the project, first run `install -m 700 ~/binance-perp-executor/perp ~/perp`.
用 `ssh $server` 或 Termius 登录。若用 SFTP 将 `perp` 一并传入项目目录，先执行一次 `install -m 700 ~/binance-perp-executor/perp ~/perp`。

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

`700` lets only the owner run `~/perp`. `600` grants only the owner read/write access to `config.toml`. The executor rejects any group or public access to the file.
`700` 仅允许所有者执行 `~/perp`。`600` 仅允许所有者读写 `config.toml`。若同组或其他用户仍有权限，程序拒绝访问账户。

---

## Configuration | 配置

```bash
cd "$HOME/binance-perp-executor" && nano config.toml
```

Use a dedicated Hedge Mode account. Restrict the HMAC key to the server IP and required permissions. Check leverage and collateral. Enter credentials only on the server.
使用独立的双向持仓账户。HMAC 密钥限定服务器出口 IP，仅授必要权限。核对杠杆与保证金。只在服务器填写凭据。

| Field · 字段 | Meaning · 含义 |
|---|---|
| `account` | `papi` for Portfolio Margin, `fapi` for standard futures including Multi-Assets Mode. · 统一账户选 `papi`，普通合约账户及联合保证金选 `fapi`。 |
| `api_key` · `api_secret` | Setting either `MAKER_API_KEY` or `MAKER_API_SECRET` overrides both fields. `~/perp start` requires matching values in SSH and tmux. · 任一环境变量存在时，两项均从环境读取。`~/perp start` 要求 SSH 与 tmux 中的这两项一致。 |
| `wecom_key` | Full WeCom webhook URL. Leave blank for local output. · 填完整群机器人地址，留空仅本地输出。 |

Verify `symbol`, `target_usdt`, `leg_usdt` and `max_loss_usdt`. Check the [policy and thresholds](DESIGN.md#policy--执行配置) in `config.toml`. B and D+ share the same startup label. The repository default (A) permits uncapped market exits. Losses can exceed the budget. `target_hours` only tracks progress.
核对合约、成交目标、单侧上限和损耗预算。B 与 D+ 的自检提示相同，须在 `config.toml` 核对[模式与阈值](DESIGN.md#policy--执行配置)。仓库默认采用 A，允许紧急市价平仓，成交价不限，损耗可能超出预算。`target_hours` 仅供进度测算，到时不停机。

---

## Check | 自检

`~/perp status` checks the session, positions and orders. `main.py check` verifies account settings and quotes. Neither tests order permissions.
`~/perp status` 查会话、持仓与委托，`main.py check` 核对账户设置和盘口。两者均不下单，也不验证下单权限。

```bash
cd "$HOME/binance-perp-executor" &&
~/perp status &&
.venv/bin/python -B main.py check
```

With a webhook and `report_start = true`, both `check` and live startup require WeCom to acknowledge the notification.
配置群机器人且 `report_start = true` 时，`check` 和实盘启动都需要企业微信确认收件。

Optional checks from the project directory · 在项目目录内按需执行

| Command · 命令 | Output · 输出 |
|---|---|
| `.venv/bin/python -B main.py preview` | Public quotes, no key required. · 免密钥查盘口。 |
| `.venv/bin/python -B main.py demo` | WeCom text and chart with real equity and simulated fills. · 向企业微信发送图文，净值实读，成交模拟。 |

---

## Run | 实盘

**Live orders.** After checks pass, verify that the old session has exited and both positions and both order counts are zero. Start once and watch the first round through settlement.
**实盘委托。** 自检通过后，确认原会话已退出，多仓、空仓、普通委托、条件委托均为零。启动一次，观察首轮直至核平。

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

At the target, on a risk stop or on request, the executor stops opening positions. It attempts to cancel task orders and close verified positions under the [configured exit rules](DESIGN.md#policy--执行配置). `stop` and `delete` wait up to 120 s and never force termination.
达标、触发风控停机或收到停机请求后，程序停止开仓，尝试撤销任务余单，并按[当前平仓规则](DESIGN.md#policy--执行配置)平掉已核实的余仓。`stop` 与 `delete` 最多等 120 秒，超时不强杀。

From `watch`, detach before running `~/perp stop`. If the tool cannot identify the worker, use `tmux attach -t =perp`, verify the trading window and press `Ctrl+C` once.
在 `watch` 中，先按 `Ctrl+B`，松开后按 `d`，再执行 `~/perp stop`。若无法识别交易进程，用 `tmux attach -t =perp` 进入交互窗口，核对后按一次 `Ctrl+C`，等待收尾。

---

## Recovery | 核查与恢复

Trading may continue after a missed report. Check positions and orders on Binance. WeCom delivery can fail. The executor has no separate liquidation alert.
收到「本期报告未完成」时，交易可能仍在继续。先查币安持仓和委托。企业微信可能漏报，程序未单独监听交易所强平。

```bash
~/perp status
tail -n 30 ~/binance-perp-executor/logs/run.log
```

`status` returns 2 for any open position or order. Equal long and short positions also give zero net exposure. Before restarting, verify all four zero counts and the latest settlement log entry (`空仓已核平`).
有持仓或委托时，`status` 返回 2。多空等量时净敞口也为零。重启前须确认四项均为零，并核对本次日志中的「空仓已核平」。

For an unfinished round, wait for the worker to exit. Choose one command in `~/binance-perp-executor`.
若有未结轮次，先确认原进程已退出，再到 `~/binance-perp-executor` 下选择一条命令。

| Command · 命令 | Effect · 作用 |
|---|---|
| `.venv/bin/python -B main.py recover` | **Live.** Attempt to cancel task orders and close verified residuals, then exit. · **实盘。** 尝试撤销任务委托并平掉已核实的任务余仓，随后退出。 |
| `.venv/bin/python -B main.py reconcile` | After manual closure with no orders left, reconcile fills locally. · 手动平仓且无挂单后，核对成交，仅补记本地账本。 |

With an unfinished round, `start` only attempts recovery. Recheck the log and `status` before resuming.
有未结轮次时，`start` 仅尝试恢复，随后退出。续跑前复查日志和 `status`。

---

## Resume | 续跑与升级

**Same task.** Keep `data/` and the same `account`, effective `api_key`, `symbol` and `batch`. Changing the webhook preserves progress. A new target or budget recalculates the loss limit on restart.
**原任务续跑。** 保留 `data/`，确保 `account`、实际使用的 `api_key`、`symbol` 和 `batch` 不变，成交和损耗继续累计。更换群机器人不影响进度。修改目标或预算后，重启时重算损耗线。

**Configuration.** Stop and verify settlement with the original settings. Stopping preserves permissions. Restore them after replacing `config.toml`.
**更换配置。** 先用原配置停机并核平。正常停机不改变权限。重新上传 `config.toml` 后，执行下列命令恢复权限。

```bash
chmod 600 ~/binance-perp-executor/config.toml
```

**Trading code.** Stop and verify settlement. Update `main.py`, `core/` and `~/perp` from the same version. Keep `config.toml`, `data/`, `logs/` and `.venv/`. Update `requirements.txt` and reinstall dependencies if they change.
**更新交易代码。** 先停机并核平。用同一版本替换 `main.py`、`core/` 和 `~/perp`，保留服务器的 `config.toml`、`data/`、`logs/` 和 `.venv/`。依赖有变时更新 `requirements.txt` 并重装依赖。

**Control script.** Replace `~/perp` over SFTP. A script-only update needs no restart.
**更新快捷命令。** 通过 SFTP 替换 `~/perp`。如果只更新此文件，现有会话无需重启。

```bash
chmod 700 ~/perp && ~/perp status
```

**Restart.** Repeat [Check](#check--自检), then run `~/perp start` once.
**重新启动。** 重复[自检](#check--自检)，通过后执行一次 `~/perp start`。

---

## Encoding | 编码

UTF-8, no BOM, LF line endings. · UTF-8，无 BOM，LF 换行。

---

## License | 许可

MIT (see `LICENSE`). · MIT（见 `LICENSE`）。
