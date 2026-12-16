#!/usr/bin/env python3
"""Coinradar scanner.

Watches new Solana tokens, runs the checks, and returns only the ones that pass.

    python scanner.py --once
    python scanner.py --loop --interval 60

Data sources: Dexscreener (pairs, liquidity, volume, age) and RugCheck
(contract report: authorities, LP lock, holders, transfer fee, risk score).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, dataclass, field

import requests

DEXSCREENER = "https://api.dexscreener.com"
RUGCHECK = "https://api.rugcheck.xyz/v1"
UA = {"User-Agent": "coinradar-scanner/1.0 (+https://github.com/coinradar-bot/coinradar)"}

# Every threshold in one place. The hosted bot runs these values; tune them for
# your own scan and expect a different pass rate.
THRESHOLDS = {
    "min_age_seconds": 120,          # ignore pairs that just opened
    "min_liquidity_usd": 15_000,     # a pool nobody can trade out of is not a market
    "min_volume_h1_usd": 20_000,     # real two-way flow in the last hour
    "min_holders": 100,              # fewer than this is a wallet list, not holders
    "max_rugcheck_score": 100,       # RugCheck risk score; 1 is the best, higher is worse
    "min_lp_locked_pct": 90.0,       # locked or burned pool
    "max_transfer_fee_pct": 0.0,     # no tax on transfers, no honeypot
    "max_single_holder_pct": 15.0,   # largest holder outside the pool and launchpad vault
    "max_creator_pct": 5.0,          # what the deployer still holds
}


@dataclass
class Result:
    mint: str
    symbol: str
    name: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)


def get_json(url: str, params: dict | None = None) -> dict | list:
    resp = requests.get(url, params=params, headers=UA, timeout=20)
    resp.raise_for_status()
    return resp.json()


def new_solana_tokens(limit: int = 40) -> list[str]:
    """Newest Solana mints from the Dexscreener token profile feed."""
    feed = get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    mints = []
    for item in feed if isinstance(feed, list) else []:
        if item.get("chainId") != "solana":
            continue
        mint = item.get("tokenAddress")
        if mint and mint not in mints:
            mints.append(mint)
        if len(mints) >= limit:
            break
    return mints


def best_pair(mint: str) -> dict | None:
    """Deepest-liquidity pair for a mint."""
    data = get_json(f"{DEXSCREENER}/latest/dex/tokens/{mint}")
    pairs = (data or {}).get("pairs") or []
    if not pairs:
        return None
    return max(pairs, key=lambda p: ((p.get("liquidity") or {}).get("usd") or 0))


def rug_report(mint: str) -> dict | None:
    try:
        return get_json(f"{RUGCHECK}/tokens/{mint}/report")
    except requests.HTTPError:
        return None


def _holder_pct_outside_pools(report: dict) -> float:
    """Largest holder percentage that is not a pool, vault or known program account."""
    known = set((report.get("knownAccounts") or {}).keys())
    for market in report.get("markets") or []:
        for key in ("mintLP", "mintAAccount", "mintBAccount", "mintLPAccount",
                    "liquidityAAccount", "liquidityBAccount"):
            value = market.get(key)
            if isinstance(value, str):
                known.add(value)
            elif isinstance(value, dict):
                known.update(v for v in value.values() if isinstance(v, str))
    largest = 0.0
    for holder in report.get("topHolders") or []:
        if holder.get("owner") in known:
            continue
        largest = max(largest, float(holder.get("pct") or 0.0))
    return largest


def _creator_pct(report: dict) -> float:
    supply = float((report.get("token") or {}).get("supply") or 0)
    balance = float(report.get("creatorBalance") or 0)
    return (balance / supply * 100) if supply else 0.0


def check(mint: str, thresholds: dict | None = None) -> Result:
    t = {**THRESHOLDS, **(thresholds or {})}
    pair = best_pair(mint)
    if not pair:
        return Result(mint=mint, symbol="", name="", passed=False, reasons=["no pair"])

    base = pair.get("baseToken") or {}
    result = Result(mint=mint, symbol=base.get("symbol") or "", name=base.get("name") or "", passed=True)

    liquidity = float((pair.get("liquidity") or {}).get("usd") or 0)
    volume_h1 = float((pair.get("volume") or {}).get("h1") or 0)
    created_ms = pair.get("pairCreatedAt") or 0
    age = (time.time() - created_ms / 1000) if created_ms else 0
    txns_h1 = (pair.get("txns") or {}).get("h1") or {}
    report = rug_report(mint) or {}

    result.facts.update(
        {
            "dex": pair.get("dexId"),
            "pair": pair.get("pairAddress"),
            "age_minutes": round(age / 60, 1),
            "liquidity_usd": round(liquidity),
            "volume_h1_usd": round(volume_h1),
            "market_cap": pair.get("marketCap"),
            "buys_h1": txns_h1.get("buys"),
            "sells_h1": txns_h1.get("sells"),
            "holders": report.get("totalHolders"),
            "rugcheck_score": report.get("score"),
            "lp_locked_pct": [
                (m.get("lp") or {}).get("lpLockedPct") for m in (report.get("markets") or [])
            ],
            "mint_authority": report.get("mintAuthority"),
            "freeze_authority": report.get("freezeAuthority"),
            "transfer_fee_pct": (report.get("transferFee") or {}).get("pct"),
            "largest_holder_pct": round(_holder_pct_outside_pools(report), 2),
            "creator_pct": round(_creator_pct(report), 2),
        }
    )

    def fail(reason: str) -> None:
        result.passed = False
        result.reasons.append(reason)

    if age < t["min_age_seconds"]:
        fail("too young")
    if liquidity < t["min_liquidity_usd"]:
        fail("liquidity too thin")
    if volume_h1 < t["min_volume_h1_usd"]:
        fail("volume too low")

    if not report:
        fail("no contract report")
        return result

    if report.get("mintAuthority"):
        fail("mint authority still open")
    if report.get("freezeAuthority"):
        fail("freeze authority still open")
    if float((report.get("transferFee") or {}).get("pct") or 0) > t["max_transfer_fee_pct"]:
        fail("transfer fee")

    locked = [float((m.get("lp") or {}).get("lpLockedPct") or 0) for m in (report.get("markets") or [])]
    if not locked or max(locked) < t["min_lp_locked_pct"]:
        fail("pool not locked")

    holders = int(report.get("totalHolders") or 0)
    if holders < t["min_holders"]:
        fail("too few holders")

    score = report.get("score")
    if score is not None and float(score) > t["max_rugcheck_score"]:
        fail("rugcheck score")

    if _holder_pct_outside_pools(report) > t["max_single_holder_pct"]:
        fail("one wallet holds too much")

    if _creator_pct(report) > t["max_creator_pct"]:
        fail("creator holds too much")

    return result


def scan(limit: int = 40, thresholds: dict | None = None) -> tuple[list[Result], int]:
    mints = new_solana_tokens(limit=limit)
    passed = []
    for mint in mints:
        try:
            result = check(mint, thresholds)
        except requests.RequestException as exc:
            print(f"skip {mint}: {exc}", file=sys.stderr)
            continue
        if result.passed:
            passed.append(result)
    return passed, len(mints)


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan new Solana tokens and print the ones that pass.")
    parser.add_argument("--once", action="store_true", help="one scan, then exit")
    parser.add_argument("--loop", action="store_true", help="scan forever")
    parser.add_argument("--interval", type=int, default=60, help="seconds between scans in --loop")
    parser.add_argument("--limit", type=int, default=40, help="how many new tokens to check per scan")
    parser.add_argument("--json", action="store_true", help="print full JSON instead of one line per pass")
    args = parser.parse_args()

    if not (args.once or args.loop):
        parser.error("pass --once or --loop")

    while True:
        passed, seen = scan(limit=args.limit)
        for result in passed:
            if args.json:
                print(json.dumps(asdict(result)))
            else:
                facts = result.facts
                print(
                    f"{result.symbol:<12} {result.mint}  "
                    f"liq ${facts['liquidity_usd']:,}  vol1h ${facts['volume_h1_usd']:,}  "
                    f"holders {facts['holders']}  score {facts['rugcheck_score']}  "
                    f"{facts['age_minutes']}m old"
                )
        print(f"-- scanned {seen} new tokens, {len(passed)} passed", file=sys.stderr)
        if args.once:
            return 0
        time.sleep(max(15, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
