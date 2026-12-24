# SignalBridge

TradingView alerts -> your own rules and risk limits -> MetaTrader 5.

**Work in progress.** This is an early pilot (0.1). Server, simulator and EA have tests, and it has
traded on a MetaQuotes demo account, but never on a real broker or with real TradingView alerts.
Don't put real money on it.

The idea: combine signals from several indicators (closed ones too) and don't do anything silly
when the connection drops.

## What it does

* waits until all your signal sources agree (within N candles)
* filters: higher timeframe bias, trading hours, news, price zones, spread
* lot size from the broker's own tick value and margin, split over a few targets
* limits for risk per trade, open risk, margin, position count, daily loss
* every order goes with SL and TP, plus breakeven / trailing
* an order is never sent twice, even after a crash or lost connection
* emergency stop button, Telegram messages, a small status page
* works with several accounts / brokers (symbol names can differ)

Python standard library only (Windows also needs `tzdata`).

## Quick try, no MT5 needed

    pip install -r requirements.txt
    cp config/config.example.json config/config.json

Put three different secrets into the config (`python -c "import secrets;print(secrets.token_urlsafe(32))"`).
To test at any time of day also set `"sessions": []`, `"weekdays": [0,1,2,3,4,5,6]`,
`"htf_timeframe": 0` and `"news": {"file": ""}`.

    python -m signalbridge serve
    python -m signalbridge simulate              # second terminal
    python -m signalbridge send --action buy     # third one, in the first 30s of a minute

Then open http://127.0.0.1:8080 and paste the admin token.

## More

* [docs/setup.md](docs/setup.md) - VPS, TradingView, MT5
* [docs/settings.md](docs/settings.md) - config options
* [docs/indicator.md](docs/indicator.md) - daily RSI + OBV divergence indicator
* [docs/how-it-works.md](docs/how-it-works.md) - internals and what happens when things break
* [docs/testing.md](docs/testing.md) - what is tested and what is still to do

Not financial advice, no warranty. Leveraged trading can lose a lot, quickly.
