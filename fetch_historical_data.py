"""
Fetch historical OHLCV klines from Binance for any symbol and interval, and save to CSV.
Use --output ./data so that bot.py backtests can find the files (e.g. historical_SOLUSDC_1h.csv).
"""

import os
import argparse
import pandas as pd
from datetime import datetime
from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException

# === SETUP ===
API_KEY = os.getenv("BINANCE_API_KEY")
API_SECRET = os.getenv("BINANCE_API_SECRET")

client = Client(API_KEY, API_SECRET)

# === VALID BINANCE INTERVALS ===
VALID_INTERVALS = {
    '1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h',
    '12h', '1d', '3d', '1w', '1M'
}

# === FETCH FUNCTION ===
def fetch_and_save(symbol, interval, start_str, end_str, output_folder):
    try:
        print(f"Fetching historical data for {symbol} at interval {interval} from {start_str} to {end_str or 'now'}...")
        klines = client.get_historical_klines(symbol, interval, start_str, end_str)

        if not klines:
            print(f"⚠️ No data returned for {symbol} at {interval}.")
            return

        df = pd.DataFrame(klines, columns=[
            "timestamp", "open", "high", "low", "close", "volume",
            "close_time", "quote_asset_volume", "number_of_trades",
            "taker_buy_base_volume", "taker_buy_quote_volume", "ignore"
        ])

        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df["open"] = df["open"].astype(float)
        df["high"] = df["high"].astype(float)
        df["low"] = df["low"].astype(float)
        df["close"] = df["close"].astype(float)
        df["volume"] = df["volume"].astype(float)

        df = df[["timestamp", "open", "high", "low", "close", "volume"]]

        filename = f"historical_{symbol}_{interval}.csv"
        output_path = os.path.join(output_folder, filename)
        df.to_csv(output_path, index=False)
        print(f"✅ Historical data saved to {output_path}")

    except (BinanceAPIException, BinanceRequestException) as e:
        print(f"❌ Binance API error while fetching {interval}: {e}")
    except Exception as e:
        print(f"❌ Error processing data for interval {interval}: {e}")

# === MAIN ===
def main():
    parser = argparse.ArgumentParser(description="Fetch historical SOL/USDC data from Binance")
    parser.add_argument('--symbol', required=True, help='Trading pair symbol (e.g. SOLUSDC)')
    parser.add_argument('--intervals', nargs='+', default=['1h'], help='List of intervals (e.g. 15m 1h 4h)')
    parser.add_argument('--start', default='1 Jan, 2024', help='Start date for historical data')
    parser.add_argument('--end', default=None, help='Optional end date for historical data')
    parser.add_argument('--output', default='./raw', help='Output folder for CSV files')
    args = parser.parse_args()

    for interval in args.intervals:
        if interval not in VALID_INTERVALS:
            print(f"❌ Skipping invalid interval: {interval}")
            continue
        fetch_and_save(args.symbol, interval, args.start, args.end, args.output)

if __name__ == '__main__':
    main()
