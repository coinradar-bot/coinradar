# Coinradar

A free Telegram bot that watches new Solana tokens, runs a fixed set of rug checks on every one of them, and messages you only when a token gets through.

- **Bot:** https://t.me/Coinzradar_bot
- **Channel:** https://t.me/mexcpumpcoins

No signup, no wallet connection, no paid tier.

New Solana pairs open every few seconds on pump.fun and Raydium. Almost all of them are noise: no liquidity, an open mint authority, a pool nobody locked, a deployer holding half the supply. Coinradar looks at each new pair, throws out the ones that fail, and stays quiet until something passes.

## What it checks

Every check runs on every new Solana pair. A token has to clear all of them.

| Check | Default | Why it matters |
| --- | --- | --- |
| Pair age | 2+ minutes | A pair in its first seconds has no price history to read |
| Liquidity | $15,000+ | Below that, one sell moves the whole chart |
| Volume, last hour | $20,000+ | Liquidity with no flow is a parked pool |
| Mint authority | revoked | If the deployer can still mint, your share can be diluted to nothing |
| Freeze authority | revoked | If the deployer can freeze, holders can be locked out of selling |
| Pool lock | 90%+ locked or burned | An unlocked pool can be pulled in one transaction |
| Transfer fee | 0% | A fee that appears after you buy is a honeypot |
| Holders | 100+ | Fewer than that is a wallet list, not a market |
| Largest holder | under 15% | Outside the pool and launchpad vaults, one wallet holding more is a single exit |
| Creator balance | under 5% | What the deployer still holds is what lands on you |
| RugCheck score | 100 or better | Aggregated risk score from RugCheck; 1 is the best, higher is worse |

Thresholds live in `THRESHOLDS` in `scanner.py`. Change them and the pass rate changes with them.

## What an alert looks like

```
NEW PASS  KESTREL (KESTREL)
$46,000 market cap   46 minutes old
Pool $81,000   Volume 1h $3.4M   2,033 holders
Buys 6,580 / Sells 4,044
Mint + freeze revoked   Pool locked 100%   Fee 0%   RugCheck 1
Largest holder outside the pool: 2.0%
t.me/Coinzradar_bot
```

## How selective it is

In one 24-hour window the filter looked at **1,641 new Solana pairs and passed 94**, which is 5.7%. The other 1,547 were dropped for being too young or too thin, for failing the RugCheck score, for holder concentration, for an unlocked pool, for a creator holding too much, or for having too few holders.

## Chains

- **Solana**: full contract checks, as listed above.
- **BNB Chain and Base**: market data only (liquidity, volume, age, buys and sells, holders). The contract is not read there, so an alert from those two chains is weaker than a Solana one.

## Run it yourself

```bash
git clone https://github.com/coinradar-bot/coinradar.git
cd coinradar
pip install -r requirements.txt

# scan once and print the tokens that pass
python scanner.py --once

# or scan forever
python scanner.py --loop --interval 60
```

To run the Telegram bot, create a bot with [@BotFather](https://t.me/BotFather) and export the token:

```bash
export TELEGRAM_BOT_TOKEN=123456:AA...
python bot.py
```

`bot.py` keeps subscribers in a small SQLite file and remembers which token it already sent to which chat, so nobody gets the same alert twice.

### Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | none | Token from BotFather |
| `SCAN_INTERVAL_SECONDS` | `90` | Seconds between scans |
| `SCAN_LIMIT` | `40` | New tokens checked per scan |
| `COINRADAR_DB` | `coinradar.db` | SQLite file for subscribers and sent alerts |

## Data sources

- [Dexscreener](https://docs.dexscreener.com/): pairs, liquidity, volume, trade counts, pair age
- [RugCheck](https://rugcheck.xyz/): mint and freeze authority, LP lock, holders, transfer fee, risk score

Both are public and rate limited. The scanner keeps its polling modest for that reason.

## Scope

This repository is a standalone implementation of the Coinradar filter: the same checks and data sources, packaged to run on your own machine. The hosted bot is a separate deployment.

It is a data filter, not a signal service. A token that passes every check can still go to zero. Several do, sometimes within the hour. Nothing here is financial advice.

## License

MIT. See [LICENSE](LICENSE).
