# Settings

All in `config/config.json`. Typos and wrong types are refused. To apply changes without restart:
`POST /api/v1/admin/reload` with the admin token (host, port and database still need a restart).

**general**
`command_ttl_sec` (20) - an order older than this is never sent.
`executor_timeout_sec` (15) - silence after which an account is "offline".
`accounts` - `id` (same as in the EA), `symbols` (e.g. `{"XAUUSD": "XAUUSD_SB"}`), `enabled`.

**strategies**
`symbol`, `timeframe` (minutes) - what the alerts carry.
`required` - list of `{source, classes}`, all of them must agree.
`window_bars` (3), `max_signal_age_sec` (30, counted from candle close).
`htf_timeframe` (0 = off), `htf_valid_bars` (2).
`allow_long`, `allow_short`.
`timezone`, `sessions` like `["08:00-17:00"]` (empty = all day), `weekdays` (0 = Monday).
`blocked_zones` - `[{"low": 2690, "high": 2700, "block": "buy"}]`, broker prices.
`cooldown_sec` (60).

**risk** (same for all accounts)
`risk_percent` (1) - per signal, split between targets.
`max_open_risk_percent` (2), `max_margin_percent` (30), `max_positions` (5).
`daily_loss_percent` (3), `flatten_on_daily_loss` (false). The day follows the first strategy's timezone.
`targets_r` ([1, 2]) - one position per target, fewer if min lot doesn't allow it.
`stop_mode` - `signal` or `distance` (+ `stop_distance`).
`min_stop_distance`, `max_stop_distance`, `max_spread` - in price units, 0 = off.
`max_deviation` - only makes sense when chart and broker feeds match.
`breakeven_at_r` (1), `breakeven_offset`, `trailing_distance`.

With `stop_mode: signal` the distance between `price` and `sl` from the alert is applied to the broker
price, so a different feed doesn't change your risk.

**news** - `file` is a CSV like `2027-01-08T13:30:00+00:00,high,NFP`, with `before_min` / `after_min`.
If the file is missing, broken or older than `max_file_age_hours`, there is no trading. Empty = off.

**notify** - `telegram_token` (or `SB_TELEGRAM_TOKEN`), `telegram_chat_id`, `webhook_url`.
