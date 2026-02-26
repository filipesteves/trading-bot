"""Fetch Binance futures funding rate history for a symbol and date range; save to CSV."""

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

def fetch_funding_data(symbol, start_str, end_str, output_path):
    print(f"Fetching funding rate data for {symbol}...")
    start_ts = int(pd.to_datetime(start_str).timestamp() * 1000)
    end_ts = int(pd.to_datetime(end_str).timestamp() * 1000)
    all_data = []

    while start_ts < end_ts:
        try:
            rates = client.futures_funding_rate(
                symbol=symbol,
                startTime=start_ts,
                endTime=end_ts,
                limit=1000
            )
            if not rates:
                break
            for r in rates:
                all_data.append({
                    "timestamp": pd.to_datetime(int(r["fundingTime"]), unit='ms'),
                    "fundingRate": float(r["fundingRate"])
                })
            # Advance to the next window
            start_ts = int(rates[-1]["fundingTime"]) + 1
        except (BinanceAPIException, BinanceRequestException) as e:
            print(f"Error: {e}")
            break

    df = pd.DataFrame(all_data)
    df.sort_values("timestamp", inplace=True)
    df.set_index("timestamp", inplace=True)
    df = df.resample("15T").ffill().reset_index()
    df.to_csv(output_path, index=False)
    print(f"Saved {len(df)} rows to {output_path}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="SOLUSDC", help="Futures symbol (e.g., SOLUSDC)")
    parser.add_argument("--start", required=True, help="Start date (e.g., 2024-01-01)")
    parser.add_argument("--end", required=True, help="End date (e.g., 2024-06-01)")
    parser.add_argument("--output", help="Output CSV file (optional, default: funding_<symbol>.csv)")
    args = parser.parse_args()

    if not args.output:
        args.output = f"./data/funding_{args.symbol.upper()}.csv"

    fetch_funding_data(args.symbol.upper(), args.start, args.end, args.output)