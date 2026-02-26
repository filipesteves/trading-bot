#!/usr/bin/env python3
"""
trading-bot/bot.py
==================
Self-contained back-test engine with Bollinger Bands + RSI strategy.
Supports backtest (--asset, --interval, --start, --end) and live mode (--live).
Telegram commands are available in live mode for status, pause, resume, and update.
"""

import argparse
import json
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import requests
from binance.client import Client
from binance.exceptions import BinanceAPIException
from dotenv import load_dotenv

load_dotenv()

# Quote asset for the trading pair (used to pay for buys and receive when you sell).
QUOTE_ASSET = "USDC"

# Systemd service name used by /update (restart) and /log (journalctl). Change to match your service file.
SYSTEMD_SERVICE_NAME = "tradingbot"

# Binance kline DataFrame column names (from API get_klines / get_historical_klines).
BINANCE_KLINE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_asset_volume", "number_of_trades",
    "taker_buy_base", "taker_buy_quote", "ignore",
]

# === GLOBAL PAUSE FLAG ===
PAUSED = False
last_update_id = None  # For tracking Telegram updates


def binance_request_with_retries(func, *args, retries=3, delay=5, **kwargs):
    """Call a Binance API function with exponential backoff on failure."""
    for attempt in range(retries):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            print(f"[Binance API Retry] Attempt {attempt+1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(delay * (2 ** attempt))
            else:
                raise


def send_telegram_message(message: str):
    """Send a message to a Telegram chat."""
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[WARN] Telegram token/chat_id not set in environment.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = {"chat_id": chat_id, "text": message}
    try:
        requests.post(url, data=data, timeout=10)
    except Exception as e:
        print(f"[Telegram Error] {e}")

def ask_telegram_decision(message: str, timeout=120):
    """Send a message and wait for a decision (sell/hold) from Telegram."""
    send_telegram_message(message + "\nReply with 'sell' or 'hold'.")
    # Placeholder: In real implementation, poll Telegram for reply or use webhook.
    print("[Telegram] Waiting for user decision (simulated as 'hold')...")
    time.sleep(2)
    return "hold"  # Placeholder: always 'hold'

def check_telegram_commands():
    """Poll Telegram for commands; handle /status, /pause, /resume, /sellnow, /update, /log, /indicators. Returns 'sellnow' or None."""
    global PAUSED, last_update_id
    global client, base_asset, entry_price, quote_asset

    print("[Telegram] Polling for commands...")

    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return None
    url = f"https://api.telegram.org/bot{token}/getUpdates"

    if last_update_id is None:
        print("[Telegram Debug] Skipping update_id filtering to process all messages.")
        last_update_id = 0
    params = {"timeout": 60}
    if last_update_id:
        params["offset"] = last_update_id + 1

    try:
        response = requests.get(url, params=params, timeout=60)
        updates = response.json().get("result", [])
        if os.environ.get("TELEGRAM_DEBUG"):
            print("[Telegram] Raw updates received:")
            print(json.dumps(updates, indent=2))
        if not updates:
            return None

        for update in updates:
            update_id = update["update_id"]
            last_update_id = update_id  # Track last processed

            message = update.get("message", {}).get("text", "").strip().lower()
            if message:
                print(f"[Telegram Command Received] {message}")
            callback_data = update.get("callback_query", {}).get("data", "").strip().lower()
            if callback_data:
                print(f"[Telegram Callback Received] {callback_data}")
            command = message or callback_data
            if command == "/status":
                if "base_asset" not in globals() or "quote_asset" not in globals() or "entry_price" not in globals():
                    send_telegram_message("⚠️ Cannot generate status report: trading variables not initialized.")
                    return None
                try:
                    quote_bal = float(binance_request_with_retries(client.get_asset_balance, asset=quote_asset)["free"])
                    base_bal = float(binance_request_with_retries(client.get_asset_balance, asset=base_asset)["free"])
                    ticker_price = float(client.get_symbol_ticker(symbol=asset)["price"])
                    unrealized_pnl = (ticker_price - entry_price) / entry_price * base_bal if entry_price and base_bal > 0 else 0.0
                    status = (
                        f"🤖 Status Report\n"
                        f"Paused: {PAUSED}\n"
                        f"Open Position: {base_bal:.4f} {base_asset}\n"
                        f"{quote_asset} Balance: {quote_bal:.2f} {quote_asset}\n"
                        f"Unrealized PnL: {unrealized_pnl:.2f} {quote_asset}"
                    )
                except Exception as e:
                    status = f"⚠️ Status check failed: {e}"
                send_telegram_message(status)
            elif command == "/pause":
                PAUSED = True
                send_telegram_message("⏸️ Bot paused.")
            elif command == "/resume":
                PAUSED = False
                send_telegram_message("▶️ Bot resumed.")
            elif command == "/sellnow":
                return "sellnow"
            elif command == "/update":
                try:
                    repo_dir = os.path.dirname(os.path.abspath(__file__))
                    if not os.path.isdir(os.path.join(repo_dir, ".git")):
                        send_telegram_message("❌ Update failed: not a Git repository.")
                        return
                    current_dir = os.getcwd()
                    if current_dir != repo_dir:
                        print(f"[Update] Changing working directory from {current_dir} to {repo_dir}")
                    output = subprocess.check_output(["git", "pull"], stderr=subprocess.STDOUT, text=True, cwd=repo_dir)
                except Exception as e:
                    output = f"❌ Git pull failed: {e}"
                    send_telegram_message(f"📥 Git Pull Output:\n{output}")
                    return
                send_telegram_message(f"📥 Git Pull Output:\n{output}")
                try:
                    subprocess.Popen(
                        ["nohup", "bash", "-c", f"sleep 2 && sudo systemctl restart {SYSTEMD_SERVICE_NAME} &"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL
                    )
                    send_telegram_message("✅ Service restarted successfully.")
                except Exception as restart_err:
                    send_telegram_message(f"⚠️ Failed to restart service: {restart_err}")
                return
            elif command == "/log":
                try:
                    log_output = subprocess.check_output(
                        ["journalctl", "-u", f"{SYSTEMD_SERVICE_NAME}.service", "-n", "20", "--no-pager"],
                        stderr=subprocess.STDOUT
                    ).decode("utf-8")
                    send_telegram_message("📝 Last 20 log lines:\n" + log_output[-4000:])
                except Exception as e:
                    send_telegram_message(f"⚠️ Failed to retrieve logs: {e}")
            elif command == "/indicators":
                try:
                    klines = binance_request_with_retries(client.get_klines, symbol=asset, interval=interval.lower(), limit=50)
                    latest_kline = klines[0]
                    df = pd.DataFrame([latest_kline], columns=BINANCE_KLINE_COLUMNS)
                    df["timestamp"] = pd.to_datetime(df["close_time"], unit="ms")
                    for col in ["open", "high", "low", "close", "volume"]:
                        df[col] = df[col].astype(float)
                    compute_indicators(df)
                    row = df.iloc[0]
                    msg = (
                        f"📈 Indicators\n"
                        f"RSI: {row['rsi']:.2f}\n"
                        f"BB Upper: {row['bb_upper']:.2f}\n"
                        f"BB Lower: {row['bb_lower']:.2f}\n"
                        f"EMA 50: {row['ema_50']:.2f}\n"
                        f"EMA 200: {row['ema_200']:.2f}"
                    )
                    send_telegram_message(msg)
                except Exception as e:
                    send_telegram_message(f"⚠️ Failed to fetch indicators: {e}")
    except Exception as e:
        print(f"[Telegram Command Error] {e}")
    return None


# === TELEGRAM COMMAND INTERFACE ===
def send_telegram_command_interface():
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    keyboard = {
        "inline_keyboard": [
            [{"text": "📊 Status", "callback_data": "/status"}],
            [{"text": "📈 Indicators", "callback_data": "/indicators"}],
            [{"text": "📄 Logs", "callback_data": "/log"}],
            [{"text": "🔄 Update Bot", "callback_data": "/update"}],
            [{"text": "⏸️ Pause", "callback_data": "/pause"},
             {"text": "▶️ Resume", "callback_data": "/resume"}],
            [{"text": "🔴 Sell Now", "callback_data": "/sellnow"}]
        ]
    }
    data = {
        "chat_id": chat_id,
        "text": "📟 Trading Bot Console",
        "reply_markup": json.dumps(keyboard)
    }
    try:
        requests.post(url, data=data, timeout=10)
    except Exception as e:
        print(f"[Telegram Interface Error] {e}")

# === DATA LOADER ============================================================

def load_data(asset: str, interval: str, start: str, end: str) -> pd.DataFrame:
    """Load OHLCV CSV from ./data/ for the given asset/interval and date range. Optionally joins BTC regime from btcusdc CSV. Returns DataFrame indexed by timestamp."""
    path = f"./data/historical_{asset.lower()}_{interval}.csv"
    btc_path = f"./data/btcusdc_{interval}.csv"
    if not os.path.exists(path):
        sys.exit(f"❌ Missing file: {path}")
    df = pd.read_csv(path, parse_dates=["timestamp"])
    df.columns = [col.lower() for col in df.columns]
    df = df[(df["timestamp"] >= start) & (df["timestamp"] <= end)].copy()
    df.set_index("timestamp", inplace=True)
    df.sort_index(inplace=True)
    if os.path.exists(btc_path):
        btc = pd.read_csv(btc_path, parse_dates=["timestamp"])
        btc = btc[["timestamp", "close"]].rename(columns={"close": "btc_close"}).set_index("timestamp")
        btc["btc_ma200"] = btc["btc_close"].rolling(200).mean()
        btc["regime"] = (btc["btc_close"] > btc["btc_ma200"]).astype(int)
        df = df.join(btc[["btc_close", "btc_ma200", "regime"]], how="left")
        df["regime"].fillna(method="ffill", inplace=True)
    else:
        df["regime"] = 1  # Assume bullish regime if no BTC data
    return df


def load_signal_1h(asset, start, end):
    """Load 1h OHLCV data and return momentum strategy signal series for backtest confirmation."""
    path = f"./data/historical_{asset.lower()}_1h.csv"
    if not os.path.exists(path):
        return None
    df_1h = pd.read_csv(path, parse_dates=["timestamp"])
    df_1h.columns = [col.lower() for col in df_1h.columns]
    df_1h = df_1h[(df_1h["timestamp"] >= start) & (df_1h["timestamp"] <= end)].copy()
    df_1h.set_index("timestamp", inplace=True)
    compute_indicators(df_1h)
    df_1h["signal_1h"] = momentum_strategy(df_1h)
    return df_1h["signal_1h"]

# === FEATURE ENGINEERING =====================================================

def compute_indicators(df: pd.DataFrame) -> None:
    """Add RSI, Bollinger Bands, ATR, EMAs, and volume average to df in-place."""
    df["rsi"] = compute_rsi(df["close"], 14)
    df["ma"] = df["close"].rolling(20).mean()
    df["std"] = df["close"].rolling(20).std()
    df["bb_upper"] = df["ma"] + 2 * df["std"]
    df["bb_lower"] = df["ma"] - 2 * df["std"]
    df["hl"] = df["high"] - df["low"]
    df["hc"] = abs(df["high"] - df["close"].shift())
    df["lc"] = abs(df["low"] - df["close"].shift())
    df["tr"] = df[["hl", "hc", "lc"]].max(axis=1)
    df["atr"] = df["tr"].rolling(14).mean()
    df["ema_200"] = df["close"].ewm(span=200, adjust=False).mean()
    df["ema_200_slope"] = df["ema_200"].diff()
    df["ema_50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema_50_slope"] = df["ema_50"].diff()
    # Add rolling average volume
    df["volume_avg20"] = df["volume"].rolling(20).mean()

def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)

    avg_gain = gain.rolling(window=period, min_periods=period).mean()
    avg_loss = loss.rolling(window=period, min_periods=period).mean()

    rs = avg_gain / (avg_loss + 1e-10)
    rsi = 100 - (100 / (1 + rs))
    return rsi

# === STRATEGY ================================================================

def bb_rsi_strategy(df: pd.DataFrame) -> pd.Series:
    """Long when RSI < 30, below lower BB and EMA50, hammer candle, momentum confirm; exit when RSI > 65."""
    signal = pd.Series(0, index=df.index)
    # Hammer candle detection
    is_hammer = ((df["high"] - df["low"]) > 3 * (df["open"] - df["close"]).abs()) & \
                ((df["close"] - df["low"]) / (df["high"] - df["low"]) > 0.6)
    long_entry = (df["rsi"] < 30) & (df["close"] < df["bb_lower"]) & (df["close"] < df["ema_50"]) & is_hammer
    # Momentum confirmation: short-term upward move before entry
    momentum_confirm = df["close"].pct_change().rolling(3).mean() > 0
    long_entry = long_entry & momentum_confirm
    long_exit = df["rsi"] > 65
    signal[long_entry] = 1
    signal[long_exit] = 0
    return signal.ffill().fillna(0)


def momentum_strategy(df: pd.DataFrame) -> pd.Series:
    """Long when above upper BB, RSI > 55, EMA alignment and slope, volume spike; exit when RSI < 45."""
    signal = pd.Series(0, index=df.index)
    # Volume spike filter directly in long_entry condition
    long_entry = (
        (df["close"] > df["bb_upper"]) &
        (df["rsi"] > 55) &
        (df["close"] > df["ema_50"]) &
        (df["ema_50"] > df["ema_200"]) &
        (df["ema_50_slope"] > 0) &
        (df["volume"] > 1.5 * df["volume_avg20"])
    )
    # Momentum confirmation: short-term upward move before entry
    momentum_confirm = df["close"].pct_change().rolling(3).mean() > 0
    long_entry = long_entry & momentum_confirm
    long_exit = df["rsi"] < 45
    signal[long_entry] = 1
    signal[long_exit] = 0
    return signal.ffill().fillna(0)

def rsi_reversal_strategy(df: pd.DataFrame) -> pd.Series:
    """Short when RSI > 70; exit when RSI < 30 (bear-regime reference strategy)."""
    signal = pd.Series(0, index=df.index)
    short_entry = df["rsi"] > 70
    short_exit = df["rsi"] < 30
    signal[short_entry] = -1
    signal[short_exit] = 0
    return signal.ffill().fillna(0)

# === DIP BUY STRATEGY =======================================================

def dip_buy_strategy(df: pd.DataFrame) -> pd.Series:
    """Long on RSI oversold, below lower BB, below EMA50, hammer, volume spike; exit on RSI > 65 or above upper BB."""
    signal = pd.Series(0, index=df.index)
    # Entry Conditions
    rsi_oversold = df["rsi"] < 30
    bb_breakdown = df["close"] < df["bb_lower"]
    below_ema50 = df["close"] < df["ema_50"]
    hammer_like = ((df["high"] - df["low"]) > 3 * (df["open"] - df["close"]).abs()) & \
                  ((df["close"] - df["low"]) / (df["high"] - df["low"] + 1e-9) > 0.6)
    volume_spike = df["volume"] > 1.5 * df["volume_avg20"]

    entry = rsi_oversold & bb_breakdown & below_ema50 & hammer_like & volume_spike
    signal[entry] = 1

    # Exit when RSI recovers above 65 or price rises above upper Bollinger Band
    exit = (df["rsi"] > 65) | (df["close"] > df["bb_upper"])
    signal[exit] = 0

    return signal.ffill().fillna(0)

# === BACKTEST ENGINE =========================================================

def backtest(df: pd.DataFrame,
             signal_fn,
             equity: float = 1_000.0,
             fee: float = 0.001,
             slippage_bp: int = 2,
             signal_1h=None,
             verbose: bool = False) -> dict:
    """Run backtest with the given signal function. Returns dict with return_pct, final_balance, trades, sharpe, max_drawdown, buy_hold_return."""
    df = df.copy()
    compute_indicators(df)
    # Use the provided signal function as the signal generator
    df["signal"] = signal_fn(df)

    # Always-in-market mode: stay long whenever bull regime (can be toggled via backtest.mode in future).
    bull_regime = df["regime"] == 1
    always_in_market = True
    if always_in_market:
        in_position = False
        for i in range(len(df)):
            if not bull_regime.iloc[i]:
                continue
            if not in_position:
                df.iloc[i, df.columns.get_loc("signal")] = 1
                in_position = True
            elif df.iloc[i]["signal"] == 0:
                df.iloc[i, df.columns.get_loc("signal")] = 1

    # The following lines are left for reference but not used for signal assignment:
    # df["signal_bb"] = bb_rsi_strategy(df)
    # df["signal_mom"] = momentum_strategy(df)
    # df["signal"] = np.where(df["regime"] == 0, df["signal_bb"], df["signal_mom"])

    if signal_1h is not None:
        df["signal_1h"] = signal_1h.reindex(df.index, method="ffill")
        # Use a 4-hour rolling window to allow recent 1h signals to count as confirmation
        signal_1h_buffer = df["signal_1h"].rolling("4h").max().fillna(0)
        # Allow signal persistence for 3 candles after confirmation
        confirmed_signal = (df["signal"] == 1) & (signal_1h_buffer == 1)
        signal_persisted = confirmed_signal.rolling(window=3, min_periods=1).max()
        df["signal"] = np.where(signal_persisted == 1, 1, 0)
        if verbose:
            print("\n[DEBUG] 1h Signal Summary:")
            print("Total 1h signals:", signal_1h.sum())
            print("Signal 1h head:")
            print(signal_1h.head())
            print("Merged signal head:")
            print(df[["signal", "signal_1h"]].head())
            print("Confirmed 15m signals with 4h 1h-signal buffer:", ((df["signal"] == 1)).sum())

    if verbose:
        print("\nSignal distribution:")
        print(df["signal"].value_counts())
        print("\nATR stats:")
        print(df["atr"].describe())
        print("\nBTC Regime breakdown:")
        print(df["regime"].value_counts())

    cash, pos = equity, 0.0
    entry_price = 0.0
    trade_log = []
    peak_price = 0.0
    trough_price = float('inf')
    entry_regime = None
    entry_times = {}
    partial_exit_1 = False
    partial_exit_2 = False
    for ts, row in df.iterrows():
        price = row["close"] * (1 + slippage_bp / 10_000)
        signal = row["signal"]
        risk_per_trade = equity * 0.02
        regime = row.get("regime", 1)
        # === LONG POSITION LOGIC ===
        if pos > 0:
            min_hold_time = pd.Timedelta("1h")
            if ts - entry_times.get("pos", ts) < min_hold_time:
                continue
            # Track peak price for bull regime
            if regime == 1:
                peak_price = max(peak_price, price)
                tp1 = entry_price * 1.5
                tp2 = entry_price * 2.0
                # Partial exit 1: sell 50% position
                if price >= tp1 and not partial_exit_1:
                    sell_qty = pos * 0.5
                    cash += sell_qty * price * (1 - fee)
                    pos -= sell_qty
                    trade_log.append(sell_qty * (price - entry_price))
                    partial_exit_1 = True
                    print(f"[LONG PARTIAL EXIT 1] {ts} | Price: {price:.4f} | Qty: {sell_qty:.4f}")
                # Partial exit 2 or trailing stop: sell remaining
                gain = price / entry_price if entry_price > 0 else 0
                drop_pct = (peak_price - price) / peak_price if peak_price > 0 else 0
                exit_threshold = 0.08 if gain < 1.1 else 0.03  # looser stop for small gains, tighter for bigger ones
                # --- Time-based exit: if held > 3 days and gain < 2% ---
                hold_duration = ts - entry_times.get("pos", ts)
                if hold_duration > pd.Timedelta("3D") and gain < 1.02:
                    print(f"[LONG TIME EXIT] {ts} | Price: {price:.4f} | Entry: {entry_price:.4f} | Duration: {hold_duration}")
                    cash += pos * price * (1 - fee)
                    trade_log.append(pos * (price - entry_price))
                    pos = 0
                    peak_price = 0.0
                    entry_regime = None
                    entry_times["pos"] = None
                    partial_exit_1 = False
                    partial_exit_2 = False
                    continue
                if (price >= tp2 or drop_pct > exit_threshold) and pos > 0:
                    print(f"[LONG EXIT] {ts} | Price: {price:.4f} | Entry: {entry_price:.4f} | Reason: {'tp2/trailing stop'}")
                    cash += pos * price * (1 - fee)
                    trade_log.append(pos * (price - entry_price))
                    pos = 0
                    peak_price = 0.0
                    entry_regime = None
                    entry_times["pos"] = None
                    partial_exit_1 = False
                    partial_exit_2 = False
                    continue
            # Exit only if BOTH signal is off for last 3 candles and price is below trailing stop
            trailing_stop = entry_price - row["atr"] if row["atr"] > 0 else 0
            recent_signals = df["signal"].shift(1).loc[:ts].tail(3)
            signal_off_recently = (recent_signals.sum() == 0)
            if signal_off_recently and row["close"] < trailing_stop:
                print(f"[LONG EXIT] {ts} | Price: {price:.4f} | Entry: {entry_price:.4f} | Reason: trailing stop and signal off (3-candle confirm)")
                cash += pos * price * (1 - fee)
                trade_log.append(pos * (price - entry_price))
                pos = 0
                peak_price = 0.0
                entry_regime = None
                entry_times["pos"] = None
                partial_exit_1 = False
                partial_exit_2 = False
        # === LONG ENTRY ===
        elif pos == 0:
            atr = row.get("atr", 0)
            if atr > 0:
                stop_distance = atr
                qty = risk_per_trade / stop_distance
                cost = qty * price * (1 + fee)
            else:
                qty = 0
                cost = 0
            if cost <= cash and qty > 0 and signal == 1:
                cash -= cost
                pos = qty
                entry_price = price
                print(f"[LONG ENTRY] {ts} | Price: {price:.4f} | Regime: {regime} | Qty: {qty:.4f}")
                peak_price = price
                entry_regime = regime
                entry_times["pos"] = ts
                partial_exit_1 = False
                partial_exit_2 = False
        # === SHORT ENTRY ===
        elif pos == 0 and signal == -1 and regime == 0:
            qty = risk_per_trade / row["atr"] if row["atr"] > 0 else 0
            proceeds = qty * price * (1 - fee)
            pos = -qty
            cash += proceeds
            trough_price = price
            entry_price = price
            print(f"[SHORT ENTRY] {ts} | Price: {price:.4f} | Regime: {regime} | Qty: {qty:.4f}")
            entry_regime = regime
            entry_times["pos"] = ts
        # === SHORT POSITION LOGIC ===
        elif pos < 0:
            min_hold_time = pd.Timedelta("1h")
            if ts - entry_times.get("pos", ts) < min_hold_time:
                continue
            if regime == 0:
                trough_price = min(trough_price, price)
                gain = entry_price / price if price > 0 else 0
                rise_pct = (price - trough_price) / trough_price if trough_price > 0 else 0
                capital_at_risk = abs(pos) * price
                exit_threshold = 0.05 if capital_at_risk < 10_000 else 0.03
                if gain >= 1.5 or rise_pct > exit_threshold:
                    print(f"[SHORT EXIT] {ts} | Price: {price:.4f} | Entry: {entry_price:.4f} | Reason: {'gain/rise'}")
                    cost = abs(pos) * price * (1 + fee)
                    cash -= cost
                    trade_log.append(entry_price - price)
                    pos = 0
                    entry_regime = None
                    trough_price = float('inf')
                    entry_times["pos"] = None
                    continue
            # Exit if signal says so (for non-capital-aware regime or trailing stop)
            if signal == 0:
                print(f"[SHORT EXIT] {ts} | Price: {price:.4f} | Entry: {entry_price:.4f} | Reason: {'signal'}")
                cost = abs(pos) * price * (1 + fee)
                cash -= cost
                trade_log.append(entry_price - price)
                pos = 0
                entry_regime = None
                trough_price = float('inf')
                entry_times["pos"] = None

    final_equity = cash + pos * df["close"].iloc[-1]
    df["equity_curve"] = final_equity
    df["equity_curve"] = df["equity_curve"].ffill()
    df["daily_returns"] = df["equity_curve"].pct_change().fillna(0)
    sharpe = calculate_sharpe(df["daily_returns"])
    max_dd = calculate_max_drawdown(df["equity_curve"])
    returns = (final_equity / equity - 1) * 100

    buy_hold_final = equity * (df["close"].iloc[-1] / df["close"].iloc[0])
    buy_hold_return = round((buy_hold_final / equity - 1) * 100, 2)

    return {
        "return_pct": round(returns, 2),
        "final_balance": round(final_equity, 2),
        "trades": len(trade_log),
        "sharpe": sharpe,
        "max_drawdown": max_dd,
        "buy_hold_return": buy_hold_return,
        "buy_hold_final": round(buy_hold_final, 2)
    }

def calculate_sharpe(daily_returns: pd.Series) -> float:
    if daily_returns.std() == 0:
        return 0.0
    return round((daily_returns.mean() / daily_returns.std()) * np.sqrt(365), 2)

def calculate_max_drawdown(equity_curve: pd.Series) -> float:
    peak = equity_curve.cummax()
    dd = (equity_curve - peak) / peak
    return round(dd.min() * 100, 2)

# === CLI =====================================================================

def parse_cli():
    """Parse command line: asset, interval, start, end, equity, live, verbose."""
    p = argparse.ArgumentParser(description="Run Bollinger+RSI backtest")
    p.add_argument("--asset", default="SOLUSDC")
    p.add_argument("--interval", default="1h")
    p.add_argument("--start", default="2024-01-01")
    p.add_argument("--end", default="2024-06-01")
    p.add_argument("--equity", type=float, default=1_000.0)
    p.add_argument("--live", action="store_true", help="Enable live trading mode")
    p.add_argument("--verbose", action="store_true", help="Print backtest debug (signal distribution, ATR, regime, 1h signal)")
    return p.parse_args()

def run_simple_hold_strategy(df: pd.DataFrame, equity: float = 1000.0, fee: float = 0.001):
    df = df.copy()
    compute_indicators(df)
    entry_price = df["close"].iloc[0]
    peak_price = entry_price
    cash = 0.0
    pos = equity / entry_price  # buy and hold
    for ts, row in df.iterrows():
        price = row["close"]
        peak_price = max(peak_price, price)
        drop_pct = (peak_price - price) / peak_price if peak_price > 0 else 0
        if drop_pct > 0.10:
            # Sell everything
            cash = pos * price * (1 - fee)
            print(f"[SIMPLE EXIT] {ts} | Price: {price:.4f} | Drop: {drop_pct:.2%}")
            break
    else:
        # Exit at end if not already sold
        cash = pos * df["close"].iloc[-1] * (1 - fee)
        print(f"[SIMPLE EXIT @ END] | Price: {df['close'].iloc[-1]:.4f}")

    final_balance = round(cash, 2)
    return_pct = round((final_balance / equity - 1) * 100, 2)
    print(f"\n=== Simple Hold Summary ===\nreturn_pct: {return_pct}%\nfinal_balance: {final_balance}")


def main():
    """Entrypoint: run backtest or live trading loop."""
    print(f"[BOOT] Entering main() at {time.strftime('%Y-%m-%d %H:%M:%S')}")
    # Add these global declarations at the start of main()
    global last_summary_time

    last_summary_time = 0  # Also initialize this one for consistency
    
    args = parse_cli()
    args.interval = args.interval.lower()
    live_mode = args.live
    print("[BOOT] Loading historical data...")
    df = load_data(args.asset, args.interval, args.start, args.end)
    print(f"[BOOT] Historical data loaded at {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("[BOOT] Loading 1h signal data...")
    signal_1h = load_signal_1h(args.asset, args.start, args.end)
    print(f"[BOOT] 1h signal data loaded at {time.strftime('%Y-%m-%d %H:%M:%S')}")

    if not live_mode:
        print("\n=== Running Simple Hold Strategy ===")
        run_simple_hold_strategy(df, equity=args.equity)
        print("\n=== Finished Simple Hold Strategy ===\n")
        # backtest.mode = "always_in_market"
        result = backtest(df, bb_rsi_strategy, equity=args.equity, signal_1h=signal_1h, verbose=args.verbose)
        print("\n=== Backtest Summary ===")
        for k, v in result.items():
            print(f"{k:15} {v}")
        return

    # === LIVE MODE ===
    print(f"[BOOT] Preparing to enable live trading at {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("\n=== LIVE TRADING MODE ENABLED ===")
    # Load Binance credentials from environment
    api_key = os.environ.get("BINANCE_API_KEY")
    api_secret = os.environ.get("BINANCE_API_SECRET")
    if not api_key or not api_secret:
        print("❌ Binance API credentials not set in environment.")
        sys.exit(1)
    try:
        global client
        client = Client(api_key, api_secret)
        # Test connection
        client.ping()
        print("✅ Connected to Binance API.")
    except Exception as e:
        print(f"❌ Binance connection error: {e}")
        sys.exit(1)
    # Telegram bot check
    if not os.environ.get("TELEGRAM_TOKEN") or not os.environ.get("TELEGRAM_CHAT_ID"):
        print("⚠️  Telegram credentials not set. Alerts will not be sent.")
    else:
        send_telegram_command_interface()

    global asset, interval
    asset = args.asset
    interval = args.interval
    base_asset = asset[:-4] if asset.endswith("USDC") else asset
    quote_asset = QUOTE_ASSET
    trade_qty = 0.0
    # === State recovery: load local state or check Binance ===
    state_path = f"state_{asset}.json"
    position = None
    entry_price = None
    if os.path.exists(state_path):
        with open(state_path, "r") as f:
            saved_state = json.load(f)
            position = saved_state.get("position")
            entry_price = saved_state.get("entry_price")
            print(f"[RECOVERY] Loaded saved state: position={position}, entry_price={entry_price}")
    else:
        position = None
        entry_price = None
    # Check Binance for live open position if no local state
    if position is None:
        try:
            base_bal = float(binance_request_with_retries(client.get_asset_balance, asset=base_asset)["free"])
            if base_bal > 0.01:
                position = base_bal
                print(f"[RECOVERY] Found open position on Binance: {position} {base_asset}")
        except Exception as e:
            print(f"[Binance] Error checking open position: {e}")
    last_summary_time = 0
    unrealized_gain = 0
    print(f"Starting live trading for {asset} {interval}")
    while True:
        try:
            # === CHECK TELEGRAM COMMANDS ===
            cmd = check_telegram_commands()
            if cmd == "sellnow" and position:
                try:
                    order = client.order_market_sell(symbol=asset, quantity=position)
                    send_telegram_message(f"🔴 Sold {position} {base_asset} at {price:.2f} (manual command)")
                    print(f"[LIVE SELL] Sold {position} {base_asset} at {price:.2f} (manual command)")
                    position = None
                    entry_price = None
                    # Delete state file after sell
                    if os.path.exists(state_path):
                        os.remove(state_path)
                except BinanceAPIException as e:
                    print(f"[Binance] Sell failed: {e}")
                continue
            if PAUSED:
                print("[INFO] Bot is paused. Skipping trading logic.")
                time.sleep(60)
                continue
            # Fetch latest candles (e.g. 100 latest)
            klines = binance_request_with_retries(client.get_klines, symbol=asset, interval=interval.lower(), limit=100)
            if len(klines) < 50:
                print("[WARN] Not enough candles returned from Binance to compute indicators. Skipping cycle.")
                time.sleep(60)
                continue
            df_live = pd.DataFrame(klines, columns=BINANCE_KLINE_COLUMNS)
            df_live["timestamp"] = pd.to_datetime(df_live["close_time"], unit="ms")
            for col in ["open", "high", "low", "close", "volume"]:
                df_live[col] = df_live[col].astype(float)
            df_live.set_index("timestamp", inplace=True)
            compute_indicators(df_live)
            # Use BB+RSI strategy for live
            df_live["signal"] = bb_rsi_strategy(df_live)
            latest = df_live.iloc[-1]
            signal = int(latest["signal"])
            price = latest["close"]
            # Check position
            if position is None and signal == 1:
                # BUY
                balance = None
                try:
                    balance = float(binance_request_with_retries(client.get_asset_balance, asset=quote_asset)["free"])
                except Exception as e:
                    print(f"[Binance] Balance fetch error: {e}")
                qty = round((balance * 0.95) / price, 4) if balance else 0
                if qty > 0:
                    try:
                        order = binance_request_with_retries(client.order_market_buy, symbol=asset, quantity=qty)
                        entry_price = price
                        position = qty
                        send_telegram_message(f"🟢 Bought {qty} {base_asset} at {price:.2f}")
                        print(f"[LIVE BUY] Bought {qty} {base_asset} at {price:.2f}")
                        # Save state after buy
                        with open(state_path, "w") as f:
                            json.dump({"position": position, "entry_price": entry_price}, f)
                    except BinanceAPIException as e:
                        print(f"[Binance] Buy failed: {e}")
            elif position and signal == 0:
                # SELL
                try:
                    order = binance_request_with_retries(client.order_market_sell, symbol=asset, quantity=position)
                    send_telegram_message(f"🔴 Sold {position} {base_asset} at {price:.2f}")
                    print(f"[LIVE SELL] Sold {position} {base_asset} at {price:.2f}")
                    position = None
                    entry_price = None
                    # Delete state file after sell
                    if os.path.exists(state_path):
                        os.remove(state_path)
                except BinanceAPIException as e:
                    print(f"[Binance] Sell failed: {e}")
            # Price spike detection
            if position and entry_price:
                unrealized_gain = (price - entry_price) / entry_price
                if unrealized_gain > 0.5:
                    decision = ask_telegram_decision(
                        f"🚨 {base_asset} price up {unrealized_gain:.1%} since entry! Sell or hold?")
                    if decision.lower() == "sell":
                        try:
                            order = binance_request_with_retries(client.order_market_sell, symbol=asset, quantity=position)
                            send_telegram_message(f"🔴 Sold {position} {base_asset} at {price:.2f} (user decision)")
                            print(f"[LIVE SELL] Sold {position} {base_asset} at {price:.2f} (user decision)")
                            position = None
                            entry_price = None
                            # Delete state file after sell
                            if os.path.exists(state_path):
                                os.remove(state_path)
                        except BinanceAPIException as e:
                            print(f"[Binance] Sell failed: {e}")

            now = int(time.time())
            # Daily summary
            if now - last_summary_time > 60 * 60 * 24:  # Once per day
                try:
                    bal = binance_request_with_retries(client.get_asset_balance, asset=quote_asset)
                    base_bal = binance_request_with_retries(client.get_asset_balance, asset=base_asset)

                    summary = f"Daily summary: {base_asset}: {base_bal['free']} | {quote_asset}: {bal['free']}"
                    send_telegram_message(summary)
                except Exception as e:
                    print(f"[Binance] Daily summary error: {e}")
                last_summary_time = now
            time.sleep(60)  # Sleep 1 min between cycles
        except Exception as e:
            print(f"[LIVE LOOP ERROR] {e}")
            try:
                send_telegram_message(f"⚠️ Live loop error: {e}")
            except Exception as telegram_err:
                print(f"[Telegram Error Suppressed] {telegram_err}")
            time.sleep(30)

if __name__ == "__main__":
    main()