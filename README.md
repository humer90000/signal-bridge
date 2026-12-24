# SignalBridge

Self-hosted bridge from TradingView alerts to MetaTrader 5. An alert comes in, the server checks it
against your rules and risk limits, and an EA in the terminal places the order.

    TradingView --webhook--> server (python, sqlite) <--poll-- EA in MT5 --> broker

**Pilot, version 0.1.** Do not put real money on it yet. See [status](#status) for what was really
tried and what was not.

## What it does

Signals
* several sources per strategy, all must agree within N candles (optionally filtered by signal class)
* late alerts, alerts for a candle that is still open and repeats are dropped
* filters: higher timeframe bias, weekdays and sessions in any timezone, news calendar from a CSV,
  blocked price zones, spread, price moved too far

Money
* lot size from the broker's own tick value, lot step and margin
* limits for risk per signal, open risk, margin, position count and daily loss
* several take profit targets (one position each), breakeven and trailing stop
* every order carries a stop loss; a missing stop is put back or the position is closed

When things break
* an order is not sent twice after a crash, restart or lost connection
* no new entries while the EA or the broker is offline
* emergency stop and close all, Telegram or webhook messages, small status page, `/health`
* several accounts / brokers, symbol names may differ between them

Also in the repo: a daily RSI + OBV divergence indicator for stocks ([docs](docs/indicator.md)), an
adapter for indicators that only give plots, and a broker simulator so you can try it without MT5.

Server needs only the Python standard library (plus `tzdata` on Windows).

## Install

You need Python 3.10+, MetaTrader 5 with a **demo** account, and for real TradingView alerts a
TradingView plan with webhooks and a public https address.

    git clone https://github.com/humer90000/signal-bridge
    cd signal-bridge
    pip install -r requirements.txt
    cp config/config.example.json config/config.json      # Windows: copy config\config.example.json config\config.json

Make three different secrets, one run of this per secret:

    python -c "import secrets;print(secrets.token_urlsafe(32))"

| key in `server` | who uses it |
|---|---|
| `webhook_secret` | goes inside every TradingView alert |
| `executor_token` | the EA |
| `admin_token` | status page and stop / resume calls |

They can also come from `SB_WEBHOOK_SECRET`, `SB_EXECUTOR_TOKEN` and `SB_ADMIN_TOKEN`.
`config/config.json` is in `.gitignore`, keep it that way.

## Try it without MT5

The example strategy trades only in London hours and needs a 15 minute bias and a news file. For a
test set these in `config/config.json`:

    "sessions": [], "weekdays": [0,1,2,3,4,5,6], "htf_timeframe": 0     (in the strategy)
    "news": {"file": ""}

Then three terminals:

    python -m signalbridge serve
    python -m signalbridge simulate
    python -m signalbridge send --action buy      # in the first 30 seconds of a minute

`send` prints one answer per source, the last one should say `accepted`. Status page is on
http://127.0.0.1:8080, paste the admin token there. Delete `signalbridge.db` and `sim-journal.json`
before connecting a real terminal.

## Configure

Three blocks matter, all options are in [docs/settings.md](docs/settings.md).

    "accounts": [
      {"id": "demo", "symbols": {"XAUUSD": "XAUUSD"}}
    ],

`id` must match `AccountId` in the EA. Left side of `symbols` is the name in the alert, right side the
name at your broker (look in Market Watch, suffixes are common).

    "strategies": [{
      "name": "gold-m1", "symbol": "XAUUSD", "timeframe": 1,
      "required": [{"source": "luxalgo", "classes": ["3", "4"]}, {"source": "swift"}],
      "window_bars": 3, "max_signal_age_sec": 30,
      "timezone": "Europe/London", "sessions": ["08:00-17:00"], "weekdays": [0, 1, 2, 3, 4]
    }]

`source` is any name you choose, the alert has to send the same one. `timeframe` is in minutes, 1440
for daily.

    "risk": {
      "risk_percent": 0.5, "max_open_risk_percent": 2.0, "daily_loss_percent": 3.0,
      "targets_r": [1.0, 2.0], "stop_mode": "signal", "max_spread": 0.6
    }

`risk` is shared by all strategies and accounts. `max_spread` and `stop_distance` are in price units,
so one value rarely fits both gold and stocks: set `max_spread` to 0 or run two servers.

Check the file, then start:

    python -m signalbridge check
    python -m signalbridge serve --log signalbridge.log

`POST /api/v1/admin/reload` applies a changed config without restart (not host, port or database).

## MT5

1. File > Open Data Folder, copy `mql5/SignalBridgeEA.mq5` into `MQL5/Experts`, compile with F7.
2. Tools > Options > Expert Advisors: allow algo trading and add the server address to the
   WebRequest list (`http://127.0.0.1:8080`, or your https address).
3. Put the EA on one chart and fill in:

| input | value |
|---|---|
| `ServerUrl` | same address as in step 2 |
| `AccountId` | `accounts[].id` |
| `ExecutorToken` | `server.executor_token` |
| `MaxVolumePerOrder` | 5.0 lots. Bigger orders are refused, raise it if your symbol trades in large volumes |
| `MaxBotPositions` | 5, local limit |

The Algo Trading button has to be on. If trading is blocked the Experts tab says which switch.
WebRequest does not work in the Strategy Tester. A second broker is a second terminal with its own
`AccountId`.

## Public address for TradingView

TradingView posts only to ports 80/443, gives up after 3 seconds and requires 2FA on your account.
Keep the server on 127.0.0.1 and put a reverse proxy with https in front. Only `/webhook`,
`/health` and `/api/v1/sync` should be reachable from outside. Caddy and nginx examples, systemd and
Windows autostart are in [docs/setup.md](docs/setup.md).

## TradingView alerts

Webhook URL is `https://your.domain/webhook`, frequency "Once per bar close", message:

    {"secret":"YOUR_WEBHOOK_SECRET","source":"luxalgo","symbol":"XAUUSD","action":"buy","class":"3",
     "timeframe":"{{interval}}","bar_time":"{{time}}","price":{{close}},"sl":null}

| field | |
|---|---|
| `secret`, `source`, `symbol`, `action` | required, `action` is `buy` or `sell` |
| `timeframe` | minutes, `D` and `W` work too |
| `bar_time` | candle **open** time, ISO text or unix seconds / milliseconds |
| `price`, `sl` | used for the stop when `stop_mode` is `signal`; with `null` set `stop_mode` to `distance` |
| `class` | optional, for `classes` in the strategy |
| `kind` | `entry` (default) or `bias` for the higher timeframe filter |

One alert per source and direction. For an indicator that only draws plots use
`pine/signalbridge_adapter.pine` and "Any alert() function call". The divergence indicator builds the
message itself, see [docs/indicator.md](docs/indicator.md).

## When nothing happens

The answer to the webhook and the events on the status page give the reason.

| reason | meaning |
|---|---|
| 401 | wrong secret |
| `no_matching_strategy` | symbol, timeframe or source differs from the config |
| `stale_signal`, `candle_not_closed` | alert late or early, check the server clock |
| `waiting_for:x`, `disagreement:x` | source x has not confirmed, or says the opposite |
| `outside_session`, `news_*`, `htf_bias_*` | a filter |
| `executor_offline` | EA not running, wrong URL or token |
| `trading_not_allowed` | a trading switch in MT5 is off |
| `instrument_spec_unavailable` | broker symbol name is wrong or has no quote |
| `spread_too_wide`, `cooldown`, `duplicate_position` | as it says |
| `minimum_volume_exceeds_risk`, `insufficient_margin` | account too small for this stop |
| `emergency_stop`, `daily_loss_limit` | blocked until resume / next day |

Stop, close everything, resume:

    curl -X POST -H "Authorization: Bearer ADMIN_TOKEN" http://127.0.0.1:8080/api/v1/admin/stop
    curl -X POST -H "Authorization: Bearer ADMIN_TOKEN" http://127.0.0.1:8080/api/v1/admin/flatten
    curl -X POST -H "Authorization: Bearer ADMIN_TOKEN" http://127.0.0.1:8080/api/v1/admin/resume

## Status

Tried
* automated tests on Linux and Windows, including killing the server and breaking the network
* MetaQuotes demo account, XAUUSD, server and terminal on one Windows 11 machine
* server on Linux behind nginx and Cloudflare, with the simulator as the terminal
* indicator signals in TradingView compared candle by candle with a Python version of the rules

Not tried yet
* a webhook sent by TradingView itself
* MT5 connected to a server on another machine
* a real broker, real money, spread betting symbols
* the plot adapter has not been compiled in TradingView
* running for days without attention

Details in [docs/testing.md](docs/testing.md). Known limits and failure behaviour in
[docs/how-it-works.md](docs/how-it-works.md).

Not financial advice, no warranty. Leveraged trading can lose a lot, quickly.
