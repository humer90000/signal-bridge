# Testing

    pip install -r requirements-dev.txt
    python -m pytest

There are unit tests, engine tests with a fake broker and a breakable network, HTTP tests including
killing the server process, random failure runs, and the EA source compiled with g++ against a fake
MT5 api (skipped on Windows or without g++).

## Bugs found so far (fixed)

* max volume could end up off the lot step
* deleting the EA journal could repeat an order
* positions older than 30 days dropped out of reconciliation
* failing close flooded the order table and notifications
* Windows: no timezone data, and two servers could share a port
* junk requests without the secret were written to the db
* status page columns unreadable
* MT5 reuses its socket, the server spoke HTTP/1.0 and every second poll failed
* chart timeframe change locked the EA out for 15 seconds
* a burst of alerts was partly dropped (listen backlog of 5)
* some junk alerts, snapshots and config values ended in a traceback instead of an error
* server clock set back could let an old order through
* a second EA on the same account wrote an event row every second

## Stress runs

Done by hand with throwaway scripts, not part of the test suite. Real server process, simulated
broker and EA.

* 3 accounts behind a proxy that drops, cuts, delays and repeats requests, server killed with
  `kill -9` every 5-20 seconds, EA crashing and losing its journal. No order placed twice, db matched
  the broker at the end.
* the compiled EA in 2500 random runs with damaged journal files, same checks
* 1000 alerts at once, 600 stalled connections, disk full, random bytes on every input

The stalled connections each hold a thread until they time out (65s), there is no cap. Keep the
port behind a proxy if it faces the internet.

## On MT5

MetaQuotes demo account, XAUUSD: orders filled with stops, flatten, emergency stop, server restart
with open positions, 60 copies of one alert (one entry), a second EA on the same account. Profit in
the db matched the terminal history.

Server on Windows 11: 50, 200 and 500 alerts at the same moment, all answered.

## Indicator

`tests/test_pine_indicator.py` runs the .pine file in PineTS (needs node, see the top of the file)
and compares it with the same rules written in Python. By hand it was also run on 50 large Nasdaq
stocks, daily candles 2013-2018: same 553 signals both ways, nothing moved in 1484 runs on shortened
history.

## Behind a real domain

Server on Ubuntu 24.04 behind nginx and Cloudflare, simulated EA talking to it over https:
bad secret / junk / huge body refused, status page not reachable, 60 repeats of one alert gave no
extra orders, 200 parallel alerts all answered (slowest 0.11s), kill -9 came back with nothing
executed twice, stop button blocks a new signal, daily stock alert in the indicator's format filled.

Found there: Cloudflare answers 403 to the default Python-urllib user agent, so `send` and
`simulate` did not work through it. Fixed.

## Still to do

* send a real webhook alert from TradingView
* real broker symbol specs (spread betting gold especially)
* compile the Pine adapter, test real alerts from the indicators
* try it on a real Windows VPS (tests already pass on Windows in CI)
* breakeven on a live chart, run it for several days
