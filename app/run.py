"""Command-line entry point for the X auto-reply / auto-follow bot.

    python run.py config                 # show current config
    python run.py learn @levelsio        # learn the persona from an account
    python run.py run                    # DRY-RUN one pass (plan only, no posting)
    python run.py run --live             # actually reply + follow
"""
from __future__ import annotations

import argparse
import sys

import winansi  # enables ANSI colours on Windows consoles (incl. bare Sandbox)

try:
    from tweet_sources import load_env
    load_env()
except Exception:
    pass

from config import load_config, save_config
import engine


def _cmd_config(_args):
    import json
    print(json.dumps(load_config(), ensure_ascii=False, indent=2))


def _cmd_learn(args):
    from persona import learn_from_account
    cfg = load_config()
    reader = engine.build_reader()
    print(f"learning persona from @{args.handle.lstrip('@')}…")
    persona = learn_from_account(reader, args.handle)
    cfg["persona"] = persona
    save_config(cfg)
    import json
    print("saved persona:\n" + json.dumps(persona, ensure_ascii=False, indent=2))


def _cmd_run(args):
    cfg = load_config()
    if getattr(args, "continuous", False):
        print("=== CONTINUOUS (persistent browser; Ctrl+C to stop) ===")
        stats = engine.run_continuous(cfg, dry_run=not args.live, post_label=args.account)
    else:
        stats = engine.run_campaign(cfg, dry_run=not args.live, post_label=args.account)
    print(f"\n=== {'LIVE' if args.live else 'DRY-RUN'} ===  {stats}")


def main():
    ap = argparse.ArgumentParser(description="X auto-reply / auto-follow bot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("config", help="print current config")
    lp = sub.add_parser("learn", help="learn persona from a reference account")
    lp.add_argument("handle")
    rp = sub.add_parser("run", help="run one reply+follow pass")
    rp.add_argument("--live", action="store_true", help="actually act (default: dry-run)")
    rp.add_argument("--account", default=None, help="posting account label (POST_ACCOUNTS)")
    rp.add_argument("--continuous", action="store_true",
                    help="keep ONE browser open and loop (replies + interleaved follow batches)")
    args = ap.parse_args()
    {"config": _cmd_config, "learn": _cmd_learn, "run": _cmd_run}[args.cmd](args)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
