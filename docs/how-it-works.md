# How it works

    TradingView --webhook--> server (rules, risk, sqlite) <--poll--> EA in MT5 --> broker

The EA polls because MT5 can't listen for connections. Each request has the whole picture (account,
symbol specs, positions, closed deals, results not yet confirmed), so a lost message just gets fixed
by the next one.

Order states: `pending` -> `sent` -> `filled` -> `closed`, or `failed` / `expired` / `cancelled`.
`unknown` means the broker didn't answer; the risk stays reserved until we find out.

Why nothing is sent twice: the EA writes the id to a journal before sending, never repeats a known id,
puts the id into the order comment and looks for it at the broker before sending.

## When things break

| what | result |
|---|---|
| same alert twice | one trade |
| alert late or candle still open | rejected |
| EA offline | no new orders, message sent, `/health` returns 503 |
| request or reply lost, or cut in half | retried, executed once |
| outage longer than the ttl | order is dropped |
| terminal crashes during a send | not resent, checked against broker history |
| server restart | state comes from sqlite, waits for fresh data |
| broker connection lost | positions are not assumed closed, no entries |
| position without stop | stop put back, or closed |
| unknown position with our magic number | entries blocked until you deal with it |
| close keeps failing | retried every few seconds, one message a minute |
| two EAs with the same id | second one is refused |

## Limits

* gaps and slippage can make a loss bigger than planned
* commission and swap are not in the lot calculation
* breakeven and trailing need server + EA running (the first SL/TP stay at the broker)
* if a broker rewrites comments *and* an order times out, you'll have to sort that position manually
* manual positions aren't managed
* deposits/withdrawals during the day confuse the daily loss limit
* netting accounts get one target only

To plug in another platform, implement the same sync calls - `sim.py` shows how.
