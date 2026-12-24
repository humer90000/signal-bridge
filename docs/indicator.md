# RSI + OBV divergence indicator

`pine/rsi_obv_divergence.pine`, Pine v6, for daily stock charts.

## Rules

A swing low is a candle with no lower low in the 5 candles before it and only higher lows in the
3 after it. Two swing lows 5 to 60 candles apart are compared.

* buy: price lower low, RSI higher low **and** OBV higher low
* sell: price higher high, RSI lower high **and** OBV lower high

RSI and OBV are read on the same two candles as the price swing. A divergence that shows up in the
indicator a few candles away from the price swing is not counted. All numbers are inputs.

"Also mark RSI-only / OBV-only" shows the half signals, handy to see what the confluence removes.

## Repainting

The signal appears on the candle that confirms the swing, 3 candles after the swing itself with the
default settings, and only when that candle has closed. After that it stays where it is. The line
between the swings is drawn backwards, at the same moment, it is not something you could have seen
earlier. Nothing from higher or lower timeframes is used.

TradingView can reload history with adjustments (splits, dividends if you switch them on), then the
chart is recalculated on the new prices.

## Alerts

Two normal alert conditions: "Buy - bullish confluence" and "Sell - bearish confluence". Choose
"Once per bar close". For a whole Nasdaq-100 watchlist use a watchlist alert (paid plan) or the
Pine screener.

## Sending to SignalBridge

Turn on "Send JSON alerts", fill in the secret, create the alert with "Any alert() function call".
One strategy per symbol in the config:

    {"name": "aapl-daily", "symbol": "AAPL", "timeframe": 1440, "window_bars": 1,
     "max_signal_age_sec": 120, "required": [{"source": "rsiobv"}],
     "timezone": "America/New_York", "sessions": [], "weekdays": [0, 1, 2, 3, 4]}

`symbols` in the account maps it to the broker name. `max_spread` is in price units, set it for
stocks.

Think about timing: a daily candle closes when the stock market closes, so many brokers will refuse
the order right then. For real use this probably wants "enter at the next open", which the bridge
does not do yet. It was also only tried with one symbol at a time, not a hundred.

## Checked in TradingView

Bars and decisions were written out with Pine Logs and compared with the python version of the rules:

* AAPL, TSLA, NFLX daily, 1499 candles each, 32 signals after warm-up, no differences
* BTCUSDT 1m, 34 signals, no differences. Equal lows/highs: allowed on the left side of a pivot,
  not on the right (that is the only variant that matches)
* 52 candles watched live, one signal among them. After reloading the history every candle said
  the same as it did at its close

## Not checked

* no alert has been sent from TradingView itself (webhooks need a paid plan)
* live candles were only watched on a 1 minute crypto chart, not on a daily stock close
* no claim that it makes money, it was not backtested for profit
