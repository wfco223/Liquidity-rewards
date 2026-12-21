# The recorder

Watches a list of markets and writes down every book change and every
trade. It is **read-only**: it subscribes to the exchange's market feed
and reads public books. It has no code path to an order, a cancel or any
account call.

## Where things are

| What | Where |
|---|---|
| The watch list | `recorder/markets.txt` on `main`. Edit it on a phone; the recorder re-reads it every ten minutes. No deploy. |
| The data | branch `recorder-data`, `rec/<date>/<time>-<boot>-<number>.jsonl.gz`, one file every 15 minutes |
| Its health | `status.json` on branch `recorder-data`, rewritten with every file |
| On / off | the file `recorder/ACTIVE` (delete it and deploy to stop), or `RECORDER=0` in the app's settings |

## The live page

`recorder/live.py` serves one page that shows what the recorder hears, as
it hears it: the trades, the best bid and ask of every market, and one
market's order book on a tap. The page asks for new data once a second.
It is read-only, like the rest: GET only, no account data.

- It is on when `RECORDER_HTTP_PORT` is set, or when `APP=recorder` (the
  launcher then starts no trading app and the recorder takes `$PORT`).
- With `DASH_PASSWORD` set the page asks for that key once. With none
  set the page is open to anyone who has the address.
- The page is built from the same lines that go into the files, so the
  page and the record cannot disagree.

### The "Where to rest" tab

For each side of each watched market that has a reward program, the tab
shows what one new order would earn a day if it joined the best price and
the book stood still (`recorder/spots.py`; the same arithmetic as
`v3/scoring.py`, and a test holds the two together).

- The reward terms come from the exchange's public incentives list
  (`recorder/terms.py`), read every 30 minutes. The pool is the event's:
  pool ÷ markets in the event ÷ 2 sides.
- "Pays now": both sides hold the Target Size within the Max Spread of
  the midpoint. "One side is short": an order of at least the shortfall
  on that side would make the market pay.
- "Stable": over the last 60 minutes the midpoint moved 1¢ or less and a
  best price changed 4 times or fewer. The history starts when the
  recorder starts.
