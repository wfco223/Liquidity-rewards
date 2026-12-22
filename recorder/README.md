# The recorder

Watches a list of markets and writes down every book change and every
trade. Everything it does by itself **only reads**: the exchange's market
feed, public books, the reward terms and, for the page, the owner's own
open orders, trades, shares and payouts. One file can place or cancel an order,
`orders.py`: only for a tap of the owner on the page (see "Orders from
the page").

## Where things are

| What | Where |
|---|---|
| The watch list | `recorder/markets.txt` on `main`. Edit it on a phone; the recorder re-reads it every ten minutes. No deploy. (The server with the page does this only with the private store; without it, it uses the list that was deployed.) |
| The data | branch `recorder-data`, `rec/<date>/<time>-<boot>-<number>.jsonl.gz`, one file every 15 minutes |
| The data, and the owner's own orders | his private repository, when the settings name one (see "The private store") |
| The reward terms over time | `terms/<date>/<time>.json.gz` on branch `recorder-data` (see "The reward list over time") |
| Its health | `status.json` on branch `recorder-data`, rewritten with every file |
| The fill numbers | `model/fills.json` on branch `recorder-data`, made again after each recorder run (see "The expected value") |
| On / off | the file `recorder/ACTIVE` (delete it and deploy to stop), or `RECORDER=0` in the app's settings |

## The live page

`recorder/live.py` serves one page. Its "Live" tab shows what the recorder
hears, as it hears it: the trades, the best bid and ask of every market, and one
market's order book on a tap. The page asks for new data once a second.

- It is on when `RECORDER_HTTP_PORT` is set, or when `APP=recorder` (the
  launcher then starts no trading app and the recorder takes `$PORT`).
- With `DASH_PASSWORD` set the page asks for that key once. With none
  set the page is open to anyone who has the address.
- The page is built from the same lines that go into the files, so the
  page and the record cannot disagree.

### The "Recommended" tab

Owner, 2026-12-22: "Can you have a recommended tab on the website, that
the site opens to, with how to fix drops or if it's something that can't
really be fixed an explanation". The site opens on it. `recorder/drops.py`
does the sums and only reads; the buttons go through `recorder/orders.py`,
one tap at a time. A page with no orders opens on "Where to rest".

- NOW is what his orders earn on the book as it stands. BEFORE is the best
  quarter of an hour of the last six hours, the widest place of the picture
  on his Lock Screen. `mine.py` keeps the dollars of each side of each
  market by the quarter (`sides`, seven hours) for this; a quarter from
  before 2026-12-22 uses the dollars of each market by the hour.
- A side has a row when it earned 5 cents a day more before and is now
  under 80% of that, or when an order on it has earned nothing for a
  minute. The number is smoothed over about five minutes, so a short gap
  is no drop. All of it adds up: what the rows do not show is one line,
  "Small changes in your other orders".
- **The reason** is the rule of the program that stopped it: a side is
  under the Target Size within the Max Spread (it can be the OTHER side: on
  2026-12-22 at 9:30 AM his ask in Virginia stopped because the bids had
  186 of the 200 shares), his price is behind the best one or too far from
  the midpoint, other people rest more there, the pool is smaller, a part
  filled, the order is gone.
- **You can fix**: one button, the exact order on it. It fills the short
  side (and a tenth of the target more, so that the next small change does
  not stop it again), moves the order to a better price, adds shares,
  rests a gone order again, or rests the exit order for shares that he now
  has. It is offered only when it is worth its risk, and when he has the
  money. An order that almost never fills must bring 5 cents a day more.
  One that can fill must bring 10 cents a day after its fills ("The
  expected value"), and its fills must cost less than half of what it
  brings. For a new price the reward is the lower of the book now and the
  average of six hours.
- **The least risk** (owner, the same day, on a button that wanted 156
  shares at the best price: "wouldn't it be smarter to put the extra shares
  far away from the midpoint so they are less likely to get snatched up. In
  general the fixes should be done in a way that adds the least amount of
  risk"). Shares that only fill a side up have to count, not to earn. They
  rest half a cent inside the Max Spread, about 4 to 5 cents behind the
  best price. In the recorded books an order there still counted 97.8% of
  the next 24 hours (at the limit itself: 95.1%). They never go to the best
  price. For every other fix, of the ways that bring back what the side
  earned before (or else at least half of the most that can be had) it is
  the one whose fills cost least; and of more shares, the fewest that do
  it. One step in front of everybody is therefore the last choice.
- **What it brings back** is no more than his order earned in the last hour
  while its market paid (or in the last six hours, when that was less than
  three minutes): other people's orders come back too. The first case was
  Illinois, Democrat on 2026-12-22. From 9 AM its bid side was paid about
  10% of the time. Every six minutes somebody rested the missing shares, to
  the hundredth, at 88.8¢ (4.95¢ from the midpoint: the same place as this
  tab's own extra shares, and a second opinion that shares there count),
  other people came in at 93.6¢ and 93.7¢, and after half a minute all of
  them left. The book of the other minutes said 59 cents a day for his
  order, and it had earned 41 while the side was paid.
- **Starts and stops**: a market that began to pay two times or more in the
  last hour. The tab says so, says how much of the hour it paid, and
  shows the same order in the half minute in which it pays and in the
  minutes in which it does not. His orders of now are counted in the hour
  before them too: when his extra shares hold the side, its starts and
  stops are over, and the tab does not ask for the same shares again (it
  did for half an hour on 2026-12-22, a mistake in the first version).
- An order that was placed far behind the best price (its shares count for
  less than 3% of those at the best price) is there to hold the Target
  Size. "My orders" says so, it is never "not earning" on the widget or on
  this tab, and when the midpoint moves away from it, the fix is to move
  it.
- **You cannot fix**: why no order helps, with the numbers, and what to do
  with his order. Leave it, while it earns more than its fills cost. Wait,
  where the market paid half of the last six hours or more. Else cancel it,
  with the button: an order that earns nothing can still fill. An order
  that sells his shares is never one to cancel.
- **You can cancel** (owner, the same day, of support orders on sides that
  have enough shares without them: "add situations like that in the
  recommended tab to cancel"): an order that only holds the Target Size,
  where the other orders held it for three hours without a gap and hold
  10% more than it now. In 42 hours of recorded books, state sides like
  that were short for 2.5% of the next six hours. The row has the money
  behind the order, and what his other orders there earn. Never an order
  that takes his shares out, one order a side at a time, and none in a
  market that has something to fix.
- **Earns again**: an order that had earned nothing came back in the last
  minutes. Where a side is only just large enough and the market stopped in
  the last hour, a small order that keeps it paid is offered.
- While the feed is not fresh, nothing is judged.

### The "Where to rest" tab

For each side of each watched market that has a reward program, the tab
shows what one new order would earn a day if it joined the best price and
the book stood still (`recorder/spots.py`; the same arithmetic as
`v3/scoring.py`, and a test holds the two together).

- The reward terms come from the exchange's public incentives list
  (`recorder/terms.py`), read every 30 minutes. The pool is the event's:
  pool ÷ markets in the event ÷ 2 sides.
- "Pays now": both sides hold the Target Size within the Max Spread of
  the midpoint. "Side needs shares": one side is under the Target Size,
  and an order of at least the shortfall there would make the market pay.
- "Stable": over the last 60 minutes the midpoint moved 1¢ or less and a
  best price changed 4 times or fewer.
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
  earned at all. After a start it is read back from the recorded files
  (see "The averages after a restart").
- The reward is an estimate, not a promise, with no correction factor.
  What fills cost is a second number (see "The expected value").
- `RECORDER_TERMS=0` turns the reads off.
- SHORT (owner, 2026-12-21: "there is a lot of unhelpful information.
  Remove a lot of the words"): one side at a time, Bids or Asks ("so that
  I'm either looking at all the bids or all that asks"); a row is the
  market, what the order earns a day, its price, and what the exit order
  earns (his choice when asked what else to keep). The order size and the
  filters are under Options, the rest is on the market's own sheet, and
  the recorder's numbers are on the Live tab.
- A row says what is his in that market (owner, the same day: "whether I
  own or have an order in the position"): his orders on that side, the
  shares he owns, or the shares he is short. Only a page with a key has
  this.

### The expected value

Owner, 2026-12-21: "Is there any way to make a model of the expected value
of the props to bring the most positive ev to the top?" "Where to rest" is
in this order when it opens, and so is the phone widget's "Not in" list.

    EV a day = reward a day (the lower of the average and the book now)
               - what his own order on that side then earns less
               - fills a day x the cost of a fill
    the cost of a fill = shares x loss a share + 0.5% of the money a day, for 3 days

- The lower of the two rewards, because it was the nearest to what the
  next hours paid (22 hours of readings, 10 start times): the first 20
  rows then paid 94% of what the lower one said over the next 6 hours, and
  83% of what the average said. When many shares come to a side, the
  average says so only hours later.
- `recorder/fills.py` counts the fills. It goes through the recorded files
  with paper orders: $100 at the best price of each side of each market,
  behind the shares that rest there, put out again every 3 hours. A trade
  or an order that goes past the price fills as many shares as it had, not
  the whole of ours. It reads only; it places nothing.
- `recorder/value.py` does the sums. The fill rate has two parts. One is
  the rate of the orders like this one: with a 1¢ price step, the price of
  the order (10¢ or less, or more); with a 0.1¢ step, how many takers
  traded there in the last 6 hours (none, 1 or 2, more; one taker's sweep
  counts once). The other is this side's own record.
- The loss a share is what getting out at once brings 3 hours after a
  fill. The first guess for it is the owner's own fills of 2026 (2.1¢ a
  share for the 2028 candidates, 1.2¢ for the midterm races). No more
  than half of what was paid is counted.
- The place in the line (`value.PLACE`), for the fixes of the Recommended
  tab: the paper orders again, at another price. In the markets with a 0.1¢
  step, in 288 to 293 days of orders each: 29.1 fills at the best price,
  14.6 at 0.5¢ behind it, 10.9 at 1¢, 5.8 at 2¢, 1.5 at 3¢, 0.17 at 4¢ and
  none at 5¢. One step in front of everybody: 5.2 against 2.0 on the same
  sides and times. `python -m recorder.fills FOLDER --behind CENTS`
  measures one place again.
- What it was tested on (21 hours of 2026-12-21, five windows of 3 hours,
  the numbers made without the window that is tested, $100 orders): the
  first 20 of the list by reward earned $1.27 a day and lost $1.55 on
  fills, each; the first 20 by EV earned $1.06 and lost $0.39. Orders to
  fill in those hours: 11.7 predicted, 12.8 seen. That is few. The numbers
  get better with each recorder run.
- The rates come from $100 orders. At $50 they are about 10% higher, at
  $1,000 about half: a large order is worth a little more than the page
  says.
- `python -m recorder.fills FOLDER --out FILE` makes the numbers. The job
  `recorder_run.yml` does it at the end of each run from the last 7 days,
  and saves them on the data branch. The server looks there once an hour;
  until it finds newer ones it uses `recorder/fills.json`, shipped with the
  code. With the private store the server counts them itself, while the
  lines come, and needs no run. `RECORDER_VALUE=0` turns the EV off.

### The "My orders" tab

The account's own resting orders (owner, 2026-12-21: "Can you code the
recorder to keep track of the bids / asks I place"; "each time I place
one, the recorder should estimate the rewards rate that it then validates
against the official api when that info comes out"). `recorder/mine.py`
only reads: five signed GETs, the open-orders list, the earnings list, the
trade record, the positions and the free money, and a test holds the file
to those five.

- On only with the live page on, the exchange keys set AND a page key
  (`DASH_PASSWORD`) set: the orders are never served in the open.
  `RECORDER_MINE=0` turns it off.
- The open list is read every 20 seconds. An order is "placed" at the
  read that first shows it and "left the list" at the read that no longer
  does. An order he cancels on the page reads "cancelled", and it is
  measured no more from that moment, although the exchange can list it for
  some minutes longer. An order that is on the list again goes on as it
  was: the list can leave one out for a read.
- The trade record says what FILLED: it names the order in each trade. It
  is read once a minute, and at once when an order is gone or smaller.
  One line an order, "Filled", with how much of it.
- What he owns (the exchange's positions) is read once a minute, and at
  each pass for three minutes after a fill.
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
  markets posted so far.
- A day is midnight to midnight Eastern Time. The first payout rows of the
  season settled it (2026-12-21, posted the next day; until then the page
  counted UTC days): of the 38 markets with no order before the server
  started at 7:30 PM, 36 were paid what was measured up to midnight, cut
  down to a whole cent, and the other two one cent more. So the exchange
  cuts each market's day down to a whole cent, and a market that earns
  less than a cent in a day pays nothing.
- Nothing of this goes to the repository of the code, which is public. The
  state is a file on the container's disk (see "The measured totals across a
  deploy"), and, when he has one, in his private store.

### The "Shares" tab

Owner, 2026-12-21: "Okay I now own shares of something I want a quick
option on its own tab for shares I own for doing what is best with it".
`recorder/shares.py` does the sums, `recorder/orders.py` the taps. The tab
shows how many holdings no order of his takes out yet, and the address
with `#shares` opens the page on it.

- One card for each market where he has shares, or is short: what he paid,
  the best bid and ask, and one button for each way out. The filled button
  is the better one. One tap opens the whole order, the next one sends it.
- **Exit order**: an ask for shares he holds, a bid for shares he is
  short, at the best price of its side. It rests, it earns the reward, and
  it gets the better price when it fills. It goes one step in front of the
  best price only when one day of the added reward pays for that step.
- **Other party** (owner: "Another way of getting out is earning on the
  other side"): when he is short one party of a state, an ask on the other
  one. When it fills he is short both, at most one of them can win, and the
  two prices together less $1 are his. In thin books this is often the
  only side that earns: on 2026-12-21 his ask for Michigan, Democrat
  filled at 72.5¢; a bid there earned nothing, and an ask on Michigan,
  Republican at 28.4¢ earned about $2.50 a day and locked in $1.64. For
  shares that he HOLDS it is not offered: both parties bought are paid for
  until the end. Shares that are short on both sides read "locked in".
- **Sell now** (for a short, **Buy back now**): a trade at once with the
  best order of the other people. This is the one order of the page that
  trades at once, and it has the rail of the sweep that he approved on
  2026-09-14: his tap only, only shares that he has, never a price worse
  than he read, and never while an order of his own is in the way. What
  the best order does not take rests at the same price. It pays the
  exchange's taker fee: the number in the market's own record x shares x
  price x (1 - price). The cards count 0.07, what his trades at once paid
  in October 2026.
- Which one is best: of the two orders that rest, the one with the more
  dollars a day (reward, and fills x the price against the middle of the
  book). And that one or a trade at once: what one more day of it is worth.

      reward a day + fills a day x (dollars of the order - dollars now)
                   - dollars now x 0.5% x the part of his money in shares

  At zero or more, the order that rests. "Dollars now" go through the whole
  book, because the best order is often for a few shares only; a best order
  that takes less than a tenth of the shares is not offered as a way out.
  The reward and the fill rate are those of "The expected value". Money in
  shares costs him something only as far as the rest of his money is in
  use, so with most of it free an order that rests is nearly always the
  better one.
- **Better now**: when an order of his takes the shares out already, the
  same sums say if another one would do better by 5 cents a day or more
  (the side stopped earning, or the best price moved away). The card then
  names it. He cancels the old one first, so the two can never both fill.
- What he paid comes from his own trades since he last had nothing there
  (average cost). When the trades that were read do not explain what he
  has, no price is shown. The exchange's own cost number is not used: in
  September it was wrong for many positions.

### What he must see until he clears it

Owner, 2026-12-21: "on the widget if one of my orders fills that should be
what is on the widget until I clear it out. Same thing if one of my orders
is no longer earning after previously having earned." `recorder/notices.py`
keeps the notices, `recorder/mine.py` finds them, the widget shows them:

- **Filled**: the trade record names an order of his, all of it or a part.
  One notice an order; more of it filled is news again.
- **Not earning**: an order that earned for a minute or more has earned
  nothing for five minutes. It goes away by itself when the order earns
  again (his answer when asked), is cancelled or fills. Nothing is said
  while it is not known: the feed is down, or the terms are not read.
- **Order gone**: an order that earned left the list, he did not cancel it
  on the page, and the trade record names no fill of it for three minutes
  more. The exchange took it off (all of them at once on 2026-09-11 and
  2026-09-18), or he cancelled it in the exchange's own app. It goes away
  by itself when the order is on the list again.
- Clearing is the widget's own: it remembers what he cleared, and a notice
  comes back only with news in it. The server keeps the newest 60 for 30
  days, and hands them on at a deploy with the measured totals.

### Orders from the page

Owner, 2026-12-21: "Now make it so that I can place orders from the
website". `recorder/orders.py`. A market opened on the page has a form
above its order book (bid or ask, price, shares), filled with the best
price and the order size of "Where to rest", and each order in "My orders"
has a Cancel button.

- **The page key is enough** (owner, 2026-12-21: "orders don't need a
  second code"), as in the earlier apps: whoever has the key can place
  and cancel. It is on wherever "My orders" is on, `RECORDER_ORDERS=0`
  turns it off, and it is never on for a page with no key set or for the
  recorder runs on GitHub (they have no page). The key goes in a header,
  never in the address.
- The key cannot be guessed at speed: after ten wrong keys in ten minutes
  an address must wait (`live.KeyGuard`), for every call that needs the
  key. Only that address waits, so a stranger cannot lock the owner out.
- **Two taps.** "Review order" sends nothing: it reads the market, his
  orders, his position and his buying power, and shows the exact order,
  what it does if it fills, its reward estimate (the same average as
  "Where to rest") and what he should know (it is much better than the best
  price, the price step moved it, it takes more than his buying power, he
  has the same order already, it earns nothing now and why). "Place
  order" reads all of it again and sends that order. If it would now do
  something else, nothing is sent.
- **Never two times.** A review can place one order. A double tap, or a
  request repeated after a lost answer, gets the first one's answer. A
  placement with no clear answer is looked for on the open list and never
  sent again.
- **It rests or is refused** (with one exception, "Sell now" on the Shares
  tab): post-only, good-till-cancelled, through
  `v3/orders.py` and its rails (confirmed by the order's id; never the
  exchange's change-order call; at most 20,000 shares an order).
- **Move order** (the Recommended tab, 2026-12-22): the same shares at
  another price. The new order goes first; when it rests, all of it, the
  old one is cancelled. A new order that is refused, or cut to his money,
  leaves the old one where it is, and with no clear answer the old one is
  not cancelled and he is told. For an order that takes shares out it is
  the other way round, so that shares are never offered two times: the old
  one is cancelled first, the trade record is read, and only then the new
  one goes. If the old one does not come off the list, or a part of it
  filled, the new one is not sent.
- Only the markets on the watch list, and never econ markets. Cancel
  works for each of his open orders.
- A sale counts what his other asks already offer, so shares are not
  offered two times. An order larger than what is free of his position is
  an opening order, and the review says so.
- Nothing calls this file but his taps: no loop, no timer, no rule. A
  test holds the package to that.
- The exchange has refused orders from a server address before (HTTP 403,
  "looks like a VPN": 09-05, 09-10, 09-12). A new deployment gets a new
  address. The page says so when it happens.

### The measured totals across a deploy

`recorder/handover.py`. At a deploy the new copy of the server starts
while the old one still answers at the page's address, so the new copy
asks the old one for what "My orders" has measured, before it opens its
own port: a GET signed with the page key (the key itself is not sent),
one try, eight seconds. It is off until `RECORDER_SELF_URL` holds the
page's address, and it works from the deploy after the one that brings
it. Without it, a new deployment starts the totals again. With the private
store there is a second way: when no old copy answers (a crash, a restart
by the platform), the new copy goes on from the last state that was saved
there, an hour old at most.

### The private store

Owner, 2026-12-22, about the plan for later: "most of the data that will be
relevant to future plans will be generated in the future. We're just
starting. We want to be ready." And to a private place for it: "Go ahead".

`recorder/private.py`. It is on when both settings are there, and without
them nothing changes:

- `DATA_REPO`: the name of a private GitHub repository of his.
- `DATA_TOKEN`: a fine-grained key for that one repository, with Contents:
  Read and write. It goes to api.github.com and to no other address, and is
  in no file, no log line and no answer of the page.

What the server then saves there, on its main branch:

| File | What | When |
|---|---|---|
| `rec/<date>/<time>-<boot>-<number>.jsonl.xz` | books and trades, in the small format (see "The file format"): about 9 MB a day in place of 28 | every 15 minutes |
| `terms/<date>/<time>.json.gz` | the reward list | when it changed |
| `mine/<date>/<time>.json.gz` | his orders: what rests and what each earns, what left, the trades, the measured dollars, the payouts, his shares and free money | each hour, and at the stop |
| `mine/state.json` | all that "My orders" knows, to start again from | each hour, and at the stop |
| `model/parts/<date>-<boot>.json` | the paper orders of one day ("The expected value"), as plain sums | each hour, and at the stop |
| `status.json` | the last report | every 15 minutes |

- **Nothing goes there while the repository is public.** GitHub is asked
  right before each write. The files then wait, and the Live tab says why.
  The repository of the code is never taken as the store.
- The Live tab shows when a file was last saved, or what is wrong: the key
  is not accepted or ends soon, the name is wrong, the key cannot write, the
  repository is public or almost full (4 of the 5 GB that GitHub asks to
  stay under: about a year; then a second repository and its name in
  `DATA_REPO`). Files that could not go wait in memory, and go later.
  `/widget.json` has only `store` (off, ok, problem) and `saved_ms`.
- Of the same order, trade or hour in two files of `mine/`, the later file
  is right: each file goes one hour back over the one before it, and the
  first one after a start has all.
- The averages after a restart come from these files, and from the public
  ones only for the time before the first of them.
- The fill numbers of the last 7 days are the sums of `model/parts` and of
  the day that runs. They take the place of those of the 6-hour runs when
  they have as many hours, or when nobody has made those new for two days.
- With it the server does all that the 6-hour runs do, so these can end.

### The phone widget's summary

`/widget.json` (`recorder/summary.py`) is the one answer about the account
that is served WITHOUT the page key, because a Home Screen widget cannot
hold a key. Owner, 2026-12-21, told that anyone with the app's address
could read it and offered a version with no order details: "I'd be more
comfortable with much more being shown." It holds his resting orders
(market, side, price, size, what each earns, the prediction), the measured
and paid dollars per day, the dollars an hour and how many orders earned
for each quarter of an hour of the last 24 hours (`river`, for the picture
on his Lock Screen, which takes the past 6 hours of it; a quarter that was
not measured is `null`), the notices (what
filled, stopped earning or is gone), and the best market sides he has no
order and no shares in, in the order of their expected value (`rate` is
after the cost of fills). It never holds an order id, a key, a balance or
a list of what he owns.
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

### The reward list over time

Owner, 2026-12-22, about the plan for later: "most of the data that will be
relevant to future plans will be generated in the future. We're just
starting. We want to be ready."

The exchange's reward list shows the terms of now and nothing of before,
and the exchange changes them every few weeks. The recorded books say how
many shares rested; without the pool of that day they do not say what a
share earned. So each recorder run on GitHub also reads the whole politics
list every 30 minutes (`recorder/pools.py`; public, no key) and writes it
down when the run starts and each time something in it changed: every
market with a paying program, watched or not, under its terms (program,
pool, Target Size, discount, Max Spread, start) and by the exchange's
subcategory. A list that was not read to its end is never written. Economic
data markets are left out. `pools.read_file(bytes)` gives {market: terms}
back. The server with the page does the same when it has the private store.
`RECORDER_POOLS=0` turns it off.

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
- `reward_list`: when the reward list was last read, how many markets it
  had, and how many files of it this run wrote; `error` should be empty.
- `store`: his private store; `note` should be empty.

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

The small format (`"v":2` in the header, `.jsonl.xz`, `recorder/small.py`)
is what goes to the private store. It has the same lines, less what is not
needed later: the changes of one market within one second are one `d` line
with the sizes at the end of it, but none goes over a trade of that market;
there is no `rf` line, no `n`, and no `x` on books. At the end of each
second the books are the same as in the first format, and on the first 36
hours of files the paper orders gave the same fill numbers.

`python -m recorder.replay FILES...` rebuilds the books and prints a
summary for each market. It takes both formats, and so do `fills` and
`refill`.

## Limits

- The feed gives the total size at each price, not single orders.
- If the app restarts, the minutes since the last file are lost (at most
  one file's worth; a normal stop uploads first).
- The exchange allows 100 markets a subscription and ten subscriptions a
  connection, so 500 markets a connection; the recorder opens two.
