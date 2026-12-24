# Setup

Easiest is one Windows VPS with both the server and MT5 on it.

## Server

Python 3.10 or newer.

    pip install -r requirements.txt
    copy config\config.example.json config\config.json
    python -m signalbridge check
    python -m signalbridge serve --log signalbridge.log

Secrets can also come from `SB_WEBHOOK_SECRET`, `SB_EXECUTOR_TOKEN`, `SB_ADMIN_TOKEN`.
For autostart use Task Scheduler or NSSM. Keep the clock synced, late alerts are judged by it.

## HTTPS

TradingView only posts to port 80/443 on a public IPv4 address, needs 2FA on your account and a plan
with webhooks, and gives up after 3 seconds. Keep the server on localhost and put a proxy in front.
With Caddy, exposing only what has to be public:

    bot.example.com {
        handle /webhook { reverse_proxy 127.0.0.1:8080 }
        handle /health  { reverse_proxy 127.0.0.1:8080 }
        respond 404
    }

Open the status page over RDP, a VPN or an SSH tunnel.

The server can also live on a Linux box away from MT5 (behind nginx for example). Then the EA gets
the https address in `ServerUrl`, the same address goes into the WebRequest list, and only
`/webhook`, `/health` and `/api/v1/sync` need to be public.

## MT5

1. Copy `mql5/SignalBridgeEA.mq5` into `MQL5/Experts` (File > Open Data Folder) and compile with F7.
2. Tools > Options > Expert Advisors: allow algo trading, add `http://127.0.0.1:8080` to WebRequest URLs.
3. Drop the EA on one chart, fill in `AccountId` (same as in config) and `ExecutorToken`.

WebRequest doesn't work in the Strategy Tester, use a demo account.
Second broker = second terminal with its own `AccountId`.

## TradingView alerts

If the indicator lets you write the alert message:

    {"secret":"...","source":"luxalgo","symbol":"XAUUSD","action":"buy","class":"3",
     "timeframe":"{{interval}}","bar_time":"{{time}}","price":{{close}},"sl":null}

Always "Once per bar close". One alert per source and direction. If nobody sends a stop, set
`risk.stop_mode` to `distance`.

If it only has plots: add `pine/signalbridge_adapter.pine`, pick the BUY and SELL plots, enable it,
alert on "Any alert() function call".

Higher timeframe bias is the same message with `"kind":"bias"`.

Check first what your indicator really sends and whether it repaints.

## Before going live

- [ ] EA compiles, status page shows no `block`
- [ ] demo order has the right size, SL and TP (check the money at risk by hand for your symbol)
- [ ] pull the network, restart server and terminal: nothing doubled
- [ ] "close all" works, notifications arrive, something watches `/health`
- [ ] a few weeks on demo, then minimum lot