- The price step (1¢ or 0.1¢) is read from the prices in the book.
- "If filled" (owner, 2026-12-20: "where I can be long term so that even
  if I get filled, I won't be out all that much money"; "Another way of
  getting out is earning on the other side"): each row shows what an
  exit order resting on the other side of the same market would earn a
  day, and what it costs to get out at once (trading back, or trading
  the other party of a two-outcome event and holding both). All on the
  books as they stand, before fees.
- The number shown is TIME-WEIGHTED (owner, 2026-12-21: "the number that
  should be showing to me is ... time weighted, this is what things are
  looking like over some relevant period ... the ups and downs of what you
  could be earning, and then the average ... daily rate"): one reading a
  minute of what the order would earn, kept six hours (`spots.Past`); the
  row shows the average over the last 6 hours (or the last hour, or the
  book now), the lowest and highest reading, and the part of the time it
  earned at all. The history starts when the server starts.
- It is an estimate, not a promise: no correction factor, no fill model.
- `RECORDER_TERMS=0` turns the reads off.

### The "My orders" tab

The account's own resting orders (owner, 2026-12-21: "Can you code the
recorder to keep track of the bids / asks I place"; "each time I place
one, the recorder should estimate the rewards rate that it then validates
against the official api when that info comes out"). `recorder/mine.py`,
read-only: two signed GETs, the open-orders list and the earnings list,
and a test holds the file to those two.

- On only with the live page on, the exchange keys set AND a page key
  (`DASH_PASSWORD`) set: the orders are never served in the open.
  `RECORDER_MINE=0` turns it off.
- The open list is read every 20 seconds. An order is "placed" at the
  read that first shows it and "left the list" at the read that no longer
  does; the list does not say whether it filled or was cancelled.
- PREDICTED (before the fact), once, when the order is first seen: the
  time-weighted average of what that order — its price, its size — would
  have earned over the hour and the six hours BEFORE it. The book at the
  moment of placing is kept in the record but not shown (owner,
  2026-12-21: "we don't need the moment I place the order") (owner: "what the prediction should be is kind of a
  weighted average of what the market looks like over some window prior
  to the order"). An order that was resting before the server started has
  no "before" on record.
- MEASURED (after the fact), while it rests: the same arithmetic on the
  book as it really stood, added up from one book change to the next (not
  from samples), per market per hour. Nothing across a gap of more than
  five minutes in the open-list reads, or while the feed is stale.
- "Predicted against measured" grades each way of predicting over the
  orders that rested ten minutes or more; "Measured against paid" holds
  the measurement to the exchange's own rows.
- The exchange's payout rows are read every 30 minutes and shown per day
  beside the estimate: paid, estimate, and paid ÷ estimate over the
  markets posted so far. A day is 00:00-24:00 UTC, an assumption until a
  paid day confirms it.
- Nothing of this goes to GitHub (the repository is public). The state is
  a file on the container's disk; a new deployment starts it again.

### The phone widget's summary

`/widget.json` (`recorder/summary.py`) is the one answer about the account
that is served WITHOUT the page key, because a Home Screen widget cannot
hold a key. Owner, 2026-12-21, told that anyone with the app's address
could read it and offered a version with no order details: "I'd be more
comfortable with much more being shown." It holds his resting orders
(market, side, price, size, what each earns, the prediction), the measured
and paid dollars per day, and the best market sides he has no order in. It
never holds an order id, a key, a balance or a position.
`RECORDER_WIDGET=0` turns it off.

### The averages after a restart

A deploy starts a new container with an empty disk, so the six hours of
minute readings behind the averages were lost each time. Once after a
start (`refill.py`), the recorder reads the last six hours of its own
recorded files back from the public data branch, works out the same
readings from them, and puts them in front of the live ones. It takes
about 15 to 60 seconds. What it cannot bring back: the minutes between
the last saved file and the start (a file is saved every 15 minutes),
and any time with no recorded file. Such a stretch gets no reading. It
uses the reward terms of now for the whole span. Public market data
only; nothing about the account. `RECORDER_REFILL=0` turns it off. The
live status carries `refill` (state, files, minutes, gaps, error).

## Reading status.json

- `markets.heard` of `markets.listed`: how many markets have sent a book.
- `markets.unknown_to_exchange`: names on the list the exchange does not
  know. They were dropped; fix or remove them in `markets.txt`.
- `connections`: `live` is good. `connects` above 1 means the socket
  dropped and came back; each drop is a hole in the record, marked in
  the data.
- `lag_ms`: this machine's clock minus the exchange's time stamp.
- `trade_check`: shares traded, counted from the trade feed and from the
  book's own running total. `differ` should be 0.
- `rest_check`: books read over REST and compared with the feed.
  `same_version_differ` should be 0.
- `files.files_waiting`: files not yet uploaded. `files_lost` should be 0.

## The file format

One JSON object a line (`recorder/core.py` has the full list):

- `h` header, `z` trailer.
- `f` a whole book: `b` bids and `a` asks as `[price, size]`, best first.
  Each file starts with one `f` for every market (`"k":1`), so any file
  can be read alone.
- `d` a change: only the levels that differ from the book before it. A
  size of `"0"` means the level left the book.
- `tr` a trade: `p` price, `q` size, `mk`/`tk` the maker's and taker's
  side and intent.
- `rf` a book read over REST.
- `c` the connection opened or closed.
- `r` is when the line reached this machine (nanoseconds); `x` is the
  exchange's own time. Prices and sizes are the exchange's own decimals
  as text.

`python -m recorder.replay FILES...` rebuilds the books and prints a
summary for each market.

## Limits

- The feed gives the total size at each price, not single orders.
- If the app restarts, the minutes since the last file are lost (at most
  one file's worth; a normal stop uploads first).
- The exchange allows 100 markets a subscription and ten subscriptions a
  connection, so 500 markets a connection; the recorder opens two.
