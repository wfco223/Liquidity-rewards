# Transaction record, pulled 2026-11-26T20:25:54Z

✅ Complete: both walks reached the end of the exchange's record.

Pulled from the exchange's own API by a read-only run. Nothing in this folder is ever edited after it is written; a later pull goes in a new folder, and the commit is tagged `ledger-2026-11-26T2025Z`.

## Activities (trades, settlements, cash moves — every type)
- 14,983 rows, 2025-12-16T21:32:03.613120005Z to 2026-11-26T18:48:49.542723634Z (UTC)
- by type: ACTIVITY_TYPE_ACCOUNT_DEPOSIT 45, ACTIVITY_TYPE_ACCOUNT_WITHDRAWAL 47, ACTIVITY_TYPE_POSITION_RESOLUTION 297, ACTIVITY_TYPE_REFERRAL_BONUS 4, ACTIVITY_TYPE_TRADE 14,487, ACTIVITY_TYPE_TRANSFER 103
- 150 pages read; 0 repeated rows dropped by id
- stopped: the exchange said eof

## Reward payouts
- 13,215 rows, 2026-07-01 to 2026-11-24; PAID rows add up to $17,656.62
- asked from 2025-01-01 on https://api.polymarket.us; 1 pages
- stopped: no further page token

## What was held at the pull
- positions: 155 markets read; balances: read

## Files
- `activities-NNNN.jsonl.gz`: every activity row exactly as the exchange sent it, newest first, 2,000 to a file
- `activities.csv`: one readable line per activity, oldest first. For a trade, `our_side` is the side the exchange's isAggressor flag names; `price` and `shares` are that side's execution
- `earnings.jsonl.gz` / `earnings.csv`: reward payout rows
- `positions.json.gz`, `balances.json`: what was held at the pull
- `manifest.json`: counts, ranges, why each walk stopped, and a sha256 of every file

| file | rows | bytes |
|---|---:|---:|
| activities-0001.jsonl.gz | 2000 | 1,036,559 |
| activities-0002.jsonl.gz | 2000 | 1,146,214 |
| activities-0003.jsonl.gz | 2000 | 1,138,205 |
| activities-0004.jsonl.gz | 2000 | 1,087,433 |
| activities-0005.jsonl.gz | 2000 | 1,153,816 |
| activities-0006.jsonl.gz | 2000 | 1,133,244 |
| activities-0007.jsonl.gz | 2000 | 985,712 |
| activities-0008.jsonl.gz | 983 | 482,741 |
| activities.csv | 14983 | 6,135,266 |
| earnings.jsonl.gz | 13215 | 94,122 |
| earnings.csv | 13215 | 976,411 |
| positions.json.gz |  | 22,797 |
| balances.json |  | 547 |
