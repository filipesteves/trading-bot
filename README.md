# Binance Trading Bot

This is a self-contained Binance trading bot that supports both **backtesting** and **live trading** modes. It uses a **Bollinger Bands + RSI** strategy: buy when price is oversold (RSI &lt; 30, below lower BB, hammer candle, momentum confirmation), sell when RSI &gt; 65.

**Important**: This bot is configured to work with a USDC balance for trades (quote asset) and a USDC trading pair. Customizing it to different quote asset and trading pair(s) should be pretty straight forward by changing a few lines of code.

## Strategy Logic

### Live trading (what the bot uses when running with `--live`)

- **Single strategy:** BB+RSI on the interval you pass (e.g. `--interval 1h`).
- **Long entry (signal 1):** RSI &lt; 30, price below lower Bollinger Band, price below EMA 50, hammer-like candle, and short-term momentum confirmation (3-candle).
- **Long exit (signal 0):** RSI &gt; 65.
- Each cycle (~60s) the bot fetches the latest candles, computes indicators, and takes the **last bar’s** signal: buy when signal 1 (no position), sell when signal 0 (in position). Market orders only; buy uses ~95% of quote balance.

### Backtesting (extra behaviour, not used in live)

- Backtests can use **1h signal confirmation** (momentum strategy on 1h data) and **BTC regime** (bull/bear from BTC vs 200 MA) when the relevant data files exist.
- Exit logic in backtest includes partial take-profits (1.5x, 2x), trailing stops, and time-based exits. Live mode has no trailing or partial exits—only full buy/sell on signal.

### Other strategies in the code (backtest / reference only)

- **Dip buy strategy:** RSI &lt; 30, below lower BB, below EMA50, hammer, volume spike; exit on RSI &gt; 65 or above upper BB.
- **Momentum strategy:** Used on 1h for confirmation in backtest (upper BB breakout, RSI &gt; 55, EMA slopes, volume spike).
- **RSI reversal:** Optional bear-regime logic (RSI &gt; 70 short, exit RSI &lt; 30).

## Features

- Works with **USDC pairs** (e.g. `SOLUSDC`, `ADAUSDC`). Quote asset is set by `QUOTE_ASSET` in `bot.py` (default USDC).
- Telegram alerts: trade entries/exits, daily balance summary, price spike alert (stub: asks sell/hold, currently always holds).
- Telegram command interface: `/status`, `/pause`, `/resume`, `/sellnow`, `/update`, `/log`, `/indicators`.
- Self-update via Telegram: `/update` runs `git pull` and restarts the systemd service (service name set by `SYSTEMD_SERVICE_NAME` in `bot.py`).
- Error handling and retries for Binance API.

## CLI Commands

### Backtesting

Run a backtest with a selected asset, interval, and date range:

```bash
python3 bot.py --asset SOLUSDC --interval 1h --start 2024-01-01 --end 2024-06-01
```

### Live Trading

Run the bot in live mode using:

```bash
python3 bot.py --asset SOLUSDC --interval 1h --live
```

> ❗ In live mode, `--start` and `--end` are ignored.

## Environment Variables

Set the following for full functionality (e.g. in a `.env` file; copy from `env.sample`). The bot loads them via `python-dotenv`.

```bash
BINANCE_API_KEY=your_api_key
BINANCE_API_SECRET=your_api_secret
TELEGRAM_TOKEN=your_telegram_bot_token
TELEGRAM_CHAT_ID=your_chat_id
```

## Telegram Commands

While the bot is running live, you can interact with it via Telegram:

- `/status` — Pause state, open position size, USDC balance, unrealized PnL
- `/pause` — Pause trading (no new buys/sells)
- `/resume` — Resume trading
- `/sellnow` — Immediate market sell of full position
- `/update` — Run `git pull` in the bot directory and restart the systemd service (see `SYSTEMD_SERVICE_NAME` in `bot.py`)
- `/log` — Last 20 lines of the service log (journalctl)
- `/indicators` — Current RSI, Bollinger Bands, EMA 50/200

## Running as a Service (Raspberry Pi)

The service name used by `/update` (restart) and `/log` (journalctl) is set in `bot.py` as **`SYSTEMD_SERVICE_NAME`** (default: `tradingbot`). The unit file name should match (e.g. `tradingbot.service`).

### 1. Create a service file

```bash
sudo nano /etc/systemd/system/tradingbot.service
```

Paste the following (adjust paths and env vars):

```
[Unit]
Description=Binance Trading Bot
After=network.target

[Service]
ExecStart=/usr/bin/python3 /path/to/trading-bot/bot.py --asset SOLUSDC --interval 1h --live
WorkingDirectory=/path/to/trading-bot
Restart=always
Environment="BINANCE_API_KEY=your_api_key"
Environment="BINANCE_API_SECRET=your_api_secret"
Environment="TELEGRAM_TOKEN=your_telegram_token"
Environment="TELEGRAM_CHAT_ID=your_telegram_chat_id"

[Install]
WantedBy=multi-user.target
```

### 2. Enable and start the service

```bash
sudo systemctl daemon-reload
sudo systemctl enable tradingbot
sudo systemctl start tradingbot
```

### 3. Check status and logs

```bash
sudo systemctl status tradingbot
journalctl -u tradingbot.service -f
```

If you use a different service name (e.g. `binancebot`), set **`SYSTEMD_SERVICE_NAME = "binancebot"`** at the top of `bot.py` so `/update` and `/log` work correctly.

---

## Notes

- **Historical data:** Backtests read CSVs from `./data/` (e.g. `historical_solusdc_1h.csv`). Use `fetch_historical_data.py` with `--output ./data` to download from Binance.
- **Quote asset** is set by **`QUOTE_ASSET`** in `bot.py` (default USDC). Live trading is intended for USDC pairs.
- **Backtest:** Use `--equity` to set starting balance (default 1000).
- Copy `env.sample` to `.env` and fill in your keys; the bot loads them via `python-dotenv`.

---

Happy Trading! 💸
