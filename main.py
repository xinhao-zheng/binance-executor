"""Only run and recover may submit orders. · 仅 run 与 recover 可提交委托。"""

import argparse
import os
import re

from core.exchange import Exchange, SpotExchange, public, spot_public
from core.heartbeat import emit
from core.log import log, run_log
from core.runner import check, live, preview, safe, status
from core.settings import ROOT, Halt, Rules, load, webhook_key


def alert_key(path):
    # A typo elsewhere in the file must not silence a valid alert channel.
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
    keys = re.findall(
        r"""(?m)^[ \t]*wecom_key[ \t]*=[ \t]*(["'])([^"'\r\n]*)\1[ \t]*(?:#.*)?$""", text
    )
    try:
        return webhook_key(keys[0][1]) if len(keys) == 1 else ""
    except Halt:
        return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=("preview", "status", "check", "demo", "run", "recover", "reconcile")
    )
    mode = parser.parse_args().mode
    os.umask(0o077)
    try:
        with run_log(ROOT):
            log.info("start  mode=%s", mode)
            code = execute(mode)
            log.info("exit  code=%s", code)
            return code
    except OSError:
        key = alert_key(ROOT / "config.toml") if mode != "preview" else ""
        emit(key, "无法写入 logs/run.log，请检查磁盘空间和目录权限。")
        return 1


def execute(mode):
    private = mode != "preview"
    path = ROOT / "config.toml"
    cfg = None
    try:
        cfg = load(path, private)
        if mode == "demo" and not cfg.wecom_key:
            raise Halt("demo 需要在 wecom_key 填写企业微信群机器人 Webhook 地址")
        log.info(
            "%s  account=%s  target=%s  leg=%s  quote=%s  policy=%s  ioc=%s  market=%s  "
            "exposure_s=%s  adverse_bps=%s  exit_s=%s  loss_cap=%s",
            cfg.symbol,
            cfg.account,
            cfg.target_usdt,
            cfg.leg_usdt,
            cfg.quote_mode,
            cfg.entry_imbalance,
            cfg.allow_ioc,
            cfg.emergency_market,
            cfg.exposure_seconds,
            cfg.adverse_bps,
            cfg.exit_seconds,
            cfg.max_loss_usdt,
        )
        client = SpotExchange if cfg.spot else Exchange
        api = client(
            cfg.account,
            cfg.api_key if private else "",
            cfg.api_secret if private else "",
            cfg.symbol,
            read_only=mode not in {"run", "recover"},
        )
        api.sync()
        if mode == "status":
            return status(api, cfg)
        if mode == "reconcile" and not cfg.spot:
            return live(api, cfg, None, mode)
        rules = Rules.fetch(cfg.symbol, spot_public if cfg.spot else public, spot=cfg.spot)
        if mode == "preview":
            preview(api, cfg, rules)
            return 0
        if mode in {"check", "demo"}:
            return check(api, cfg, rules, demo=mode == "demo")
        return live(api, cfg, rules, mode)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        key = (cfg.wecom_key if cfg else alert_key(path)) if private else ""
        label = cfg.symbol if cfg else "binance-perp-executor"
        emit(key, f"{label} · {mode} 失败 · {safe(exc)}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
