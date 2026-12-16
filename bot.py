#!/usr/bin/env python3
"""Coinradar Telegram bot.

    export TELEGRAM_BOT_TOKEN=123456:AA...
    python bot.py

Commands
    /start          subscribe to alerts
    /alerts on|off  turn alerts on or off
    /scan <mint>    run the checks on one token right now
    /stop           stop alerts
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time

import requests

import scanner

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{TOKEN}"
DB_PATH = os.environ.get("COINRADAR_DB", "coinradar.db")
SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL_SECONDS", "90"))
SCAN_LIMIT = int(os.environ.get("SCAN_LIMIT", "40"))

WELCOME = (
    "Coinradar watches new Solana tokens and only pings you when one passes "
    "every check: real liquidity and volume, a locked pool, mint and freeze "
    "authority revoked, no transfer fee, 100+ holders, no wallet holding too much.\n\n"
    "/alerts off to pause. /scan <token address> to check one yourself.\n\n"
    "Data, not advice. A token that passes can still go to zero.\n"
    "Channel: https://t.me/mexcpumpcoins"
)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS subscribers (
                   chat_id INTEGER PRIMARY KEY,
                   alerts INTEGER NOT NULL DEFAULT 1,
                   joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
               )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sent (
                   chat_id INTEGER NOT NULL,
                   mint TEXT NOT NULL,
                   sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   PRIMARY KEY (chat_id, mint)
               )"""
        )


def api(method: str, **params) -> dict:
    try:
        resp = requests.post(f"{API}/{method}", json=params, timeout=30)
        return resp.json()
    except requests.RequestException as exc:
        print(f"telegram error on {method}: {exc}")
        return {}


def send(chat_id: int, text: str) -> None:
    api("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=False)


def format_alert(result: scanner.Result) -> str:
    f = result.facts
    return (
        f"NEW PASS  {result.symbol} ({result.name})\n"
        f"${f.get('market_cap') or 0:,} market cap   {f.get('age_minutes')} minutes old\n"
        f"Pool ${f.get('liquidity_usd') or 0:,}   Volume 1h ${f.get('volume_h1_usd') or 0:,}   "
        f"{f.get('holders') or 0:,} holders\n"
        f"Buys {f.get('buys_h1') or 0:,} / Sells {f.get('sells_h1') or 0:,}\n"
        f"Mint + freeze revoked   Fee {f.get('transfer_fee_pct')}%   "
        f"RugCheck {f.get('rugcheck_score')}\n"
        f"Largest holder outside the pool: {f.get('largest_holder_pct')}%\n"
        f"https://dexscreener.com/solana/{result.mint}"
    )


def format_reject(result: scanner.Result) -> str:
    lines = [f"{result.symbol or result.mint} did not pass:"]
    lines += [f"- {reason}" for reason in result.reasons]
    lines.append(f"https://dexscreener.com/solana/{result.mint}")
    return "\n".join(lines)


def handle_command(chat_id: int, text: str) -> None:
    parts = text.strip().split()
    command = parts[0].lower().split("@")[0] if parts else ""

    if command in ("/start", "/help"):
        with db() as conn:
            conn.execute(
                "INSERT INTO subscribers (chat_id, alerts) VALUES (?, 1) "
                "ON CONFLICT(chat_id) DO UPDATE SET alerts = 1",
                (chat_id,),
            )
        send(chat_id, WELCOME)
        return

    if command == "/alerts":
        on = len(parts) > 1 and parts[1].lower() in ("on", "1", "yes")
        with db() as conn:
            conn.execute(
                "INSERT INTO subscribers (chat_id, alerts) VALUES (?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET alerts = excluded.alerts",
                (chat_id, 1 if on else 0),
            )
        send(chat_id, "Alerts on." if on else "Alerts off. /alerts on to turn them back on.")
        return

    if command == "/stop":
        with db() as conn:
            conn.execute(
                "INSERT INTO subscribers (chat_id, alerts) VALUES (?, 0) "
                "ON CONFLICT(chat_id) DO UPDATE SET alerts = 0",
                (chat_id,),
            )
        send(chat_id, "Alerts off. /start to turn them back on.")
        return

    if command == "/scan":
        if len(parts) < 2:
            send(chat_id, "Send /scan followed by the token address.")
            return
        try:
            result = scanner.check(parts[1])
        except requests.RequestException as exc:
            send(chat_id, f"Could not read that token: {exc}")
            return
        send(chat_id, format_alert(result) if result.passed else format_reject(result))
        return

    send(chat_id, "Commands: /start, /alerts on|off, /scan <token address>, /stop")


def poll_updates() -> None:
    offset = 0
    while True:
        try:
            resp = requests.get(f"{API}/getUpdates", params={"offset": offset, "timeout": 50}, timeout=70)
            for update in resp.json().get("result", []):
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                chat_id = (message.get("chat") or {}).get("id")
                text = message.get("text") or ""
                if chat_id and text.startswith("/"):
                    handle_command(chat_id, text)
        except requests.RequestException as exc:
            print(f"polling error: {exc}")
            time.sleep(5)


def alert_loop() -> None:
    """Scan on a timer and send each pass once per subscriber."""
    while True:
        try:
            passed, seen = scanner.scan(limit=SCAN_LIMIT)
            print(f"scanned {seen} new tokens, {len(passed)} passed", flush=True)
            if passed:
                with db() as conn:
                    subscribers = conn.execute(
                        "SELECT chat_id FROM subscribers WHERE alerts = 1"
                    ).fetchall()
                for result in passed:
                    text = format_alert(result)
                    for row in subscribers:
                        chat_id = row["chat_id"]
                        with db() as conn:
                            already = conn.execute(
                                "SELECT 1 FROM sent WHERE chat_id = ? AND mint = ?",
                                (chat_id, result.mint),
                            ).fetchone()
                            if already:
                                continue
                            conn.execute(
                                "INSERT OR IGNORE INTO sent (chat_id, mint) VALUES (?, ?)",
                                (chat_id, result.mint),
                            )
                        send(chat_id, text)
                        time.sleep(0.1)
        except Exception as exc:  # keep the loop alive through API hiccups
            print(f"scan error: {exc}")
        time.sleep(max(30, SCAN_INTERVAL))


def main() -> int:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    init_db()
    threading.Thread(target=alert_loop, daemon=True).start()
    print("Coinradar is running.")
    poll_updates()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
