# SRP AI Strategy 01 — EMA Crossover

Independent Python + DhanHQ rule-based trading application for **NSE cash equities**. The strategy is long-only: it buys when EMA 9 crosses above EMA 21 on a completed candle and the close is above EMA 50. It does not short, and it does not trade options, futures, or crypto.

This README is the operating guide. It also contains a complete copy of the strategy prompt and the master common prompt used to build the application.

**Do not commit `.env`.** Copy `env.example` to `.env` and keep real credentials only in `.env`. `.gitignore` excludes `.env`. Never paste real access tokens into chat, logs, or documentation.

Backtest, paper, and live results are **not claimed** here. Those checks are reported only after they are actually run.

Run this application locally or on an AWS Lightsail VM. Dhan Cloud can host custom Python strategies, but this `.env` application cannot be deployed there unchanged; see the Dhan Cloud section below.

---

## A. Project overview

| Item | Value |
|---|---|
| Strategy | EMA 9/21 crossover with EMA 50 trend filter |
| Market | NSE equity stocks only |
| Style | Intraday, long-only, rule-based |
| Default timeframe | 5-minute completed candles |
| Modes | `BACKTEST`, `PAPER` (default), `LIVE` (explicitly confirmed) |
| Broker | DhanHQ |
| Runtime | Python 3.10+, single process, intended for a small Linux VM |

The same signal, stop, target, trailing, and risk rules are used in all three modes. `BACKTEST` and `PAPER` never call broker order-placement, modification, or cancellation methods.

---

## B. Complete prompts

The complete strategy-specific prompt and the complete master common prompt are copied at the end of this file.

---

## C. Strategy explanation

### Indicators

**EMA (Exponential Moving Average)** weights recent closes more heavily than older closes.

```
multiplier = 2 / (period + 1)
EMA_t = (Close_t - EMA_{t-1}) * multiplier + EMA_{t-1}
```

The first EMA value is seeded with the simple average of the first `period` closes. Defaults: EMA 9, EMA 21, EMA 50.

**ATR (Average True Range)** measures typical candle range, including gaps.

```
TR_t = max(High_t - Low_t, abs(High_t - Close_{t-1}), abs(Low_t - Close_{t-1}))
ATR uses Wilder smoothing with default period 14.
```

Indicators are calculated only on **completed** candles. A 5-minute candle that starts at 10:15 IST is complete at 10:20 IST.

### Entry

A long entry is allowed only when all of the following are true:

1. The candle is complete.
2. EMA 9 crosses from at-or-below EMA 21 to above EMA 21 on that completed candle.
3. The completed candle close is above EMA 50.
4. Risk, session, cash, duplicate-entry, and data-freshness checks pass.

```
cross_up = (EMA9_prev <= EMA21_prev) and (EMA9_now > EMA21_now)
entry = cross_up and (Close > EMA50)
```

No short entries are generated.

### Stop, target, and trailing

Initial stop and target are computed from the actual fill price and the ATR of the signal candle:

```
Stop = Entry - (ATR_STOP_MULTIPLIER * ATR)
R    = Entry - Stop
Target = Entry + (TARGET_R_MULTIPLE * R)
```

Defaults: stop = 1.5 × ATR, target = 2R.

Trailing is optional and enabled by default. After price reaches `+1R`:

```
activation = Entry + (TRAILING_ACTIVATION_R * R)
if HighestHigh >= activation:
    trailed = HighestHigh - (ATR_STOP_MULTIPLIER * ATR)
    Stop = max(current Stop, trailed)
```

The stop is never widened.

### Other exits

A long position is closed on the first of:

- opposite EMA 9/21 cross on a completed candle
- stop-loss
- target
- `MAX_HOLDING_CANDLES` completed candles (default 12)
- mandatory end-of-day exit at 15:15 IST

If a backtest candle touches both stop and target, the stop is assumed to fill first.

### Position sizing

Risk percentages use **current equity**.

```
risk_budget = current_equity * RISK_PER_TRADE / 100
quantity = floor(risk_budget / (Entry - Stop))
```

Quantity is then reduced to a multiple of the verified lot size and capped by available cash, `MAX_ORDER_VALUE`, remaining `MAX_STRATEGY_EXPOSURE`, and `MAX_ORDER_QUANTITY`. A trade is rejected if the resulting quantity is below the minimum lot.

---

## D. Example trade (illustrative only)

This example is hypothetical. It is not a backtest result and not a live fill.

| Field | Value |
|---|---|
| Instrument | RELIANCE (illustrative) |
| Timeframe | 5-minute |
| Signal | EMA 9 crosses above EMA 21; close 100.40 > EMA 50 |
| ATR 14 | 2.00 |
| Entry | 100.00 |
| Stop | 100.00 - 1.5 × 2.00 = 97.00 |
| Target | 100.00 + 2 × 3.00 = 106.00 |
| Equity | 100,000 |
| Risk budget | 0.5% = 500 |
| Quantity | floor(500 / 3.00) = 166, then capped by cash and `MAX_ORDER_VALUE` |
| Exit | Target 106.00 |
| Gross P&L | (106.00 - 100.00) × 166 = 996.00 |
| Slippage assumption | 0.05% each side |
| Estimated charges | brokerage, STT on sell, exchange, SEBI, stamp duty on buy, GST |
| Net P&L | Gross P&L minus estimated charges and slippage |

Replace every number with actual fills, verified lot size, and current charge rates before using this as a planning figure.

---

## E. Function-by-function code explanation

All application code is in `main.py`.

| Area | Main symbols | Role |
|---|---|---|
| Configuration | `load_config`, `validate_config`, `configuration_summary` | Load `.env`, reject invalid values, print a credential-safe summary |
| Time and session | `now_ist`, `is_candle_complete`, `in_entry_window`, `past_eod_exit` | IST session rules, weekends, configured holidays, completed-candle checks |
| Indicators | `ema_series`, `atr_series`, `latest_indicators` | EMA/ATR on completed candles only |
| Signals | `long_entry_signal`, `long_exit_cross`, `update_trailing_stop` | Entry, opposite-cross exit, 1R ATR trail |
| Risk and costs | `position_size`, `reject_new_entry_reason`, `estimate_charges` | Sizing, daily/trade/position limits, estimated charges |
| Instruments | `download_index_constituents`, `load_security_master_rows`, `resolve_nse_equity`, `build_universe` | Official NIFTY lists plus verified Dhan security IDs |
| Broker | `DhanGateway` | Documented DhanHQ SDK calls; order methods refuse non-LIVE modes |
| Persistence | `save_state`, `load_state`, `acquire_pid_file`, `release_pid_file` | PAPER/LIVE recovery and a project-specific PID file used by `stop.py` |
| BACKTEST | `run_backtest` | Genuine Dhan history, next-bar entries, full performance report |
| PAPER/LIVE | `run_paper_or_live` | Live candles/quotes, simulated fills in PAPER, confirmed broker orders in LIVE |
| LIVE safety | `confirm_live_startup`, `reconcile_live_startup`, `wait_for_fill`, `place_protective_stop` | Terminal confirmation, restart reconciliation, timeout recovery, protective stops |
| Entry point | `main` | Validate, resolve instruments, dispatch the configured mode |

Execution flow:

1. Load and validate `.env`.
2. Print the configuration summary without tokens.
3. Resolve the universe from current Dhan instrument data.
4. Run `BACKTEST`, `PAPER`, or confirmed `LIVE`.
5. Persist runtime state for PAPER/LIVE and write reports under `RUNTIME_DIR`.

---

## F. Configuration reference

Every setting lives in `.env`. Defaults below match the delivered file.

### Mode and safety

| Variable | Default | Allowed / range | Meaning |
|---|---|---|---|
| `TRADING_MODE` | `PAPER` | `BACKTEST`, `PAPER`, `LIVE` | Execution mode. Never changed automatically. |
| `LIVE_TRADING_CONFIRMATION` | `NO` | `YES` required for LIVE | First LIVE lock. |
| `KILL_SWITCH` | `NO` | `YES`/`NO` | Blocks new entries. Open positions continue to be managed. |
| `KILL_SWITCH_FILE` | empty | filesystem path | If the file exists, new entries are blocked. |
| `VALIDATE_ONLY` | `NO` | `YES`/`NO` | Validate configuration and exit. `python main.py --validate` does the same. |

### Credentials

| Variable | Default | Meaning |
|---|---|---|
| `DHAN_CLIENT_ID` | placeholder | Dhan client ID. Required for BACKTEST, PAPER, and LIVE. |
| `DHAN_ACCESS_TOKEN` | placeholder | Dhan access token. Tokens expire after 24 hours and must be renewed by the user. |

### Instruments

| Variable | Default | Allowed / range | Meaning |
|---|---|---|---|
| `INSTRUMENT_TYPE` | `EQUITY` | `EQUITY` only | Cash equities. |
| `EXCHANGE_SEGMENT` | `NSE_EQ` | `NSE_EQ` only | NSE cash segment. |
| `WATCHLIST_TYPE` | `CUSTOM` | `CUSTOM`, `NIFTY50`, `NIFTY100` | Universe selector. CUSTOM is the default. |
| `STOCK_WATCHLIST` | `RELIANCE,HDFCBANK,ICICIBANK,INFY,TCS` | comma-separated NSE symbols | Used when `WATCHLIST_TYPE=CUSTOM`. |
| `INSTRUMENT_SELECTION_MODE` | `MANUAL` | `MANUAL`, `AUTO` | MANUAL is the default. AUTO still stays inside the configured universe. |
| `MAX_INSTRUMENTS_TO_SCAN` | `20` | `>= 1` | Hard cap. NIFTY100 is not scanned beyond this limit. |

NIFTY50/NIFTY100 membership is downloaded at runtime from official NSE Indices CSVs, then each symbol is resolved against current Dhan instrument data. If the download fails, the application stops. Security IDs are never hardcoded. Dhan compact-master tick sizes are stored in paise and converted to rupees before price rounding.

### Strategy

| Variable | Default | Range | Meaning |
|---|---|---|---|
| `CANDLE_TIMEFRAME_MINUTES` | `5` | `1,5,15,25,60` | Dhan-supported minute interval. |
| `EMA_FAST` | `9` | `>= 1` | Fast EMA. |
| `EMA_SLOW` | `21` | `> EMA_FAST` | Slow EMA. |
| `EMA_TREND` | `50` | `> EMA_SLOW` | Trend filter EMA. |
| `ATR_PERIOD` | `14` | `>= 2` | ATR lookback. |
| `ATR_STOP_MULTIPLIER` | `1.5` | `> 0` | Initial and trailing stop distance. |
| `TARGET_R_MULTIPLE` | `2.0` | `> 0` | Target as a multiple of initial risk. |
| `TRAILING_STOP_ENABLED` | `YES` | `YES`/`NO` | Enables the 1R ATR trail. |
| `TRAILING_ACTIVATION_R` | `1.0` | `> 0` | Unrealized R required before trailing starts. |
| `MAX_HOLDING_CANDLES` | `12` | `>= 1` | Time stop in completed candles. |
| `CANDLE_BUFFER_SIZE` | `300` | at least EMA/ATR warmup | Rolling candle buffer. |

### Session

| Variable | Default | Meaning |
|---|---|---|
| `TIMEZONE` | `Asia/Kolkata` | Must remain IST. |
| `MARKET_OPEN_TIME` | `09:15` | Exchange open. |
| `MARKET_CLOSE_TIME` | `15:30` | Exchange close. |
| `TRADING_START_TIME` | `09:20` | First time new entries are allowed. |
| `TRADING_END_TIME` | `15:15` | Last time new entries are allowed. |
| `EOD_EXIT_TIME` | `15:15` | Mandatory square-off time. |
| `MARKET_HOLIDAYS` | empty | Comma-separated `YYYY-MM-DD` NSE holidays. Weekends are always skipped. |

### Capital and risk

Percentages are based on **current equity**.

| Variable | Default | Range | Meaning |
|---|---|---|---|
| `INITIAL_CAPITAL` | `100000` | `> 0` | Starting capital for BACKTEST/PAPER. |
| `RISK_PER_TRADE` | `0.5` | `(0, 5]` | Percent of current equity risked to the stop. |
| `MAX_DAILY_LOSS_PERCENT` | `1.0` | `(0, 10]` | Blocks new entries after this realized daily loss. |
| `MAX_OPEN_POSITIONS` | `2` | `>= 1` | Concurrent long positions. |
| `MAX_CONSECUTIVE_LOSSES` | `3` | `>= 1` | Blocks new entries after this losing streak. |
| `MAX_TRADES_PER_DAY` | `5` | `>= 1` | Daily entry cap. |
| `MAX_ORDER_VALUE` | `50000` | `> 0` | Maximum rupee value of one order. |
| `MAX_ORDER_QUANTITY` | `5000` | `>= 1` | Maximum shares in one order. |
| `MAX_STRATEGY_EXPOSURE` | `100000` | `> 0` | Maximum combined open notional. |

### Execution

| Variable | Default | Allowed | Meaning |
|---|---|---|---|
| `PRODUCT_TYPE` | `INTRADAY` | `INTRADAY`, `CNC` | Dhan equity product. |
| `ORDER_TYPE` | `LIMIT` | `LIMIT`, `MARKET` | Entry/exit order type. MARKET orders may be converted by Dhan to limit orders with MPP. |
| `LIMIT_OFFSET_PERCENT` | `0.10` | `>= 0` | LIMIT price offset from LTP. |
| `PROTECTIVE_ORDER_TYPE` | `STOP_LOSS` | `STOP_LOSS`, `STOP_LOSS_MARKET` | LIVE protective exit type. |
| `POLL_INTERVAL_SECONDS` | `15` | `>= 1` | PAPER/LIVE strategy loop interval. |
| `STATUS_INTERVAL_SECONDS` | `10` | `>= 1` | Console live-status refresh interval. Shows mode, market state, positions, PnL, and next execution time. |
| `MAX_DATA_AGE_SECONDS` | `30` | `> 0` | Maximum quote age in seconds. |
| `ORDER_STATUS_TIMEOUT_SECONDS` | `20` | `> 0` | LIVE fill-wait timeout before reconciliation. |
| `ORDER_STATUS_POLL_SECONDS` | `1` | `> 0` | LIVE order-status poll interval. |
| `QUOTE_MIN_INTERVAL_SECONDS` | `1.05` | `>= 1` | Honors the quote API 1 request/sec limit. |

### Backtest, costs, runtime

| Variable | Default | Meaning |
|---|---|---|
| `BACKTEST_START_DATE` / `BACKTEST_END_DATE` | `2026-11-01` / `2026-12-30` | Inclusive backtest window. |
| `BACKTEST_WARMUP_DAYS` | `10` | Extra history loaded before the start date so EMAs can warm up. |
| `SLIPPAGE_PERCENT` | `0.05` | Simulated adverse slippage. |
| `BROKERAGE_PER_ORDER` | `20` | Estimated brokerage cap per order. |
| `BROKERAGE_PERCENT` | `0.03` | Estimated brokerage percent of turnover. |
| `STT_SELL_PERCENT` | `0.025` | Estimated STT on sells. Verify the current statutory rate. |
| `EXCHANGE_TXN_PERCENT` | `0.00297` | Estimated exchange transaction charge. |
| `SEBI_PERCENT` | `0.0001` | Estimated SEBI charge. |
| `STAMP_DUTY_BUY_PERCENT` | `0.003` | Estimated stamp duty on buys. |
| `GST_PERCENT` | `18.0` | GST on brokerage + exchange + SEBI. |
| `RUNTIME_DIR` | `/tmp/ema_crossover_runtime` | Created only when the app starts. Also holds `ema_crossover.pid` for this strategy only. |
| `RUNTIME_STATE_PATH` | `/tmp/ema_crossover_runtime/state.json` | PAPER/LIVE recovery file. |
| `LOG_FILE_PATH` | `/tmp/ema_crossover_runtime/ema_crossover.log` | Optional rotating log. Leave empty to disable file logging. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `LOG_MAX_BYTES` / `LOG_BACKUP_COUNT` | `1048576` / `3` | Bounded log rotation. |

Charge rates are estimates. They are not a substitute for the broker contract note. Update `.env` when statutory rates change.

### Example: BACKTEST

```env
TRADING_MODE=BACKTEST
WATCHLIST_TYPE=CUSTOM
STOCK_WATCHLIST=RELIANCE,HDFCBANK
BACKTEST_START_DATE=2026-11-01
BACKTEST_END_DATE=2026-12-30
```

### Example: PAPER

```env
TRADING_MODE=PAPER
LIVE_TRADING_CONFIRMATION=NO
WATCHLIST_TYPE=CUSTOM
STOCK_WATCHLIST=RELIANCE,TCS
```

### Example: LIVE

```env
TRADING_MODE=LIVE
LIVE_TRADING_CONFIRMATION=YES
PRODUCT_TYPE=INTRADAY
ORDER_TYPE=LIMIT
KILL_SWITCH=NO
```

LIVE still requires typing `LIVE` in an interactive terminal.

---

## G. Backtesting guide

Requirements:

- Python 3.10+
- `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN`
- Active Dhan Data API plan
- Genuine Dhan intraday history via `intraday_minute_data` / documented equivalent

Dhan currently documents last-5-years minute history and a 90-day maximum window per request. The application chunks longer ranges.

Run:

```bash
python main.py --validate
# set TRADING_MODE=BACKTEST in .env
python main.py
```

The engine:

- uses completed candles only
- generates the signal on candle close and enters on the **next** candle open
- does not use future candles to create earlier signals
- applies slippage and estimated charges
- writes `backtest_report.txt` and `backtest_trades.json` under `RUNTIME_DIR`

Interpret the report as a historical simulation, not a forecast. Limitations: next-bar fills are an approximation, statutory rates are estimates, and missing Dhan candles abort the run rather than being invented.

This repository does **not** claim that a backtest has already been executed.

---

## H. Paper trading guide

PAPER uses live Dhan market data and virtual capital. It never places real orders.

```bash
# TRADING_MODE=PAPER
python main.py
```

Startup prints:

```text
PAPER MODE - NO REAL ORDERS WILL BE PLACED
```

PAPER recovers virtual positions from `RUNTIME_STATE_PATH` after a restart. Simulated fills use LTP plus configured slippage after a completed-candle signal. Stop and target can also be triggered by subsequent LTP updates.

While PAPER or LIVE is running, the console prints a status block every `STATUS_INTERVAL_SECONDS` (default 10). The block shows mode, whether the market is LIVE or CLOSED, open positions, unrealized and realized PnL, equity, and the next candle-check time. Colors are used on a TTY and are disabled when `NO_COLOR` is set. Status output never includes credentials.

---

## I. Live trading guide

Live trading can lose money, including more than the planned stop if price gaps or liquidity is thin. A stop-loss order does not guarantee a maximum loss.

LIVE requires all of the following:

1. `TRADING_MODE=LIVE`
2. `LIVE_TRADING_CONFIRMATION=YES`
3. An interactive terminal confirmation: type `LIVE`
4. Valid credentials, funds, resolved instruments, and a permitted session
5. Static IP whitelisting for order placement, modification, and cancellation

```bash
python main.py
```

The application verifies authentication, funds, instruments, positions, and open orders, then reconciles broker positions with local state. Orders are managed only from confirmed filled quantity and average price. If an order submission times out, the order book is checked before any retry. Uncertain orders are not blindly resubmitted.

When `KILL_SWITCH=YES` or `KILL_SWITCH_FILE` exists, new entries stop immediately. Open positions continue to be managed; the kill switch does not by itself flatten the book.

Access tokens currently expire after 24 hours. Renew the token on Dhan and restart. The application fails closed if authentication expires.

---

## J. Run locally, step by step

Use this path for development, validation, BACKTEST, and PAPER on your own computer. LIVE from a laptop is possible only if that machine's public IP is whitelisted on Dhan and stays stable.

### J1. Prerequisites

1. Python 3.10 or newer. Use Python 3.11 when available, and create the virtual environment with `python3.11 -m venv .venv`.
2. A Dhan account with DhanHQ API access.
3. An active Data API plan if you will fetch history, quotes, or run PAPER/BACKTEST.
4. For LIVE only: static IP whitelisting on the Dhan account.

Generate credentials on [web.dhan.co](https://web.dhan.co):

1. Log in.
2. Open **Profile → Trading & Data APIs**.
3. Confirm the Data API plan is active if you need market data.
4. Generate an access token. Current Dhan documentation states that this token is valid for 24 hours.
5. Copy the Client ID and access token into `.env` only. Do not paste them into chat or commit them.

### J2. Install

macOS or Linux:

```bash
cd /path/to/01srp-ai-ema-crossover
python3.11 --version
# Python must be 3.10 or newer. Create the virtual environment with Python 3.11.
python3.11 -m venv .venv
source .venv/bin/activate
python --version
pip install --upgrade pip
pip install -r requirements.txt
cp env.example .env
chmod 600 .env
```

Windows PowerShell:

```powershell
cd C:\path\to\01srp-ai-ema-crossover
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
```

### J3. Configure `.env`

1. Open `.env`.
2. Set `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN` to your real values.
3. Keep `TRADING_MODE=PAPER` until BACKTEST and PAPER have been reviewed.
4. Set `STOCK_WATCHLIST` or `WATCHLIST_TYPE`.
5. Leave `LIVE_TRADING_CONFIRMATION=NO` until you intentionally enable LIVE.
6. Save the file.

### J4. Validate

```bash
python main.py --validate
```

This loads `.env`, checks required settings, and exits without trading. If credentials are still placeholders, instrument resolution is skipped.

### J5. Backtest

1. Set `TRADING_MODE=BACKTEST` in `.env`.
2. Set `BACKTEST_START_DATE` and `BACKTEST_END_DATE`.
3. Run:

```bash
python main.py
```

4. Read the printed report. Runtime files are written under `RUNTIME_DIR`.

### J6. Paper trade

1. Set `TRADING_MODE=PAPER`.
2. Run during NSE market hours:

```bash
python main.py
```

3. Confirm the startup banner: `PAPER MODE - NO REAL ORDERS WILL BE PLACED`.
4. Watch the repeating status block for market state, positions, PnL, and next execution time.
5. Stop with `Ctrl+C`, or from another terminal in this folder run `python stop.py`. PAPER state is saved to `RUNTIME_STATE_PATH`.

### J7. Live trade locally

Live trading can lose money. Do this only after BACKTEST and PAPER review.

1. Whitelist this computer's public IP on Dhan if it is static.
2. Set `TRADING_MODE=LIVE`.
3. Set `LIVE_TRADING_CONFIRMATION=YES`.
4. Run from an interactive terminal:

```bash
python main.py
```

5. Type `LIVE` when prompted.
6. Watch order and position logs. Stop with `Ctrl+C` or `python stop.py`. Open positions are not automatically flattened by shutdown; manage them explicitly.

### J8. Stop, restart, and update locally

- Stop this strategy only: `python stop.py` from this project folder. That command reads this project's PID file and does not stop another strategy running in another folder.
- Stop from the same terminal: `Ctrl+C`.
- Restart: activate `.venv` again and run `python main.py`.
- Update: pull or replace the source files, keep `.env`, reinstall requirements if needed, then validate again.
- `stop.py` does not place, cancel, or flatten broker orders.

---

## K. AWS Lightsail VM deployment, step by step

Use Lightsail when the application must stay running during market hours. The primary path below matches an Amazon Linux Lightsail instance and the `ec2-user` login. Ubuntu commands are listed only where they differ.

If another strategy is running in a different folder on the same VM, start and stop this application only from `/opt/ema-crossover`. Use `python stop.py` in this folder. Do not use `pkill python` or `pkill main.py`.

### K1. Create the Lightsail instance

1. Sign in to the Lightsail console: [https://lightsail.aws.amazon.com/](https://lightsail.aws.amazon.com/).
2. Choose **Create instance**.
3. Select an AWS Region. A region close to India reduces latency, but any region works if the static IP is later whitelisted on Dhan.
4. Choose **Linux/Unix**.
5. Choose **OS Only**, then **Amazon Linux**.
6. Choose a plan with at least 1 GB RAM. 1 GB is the minimum target for this single-process app; 2 GB is more comfortable.
7. Name the instance, for example `ema-crossover`.
8. Choose **Create instance**.
9. Wait until the instance state is **Running**.

Ubuntu alternate: choose **Ubuntu** instead of Amazon Linux. The later SSH user is then `ubuntu`, and packages are installed with `apt`.

### K2. Attach a static IP

The default Lightsail public IP changes when the instance is stopped and started. LIVE order APIs need a stable whitelisted IP.

1. In the Lightsail console, open **Networking**.
2. Choose **Create static IP**.
3. Select the same Region as the instance.
4. Attach the static IP to the `ema-crossover` instance.
5. Name the static IP and choose **Create**.
6. Note the static IP address. You will use it for SSH and for Dhan IP whitelisting.

### K3. Connect over SSH

Browser method:

1. Open the instance page.
2. Choose **Connect using SSH**.

Local terminal method on macOS or Linux:

1. Download the SSH private key for the instance Region from Lightsail **Account → SSH keys** if you used the default key.
2. Restrict the key and connect:

```bash
chmod 400 /path/to/LightsailDefaultKey.pem
ssh -i /path/to/LightsailDefaultKey.pem ec2-user@YOUR_LIGHTSAIL_STATIC_IP
```

The default Amazon Linux username is `ec2-user`. On Ubuntu, use `ubuntu@YOUR_LIGHTSAIL_STATIC_IP`.

### K4. Prepare the VM and install Python 3.10+

This application and current `dhanhq` releases require Python 3.10 or newer. Amazon Linux Lightsail images often provide Python 3.9 as `python3`. That combination fails with `invalid syntax (_super_order.py, line 54)`.

Amazon Linux:

```bash
python3 --version
sudo dnf install -y python3.11 python3.11-pip
python3.11 --version
```

Ubuntu alternate:

```bash
sudo apt-get update
sudo apt-get install -y python3.11 python3.11-venv python3.11-pip
python3.11 --version
```

If `python3.11` is unavailable, install another interpreter that is 3.10 or newer and use that binary for the virtualenv.

After Python 3.11 is installed, create the virtual environment with:

```bash
python3.11 -m venv .venv
```

### K5. Upload the application

From your local computer, copy the project files. Do not copy a local `.env` that already contains secrets if you prefer to create `.env` on the VM.

```bash
ssh -i /path/to/LightsailDefaultKey.pem ec2-user@YOUR_LIGHTSAIL_STATIC_IP "mkdir -p /opt/ema-crossover"
scp -i /path/to/LightsailDefaultKey.pem \
  main.py stop.py requirements.txt README.md env.example .gitignore \
  ec2-user@YOUR_LIGHTSAIL_STATIC_IP:/opt/ema-crossover/
```

If you already created a local `.env`, you may copy it separately and then lock it down:

```bash
scp -i /path/to/LightsailDefaultKey.pem .env ec2-user@YOUR_LIGHTSAIL_STATIC_IP:/opt/ema-crossover/.env
```

On Ubuntu, replace `ec2-user` with `ubuntu` in both commands. If another strategy already uses `/opt/ema-crossover`, choose a different directory for this app and keep using that directory for start and stop.

### K6. Install and configure on the VM

```bash
cd /opt/ema-crossover
python3.11 -m venv .venv
source .venv/bin/activate
python --version
pip install --upgrade pip
pip install -r requirements.txt
cp -n env.example .env
chmod 600 .env
nano .env
```

Confirm `python --version` reports 3.10 or newer before continuing.

In `.env`:

1. Set real `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN`.
2. Keep `TRADING_MODE=PAPER` first.
3. Set `RUNTIME_DIR`, `RUNTIME_STATE_PATH`, and `LOG_FILE_PATH` to paths under `/opt/ema-crossover/runtime` if you want state to survive in the project directory, for example:

```env
RUNTIME_DIR=/opt/ema-crossover/runtime
RUNTIME_STATE_PATH=/opt/ema-crossover/runtime/state.json
LOG_FILE_PATH=/opt/ema-crossover/runtime/ema_crossover.log
```

Give every strategy on the VM its own `RUNTIME_DIR`. `stop.py` uses this path to find only this strategy's PID file.

4. Save the file.

### K7. Validate, backtest, then paper trade

```bash
cd /opt/ema-crossover
source .venv/bin/activate
python main.py --validate
```

Then set `TRADING_MODE=BACKTEST` and run `python main.py`. After reviewing the report, set `TRADING_MODE=PAPER` and run `python main.py` during market hours.

To keep PAPER running after SSH disconnects:

```bash
sudo dnf install -y tmux
tmux new -s ema-crossover
cd /opt/ema-crossover
source .venv/bin/activate
python main.py
```

Detach with `Ctrl+B`, then `D`. Reattach later with `tmux attach -t ema-crossover`.

### K8. Whitelist the Lightsail IP before LIVE

1. Copy the Lightsail static IP.
2. On [web.dhan.co](https://web.dhan.co), open the DhanHQ API / static IP settings and whitelist that IP.
3. Confirm the Data API plan is active.
4. Generate a fresh access token if the current one is near expiry.

### K9. Enable LIVE on Lightsail

LIVE requires an interactive terminal confirmation. Start it over SSH, not from an unattended boot script. Do this only after local and VM `--validate` have succeeded.

1. SSH into the VM.
2. Edit `.env`: set `TRADING_MODE=LIVE` and `LIVE_TRADING_CONFIRMATION=YES`.
3. Run:

```bash
cd /opt/ema-crossover
source .venv/bin/activate
python main.py
```

4. Type `LIVE` when prompted.
5. Keep the SSH session open, or use `tmux` as in K7. Do not assume a closed laptop will keep an ordinary SSH process alive.

### K10. Stop, restart, logs, and optional systemd

Stop only this strategy:

```bash
cd /opt/ema-crossover
source .venv/bin/activate
python stop.py
```

`stop.py` sends `SIGTERM` to the PID recorded for this folder's `main.py`. It does not stop another strategy in another folder, and it does not flatten open positions. After it returns, manage any remaining LIVE positions yourself.

Restart:

```bash
cd /opt/ema-crossover
source .venv/bin/activate
python main.py
```

View the application log if file logging is enabled:

```bash
tail -f /opt/ema-crossover/runtime/ema_crossover.log
```

LIVE needs a TTY confirmation, so do not start LIVE from an unattended systemd unit. Optional PAPER or BACKTEST service for Amazon Linux:

Create `/etc/systemd/system/ema-crossover.service`:

```ini
[Unit]
Description=EMA Crossover trading application
After=network.target

[Service]
Type=simple
User=ec2-user
WorkingDirectory=/opt/ema-crossover
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/ema-crossover/.venv/bin/python /opt/ema-crossover/main.py
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

On Ubuntu, set `User=ubuntu`.

Start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ema-crossover.service
```

Stop this service only:

```bash
sudo systemctl stop ema-crossover.service
```

You can also stop the same process with `python stop.py` from `/opt/ema-crossover`.

Restart the service:

```bash
sudo systemctl restart ema-crossover.service
```

View logs:

```bash
journalctl -u ema-crossover.service -f
```

Check status:

```bash
sudo systemctl status ema-crossover.service
```

Monitor CPU and RAM:

```bash
top
free -m
```

### K11. Update and recover after a reboot

1. Stop this strategy with `python stop.py` or `sudo systemctl stop ema-crossover.service`.
2. Upload the new `main.py`, `stop.py`, `requirements.txt`, and `README.md`.
3. Keep the existing `.env`.
4. Reinstall requirements if `requirements.txt` changed.
5. Run `python main.py --validate`.
6. Start PAPER or BACKTEST again.
7. After a VM reboot, confirm the static IP is still attached, confirm this strategy's process is running, and inspect recovered PAPER/LIVE state before allowing new LIVE entries.

---

## L. Dhan Cloud, step by step

Current Dhan Cloud documentation says you can deploy, run, and schedule custom Python strategies at [https://cloud.dhanhq.co](https://cloud.dhanhq.co). The documented flow is: sign in, connect the Dhan account, create a strategy in the Code Editor, add Dependencies, use Variables, Save, Deploy, then watch Terminal and Runs & Logs.

This application, as currently written, **cannot be deployed to Dhan Cloud unchanged**. Current Cloud docs state that the scanner blocks:

- `os.getenv()` — this app reads every setting through `os.getenv()` / `python-dotenv`
- `os.path` and filesystem operations — this app uses `pathlib` for logs, state, and the kill-switch file
- writing files — this app writes rotating logs, PAPER/LIVE state, and backtest reports

Cloud also documents that `{{CLIENT_ID}}` and `{{ACCESS_TOKEN}}` must be used instead of environment variables, and that there is no persistent local filesystem between runs. Because of those documented restrictions, do not upload the current `main.py` and expect it to start.

Use local or Lightsail for this application. The Cloud steps below are the official documented procedure for a Cloud-compatible strategy, and the checklist of changes that would be required before this app could be considered for Cloud.

### L1. Documented Dhan Cloud setup

1. Open [https://cloud.dhanhq.co](https://cloud.dhanhq.co) and sign in or create an account.
2. Connect your Dhan trading account in the portal. Current docs state that connecting the account does not by itself authorize Cloud to place orders.
3. Open **Global Variables** from the profile menu. Current docs state that `CLIENT_ID` and `ACCESS_TOKEN` are added automatically and auto-synced when you sign in.
4. Open **Code Editor** from the sidebar and create or name a strategy.
5. Add strategy files in the Explorer. Cloud supports single-file and multi-file Python projects.
6. In code, reference credentials only as Variables:

```python
client_id = "{{CLIENT_ID}}"
access_token = "{{ACCESS_TOKEN}}"
```

7. Open the **Dependencies** tab and add every required package, including `dhanhq`. Current docs say versions should be specified, for example:

```text
dhanhq==2.2.0
python-dotenv==1.0.1
pandas==2.2.3
```

Use versions that you have actually installed and tested. Cloud installs packages from PyPI on each deployment and rejects packages with known advisories.

8. Current docs show compute as **1 vCPU** and **3 GB RAM**. There is no separate tier to select.
9. Click **Save**, then choose **Save as new version** or **Update current version**.
10. Click **Deploy**. Cloud runs a mandatory code scan first. Any scanner flag blocks deployment.
11. Watch live output in the **Terminal**.
12. Use **Strategy Dashboard** to **Run** the strategy now or schedule it, for example on weekdays during market hours.
13. Use **Runs & Logs** to inspect later output.

### L2. What would have to change before this app could run on Cloud

Do not treat the following as already implemented. They are the documented Cloud constraints mapped onto this application:

1. Replace `.env` / `os.getenv()` loading with Cloud `{{VARIABLE}}` substitution for every setting.
2. Remove filesystem reads and writes: no `.env` file, no `pathlib` state file, no rotating log file, no kill-switch file.
3. Keep PAPER/LIVE state in memory, or send it to an external store over HTTP. Current Cloud docs say local state is lost when a run ends.
4. Log with `print()` so output appears in Terminal and Runs & Logs.
5. Keep a `time.sleep()` in the main loop. Cloud docs warn that an unthrottled loop can be terminated.
6. Re-check LIVE confirmation. This app currently requires typing `LIVE` in an interactive terminal; Cloud runs are started from the dashboard.
7. Re-scan the adapted code. If the scanner flags `os.getenv`, filesystem access, hardcoded credentials, or an unthrottled loop, deployment will fail.

Until those changes exist and a Cloud deploy actually succeeds, treat Dhan Cloud execution of this application as **NOT TESTED** and unsupported.

### L3. Practical recommendation

- Local: use for install, `--validate`, BACKTEST, and short PAPER sessions.
- AWS Lightsail: use for all-day PAPER or confirmed LIVE, with a static IP whitelisted on Dhan.
- Dhan Cloud: use only after a Cloud-compatible rewrite that satisfies the current scanner and Variables rules.

---

## M. Troubleshooting

| Problem | What to check |
|---|---|
| Authentication errors / `DH-901` / `807` / `808` / `809` | Client ID, token, and 24-hour token expiry. Generate a fresh token. |
| Data errors `806` / `DH-902` | Data API plan and `dataPlan` / `dataValidity`. |
| Invalid IP `DH-911` | Static IP whitelist for order APIs. |
| Invalid security IDs | Re-run instrument resolution. Do not hardcode IDs. |
| Missing candles | Data plan, date range, symbol tradability, and 90-day chunk limits. The app will not fabricate candles. |
| Insufficient funds | `get_fund_limits` available balance (`availabelBalance`) and margin. |
| Order rejection | Product type, quantity, LIMIT price, session hours, and static IP. |
| Partial fills | LIVE manages only confirmed filled quantity. Remaining quantity is not assumed filled. |
| Duplicate orders | Correlation/tag lookup and order-book reconciliation after timeouts. |
| Incorrect positions | Restart reconciliation compares local state with `get_positions()`. Mismatches block new entries. |
| Application restart | PAPER/LIVE reload `RUNTIME_STATE_PATH`. Confirm the file path is writable. |
| Dependency installation | Use Python 3.10+, a virtual environment, and `pip install -r requirements.txt`. |
| `invalid syntax (_super_order.py, line 54)` | The venv is running Python 3.9 or older. Recreate it with Python 3.10+ (`python3.11 -m venv .venv`) and reinstall requirements. |
| `python stop.py` says this strategy is not running | Confirm you are in this project folder and that `RUNTIME_DIR` matches the running process. A missing or stale PID file means this strategy is already stopped. |
| Stop command would affect another strategy | Run `python stop.py` only from this project folder. Do not use `pkill python` or `pkill main.py`. |
| Memory problems | Reduce watchlist size, keep `CANDLE_BUFFER_SIZE` modest, and leave file logs bounded. |

---

## Installation summary

Full local, Lightsail, and Dhan Cloud procedures are in sections J, K, and L. The shortest local start is:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python --version
pip install -r requirements.txt
cp env.example .env
python main.py --validate
```

Then set real Dhan credentials in `.env` and run the desired mode. Stop only this strategy with `python stop.py`.

SDK methods used by this application are the documented DhanHQ methods recorded in the development skill and current DhanHQ documentation, including `DhanContext`, `dhanhq`, `fetch_security_list`, `intraday_minute_data`, quote methods, `get_fund_limits`, `margin_calculator`, `place_order`, `modify_order`, `cancel_order`, `get_order_by_id`, `get_order_list`, `get_trade_book`, and `get_positions`. The generated application does not require the skill directory at runtime.

---

## Complete strategy-specific prompt

```
Build an independent Python + DhanHQ rule-based NSE equity trading application using an EMA Crossover strategy.

INSTRUMENTS AND CONFIGURATION

Trade NSE equity stocks only. No options, futures or crypto.
Read the stock universe from .env: support a comma-separated STOCK_WATCHLIST and optionally a verified NIFTY50/NIFTY100 universe selector. Default to manual/custom selection.

Make timeframe, EMA periods, ATR period, stop-loss multiplier, target R multiple, trailing-stop activation, maximum holding candles, trading hours, capital, risk and position limits configurable.
Defaults: 5-minute candles; EMA 9, 21 and 50; ATR 14; stop 1.5 ATR; target 2R; begin optional trailing after 1R; maximum hold 12 completed candles; exit by 15:15 IST.
SIGNALS


Long entry only when EMA9 crosses above EMA21 on a completed candle and close is above EMA50.
Exit on the opposite EMA9/EMA21 cross, stop-loss, target, maximum holding period or mandatory end-of-day exit.
Do not add short selling unless separately requested in this strategy file.
IMPLEMENTATION

Read and follow prompts/Dhan_common_prompt.md in full before coding. Treat it as mandatory shared requirements.
Implement exactly the four deliverable files required by the common prompt: main.py, .env, requirements.txt, README.md.
Resolve symbols/security IDs from verified current Dhan instrument data; never hardcode them.
Keep all strategy and instrument settings configurable in .env.
Implement BACKTEST, PAPER and explicitly confirmed LIVE modes, with all common risk, cost, logging, recovery and broker-safety requirements.
README must include this complete strategy prompt and the common prompt content or a clear complete copy of it, plus formulas, examples and operating instructions.
Do not claim backtest or live validation unless actually performed.
Mandatory final instruction: Before coding, confirm that prompts/Dhan_common_prompt.md exists and has been read completely. If it is missing, stop and ask for it; do not silently proceed using assumptions. Then implement this strategy-specific application while satisfying every applicable common requirement. Do not create a GitHub repository unless explicitly instructed; use the repository name and URL above as the intended destination metadata.

```

## Complete master common prompt

```
# MASTER COMMON PROMPT – SRP AI RULE-BASED ALGO TRADING APPLICATIONS

Act as a senior Python algorithmic trading developer, quantitative strategy developer and DhanHQ API integration specialist.

Build a complete, independent, configurable, rule-based algorithmic trading application for the Indian stock market using Python and the DhanHQ API.

The strategy-specific requirements will be provided separately. Follow those strategy rules exactly while applying every common requirement in this prompt.

## REQUIREMENT PRECEDENCE AND CONFLICT HANDLING

The strategy-specific prompt defines the strategy's actual instruments, indicators, entry rules, exit rules, timeframes and strategy-specific limits. This master prompt defines the shared engineering, configuration, risk, broker-safety and documentation requirements.

If a strategy-specific rule conflicts with a shared safety requirement, follow the safer shared safety requirement. If two strategy rules conflict or a required value is missing, do not guess: identify the conflict and ask for clarification or implement a clearly documented safe disablement. Do not add strategy signals, filters or trade types that the strategy-specific prompt did not request.

Do not simplify, skip or ignore any requirement.

---

# 1. MARKET AND TRADING SCOPE

Support only:

- NSE equity stocks.
- NSE stock options.
- NIFTY index options.
- BANKNIFTY index options.

The strategy-specific prompt is the authority for which of these instrument classes a particular application may trade. Do not enable an instrument class merely because it appears in this common prompt.

Strict restrictions:

- Do not implement futures trading.
- Do not implement cryptocurrency trading.
- Do not use machine learning.
- Do not use deep learning.
- Do not use LLMs or generative AI.
- Do not use predictive AI models.
- Use deterministic technical indicators, price action, volume, market data and predefined mathematical trading rules only.

The strategy-specific prompt will define the instruments and trading logic.

# 2. DHANHQ AGENT SKILL INTEGRATION

Before writing code, inspect the installed DhanHQ Agent Skill.

Skill location:

`.agents/skills/dhanhq/SKILL.md`

Mandatory instructions:

1. Read the complete SKILL.md file.
2. Read relevant reference documents.
3. Inspect relevant examples.
4. Record which documented SDK version and reference material the implementation relies on.
4. Understand the supported SDK methods.
5. Verify authentication and access-token handling.
6. Verify historical candle retrieval.
7. Verify live market data retrieval.
8. Verify instrument identification and security IDs.
9. Verify order placement and order modification.
10. Verify order status and trade-book retrieval.
11. Verify position and fund retrieval.
12. Verify supported product types and order types.

Use only documented and verified DhanHQ SDK methods.

Never invent API endpoints, SDK functions, order types, parameters or broker features.

If a required feature is unavailable, explain the limitation and implement a safe alternative where possible.

The DhanHQ skill is only a development-time reference. The generated application must run independently without requiring the skill directory.

# 3. EXACTLY FOUR DELIVERABLE FILES

Create exactly these four deliverable files in the current project directory:

**1. main.py**
- Complete application.
- All strategy logic.
- All configuration loading.
- All indicators and calculations.
- Backtesting engine.
- Paper trading engine.
- Live trading engine.
- DhanHQ integration.
- Risk management.
- Order management.
- Logging and monitoring.

**2. .env**
- All configurable application parameters.
- Dhan credentials, supplied securely by the user.
- Trading mode.
- Capital and risk settings.
- Strategy parameters.
- Instrument settings, including user-selected stock symbols or option underlyings.
- Execution settings.

Never print, log, commit, expose or include actual credentials in README examples. Use placeholder values in documentation. Add `.env` to `.gitignore` guidance, but do not create a fifth file; the user must configure Git to ignore `.env` or exclude it before committing. If the four-file constraint prevents a `.gitignore`, explicitly warn the user not to commit `.env`.

**3. requirements.txt**
- Only necessary Python dependencies.
- Keep dependencies lightweight.
- Avoid unnecessary libraries.

**4. README.md**
- Complete documentation.
- Complete strategy-specific prompt.
- Installation instructions.
- Configuration reference.
- Strategy explanation.
- Backtesting instructions.
- Paper trading instructions.
- Live trading instructions.
- AWS deployment instructions.
- Troubleshooting.

Do not create any additional source, configuration, test or script files or folders. Runtime-generated logs or state must not be silently added to the project root. If persistence is required, make its path configurable and explain that the application will create runtime data only when started; do not confuse runtime artifacts with the four deliverable files. If the execution environment cannot safely persist state without an additional file, explain the trade-off and fail safely rather than violating the deliverable constraint.

Do not create a GitHub repository or assume a repository name.

# 4. FULLY CONFIGURABLE APPLICATION

Everything that can reasonably be configured must be controlled through `.env`.

Do not hardcode strategy parameters in main.py.

The user must be able to change settings without modifying Python source code.

## A. Trading mode

```env
TRADING_MODE=PAPER
```

PAPER is the safe default. The application must not silently change the configured mode. BACKTEST and PAPER must never call broker order-placement or order-modification methods.

Supported values:

- BACKTEST
- PAPER
- LIVE

PAPER must be the default mode.

## B. Capital and risk

```env
INITIAL_CAPITAL=100000
RISK_PER_TRADE=0.5
MAX_DAILY_LOSS_PERCENT=1.0
MAX_OPEN_POSITIONS=2
MAX_CONSECUTIVE_LOSSES=3
MAX_TRADES_PER_DAY=5
```

These are illustrative defaults, not recommendations or mandatory values for every strategy. Validate that percentages, quantities and limits are within sensible ranges. Clarify whether risk percentages are based on initial capital, current equity or available trading capital; use one consistent, documented basis.

For multi-leg option positions, count the complete strategy structure as one position for strategy-level position limits while separately tracking each broker leg and its actual filled quantity.

## C. Instrument configuration

Instrument selection must be configurable in `.env`; the user must not need to edit `main.py` just to change a stock symbol, options underlying, expiry preference or strike-selection preference.

Support only the instrument classes allowed by the strategy-specific prompt. Provide relevant settings such as:

```env
# Equity strategies (use only when applicable)
INSTRUMENT_TYPE=EQUITY
STOCK_WATCHLIST=RELIANCE,HDFCBANK,ICICIBANK,INFY,TCS
WATCHLIST_TYPE=CUSTOM
# CUSTOM, NIFTY50, NIFTY100

# Options strategies (use only when applicable)
OPTIONS_UNDERLYING=NIFTY,BANKNIFTY
STOCK_OPTIONS_WATCHLIST=RELIANCE,HDFCBANK
OPTION_TYPE=BOTH
# CE, PE, BOTH
STRIKE_SELECTION=ATM
# ATM, ITM, OTM
STRIKE_DISTANCE=0
EXPIRY_TYPE=WEEKLY
# WEEKLY, MONTHLY, SPECIFIC
SPECIFIC_EXPIRY=
DELTA_FILTER_ENABLED=NO
MIN_DELTA=0.25
MAX_DELTA=0.60
MIN_VOLUME=1000
MIN_OPEN_INTEREST=5000
MAX_BID_ASK_SPREAD_PERCENT=2.0

# Selection policy
INSTRUMENT_SELECTION_MODE=MANUAL
# MANUAL or AUTO; MANUAL must be the default
MAX_INSTRUMENTS_TO_SCAN=20
```

These are illustrative settings, not universal broker-valid values. Include only the variables relevant to the particular strategy in that application's `.env`; document every included variable and its accepted values.

Validate every selected instrument against current, verified Dhan instrument data before requesting market data or placing an order. Resolve the current security ID, exchange segment, instrument type, expiry, strike, option type, lot size and tick size from verified instrument data. Never hardcode or guess security IDs, lot sizes, strikes, expiry dates or symbol formats.

For AUTO selection, scan only the configured eligible universe, apply the strategy's filters, and display the selected instruments before trading. Never silently expand the universe or select instruments outside the user's configured scope. MANUAL selection is the default.

For options strategies, validate expiry, tradability, liquidity, bid-ask spread, volume, open interest, premium and available margin. Use delta only if a genuine, current and documented data source provides it reliably; otherwise disable delta filtering and state that limitation. Do not infer delta from unavailable data.

For multi-leg strategies, derive all legs from the same configured underlying and the expiry relationship required by the strategy. Validate every leg before entry. Do not assume that all legs can be filled atomically.

## D. Strategy configuration

All relevant strategy parameters must be configurable, including:

- Candle timeframe.
- Indicator periods.
- Indicator thresholds.
- Entry conditions.
- Exit conditions.
- Stop-loss.
- Target.
- Risk-reward ratio.
- ATR multiplier.
- Trailing stop-loss.
- Maximum holding period.
- Trading hours.
- Maximum trades.
- Watchlist.
- Position limits.

The strategy-specific prompt defines which settings apply.

# 5. THREE INDEPENDENT EXECUTION MODES

Implement three clearly separated execution modes using the same strategy logic.

## A. BACKTEST MODE

Purpose: Test strategy performance using historical market data.

Required configuration:

- Historical start date.
- Historical end date.
- Initial capital.
- Instruments.
- Candle timeframe.
- Strategy parameters.
- Position sizing.
- Risk settings.
- Brokerage assumptions.
- Statutory charges.
- Slippage assumptions.

Requirements:

1. Retrieve genuine historical data using documented methods or supported historical data sources.
2. Use completed candles.
3. Avoid look-ahead bias.
4. Do not use future candle information to generate earlier signals.
5. Apply the exact strategy rules.
6. Simulate realistic order execution.
7. Account for slippage and transaction costs.
8. Record every entry and exit.
9. Calculate realized and unrealized P&L.
10. Generate detailed performance statistics.

Report:

- Initial capital.
- Final capital.
- Total trades.
- Winning trades.
- Losing trades.
- Win rate.
- Gross profit.
- Gross loss.
- Gross P&L.
- Trading charges.
- Net P&L.
- Maximum drawdown.
- Profit factor.
- Average profit.
- Average loss.
- Risk-reward ratio.
- Maximum consecutive losses.
- Total trading costs.

Never claim profitability without actual backtest results.

Do not fabricate historical data.

For options, do not generate fake historical option prices, implied volatility or options-chain snapshots. Clearly report when reliable historical data is unavailable.

## B. PAPER TRADING MODE

Purpose: Run the strategy using market data without placing real orders.

Requirements:

1. Use live market data from Dhan where supported.
2. Generate signals using the actual strategy rules.
3. Simulate order execution.
4. Maintain virtual capital.
5. Maintain virtual positions.
6. Simulate order fills and partial fills where appropriate.
7. Apply configurable slippage.
8. Apply estimated brokerage and statutory charges.
9. Calculate realized and unrealized P&L.
10. Save sufficient state to recover paper positions after restart.

Never place real broker orders in PAPER mode.

Provide a clear startup message showing:

`PAPER MODE - NO REAL ORDERS WILL BE PLACED`

## C. LIVE TRADING MODE

Purpose: Execute actual orders through the DhanHQ API.

Require both settings:

```env
TRADING_MODE=LIVE
LIVE_TRADING_CONFIRMATION=YES
```

If either setting is missing or invalid, block live order placement.

Requirements:

1. Verify Dhan authentication.
2. Verify account connectivity.
3. Verify available funds.
4. Verify available margin.
5. Verify instrument specifications.
6. Verify quantity and lot size.
7. Verify market session.
8. Verify trading risk limits.
9. Verify existing positions.
10. Verify open orders.
11. Submit the order using supported DhanHQ methods.
12. Confirm actual order status.
13. Confirm executed quantity and average execution price.
14. Manage stop-loss and target.
15. Reconcile broker positions with application state.

Never switch to LIVE automatically.

Never submit a real order during backtesting or paper trading.

# 6. COMMON RISK MANAGEMENT ENGINE

Build a centralized risk management component inside main.py.

Default configuration:

- Risk per trade: 0.5% of capital.
- Maximum daily loss: 1%.
- Maximum open positions: 2.
- Maximum consecutive losses: 3.
- Maximum trades per day: 5.

All settings must be configurable.

Requirements:

1. Calculate position size using actual stop-loss risk.
2. Consider available funds and margin.
3. Validate minimum quantity and lot size.
4. Reject trades exceeding the risk budget.
5. Reject trades when available capital is insufficient.
6. Reject new trades after the daily loss limit.
7. Stop new entries after the maximum consecutive losses.
8. Prevent duplicate entries.
9. Track exposure across open positions.
10. Never increase the original risk by widening a stop-loss.

Every trade must have a valid stop-loss and exit plan before entry.

For options:

- Use actual premium and contract lot size.
- Validate contract expiry and specifications.
- Include premium and transaction costs in risk calculations.

For multi-leg options spreads:

- Calculate maximum defined loss using the entire spread.
- Consider the combined payoff and margin.
- Never evaluate one leg as if it were an independent unlimited-risk position.
- Never intentionally leave a naked short option.

# 7. STOP-LOSS AND TARGET MANAGEMENT

Implement strategy-specific stop-loss and target calculations.

Support:

- Fixed percentage stop-loss.
- ATR-based stop-loss.
- Indicator-based stop-loss.
- Fixed reward-risk target.
- Premium-based option stop-loss.
- Combined-debit stop-loss for long spreads and multi-leg buying strategies.
- Defined-risk spread exit calculations.
- Trailing stop-loss.

Requirements:

1. Store the original stop-loss.
2. Never widen the stop-loss.
3. Update trailing stops only according to the strategy rules.
4. Verify broker-supported protective order types.
5. Monitor actual order execution.
6. Do not assume a triggered stop-loss has been filled.
7. Handle gaps and slippage.
8. Apply emergency exit rules where required.

# 8. ORDER MANAGEMENT AND BROKER SAFETY

Implement robust order management.

Handle:

- Successful order placement.
- Order rejection.
- Partial fills.
- Pending orders.
- Cancelled orders.
- Modified orders.
- Network timeouts.
- API failures.
- Rate limits.
- Invalid instruments.
- Insufficient funds.
- Market closure.
- Duplicate order requests.
- Application restart.

Important:

If an order submission times out, do not blindly submit it again.

First check the broker order book and positions to establish whether the original order was accepted.

Use actual executed quantities and prices.

Maintain consistency between:

- Application positions.
- Dhan broker positions.
- Open orders.
- Executed trades.

Implement safe startup reconciliation.

For multi-leg options, define an emergency recovery procedure for partial fills or failed legs.

# 9. P&L AND TRADING CHARGES

Calculate P&L using actual executed prices and quantities.

Track separately:

- Gross realized P&L.
- Gross unrealized P&L.
- Net realized P&L.
- Estimated charges.
- Actual charges when available.
- Slippage.

Include applicable charges:

- Brokerage.
- Securities Transaction Tax (STT).
- Exchange transaction charges.
- GST.
- Stamp duty.
- Other applicable charges.

Requirements:

1. Make charge assumptions configurable.
2. Apply appropriate charge calculations to the relevant market and product.
3. Distinguish estimated charges from actual broker contract-note charges.
4. Do not hardcode outdated statutory rates.
5. Handle partial fills correctly.
6. Include charges in backtesting and paper trading estimates.
7. Use actual execution prices in live trading reports.

# 10. INDICATOR AND MARKET DATA ENGINE

Implement indicators efficiently using lightweight dependencies.

Possible indicators, depending on the selected strategy:

- EMA.
- SMA.
- RSI.
- MACD.
- Bollinger Bands.
- Supertrend.
- ATR.
- ADX.
- VWAP.
- Donchian Channels.
- Volume averages.
- Put-call ratio.
- Open interest changes.
- Implied volatility.

Requirements:

1. Use completed candles for signal generation.
2. Avoid look-ahead bias.
3. Handle missing and invalid market data.
4. Validate candle timestamps.
5. Handle market holidays and trading sessions.
6. Avoid duplicate candles.
7. Avoid unnecessary historical downloads.
8. Maintain a small rolling candle buffer.
9. Calculate indicators efficiently.
10. Use genuine broker-supported data.

For options-chain strategies, verify that the required data is available before implementation. Never fabricate OI, IV, delta or historical option-chain information.

Treat the underlying's candles and the option contract's quote/candle data as distinct datasets. Do not use an underlying price as a substitute for an option premium. Do not assume that historical option-chain snapshots, historical option premiums, Greeks or intraday OI history are available through DhanHQ. Verify each required dataset and its granularity. If a required dataset is unavailable, clearly identify the unavailable feature and do not present an incomplete or proxy-based test as a valid strategy backtest.

# 11. CONFIGURATION VALIDATION

At application startup:

1. Load `.env`.
2. Validate all required parameters.
3. Validate numeric ranges.
4. Validate indicator settings.
5. Validate trading mode.
6. Validate instruments.
7. Validate capital and risk limits.
8. Validate Dhan credentials when broker connectivity is required.
9. Validate the LIVE confirmation setting.
10. Display a configuration summary.

Never display API access tokens or sensitive credentials.

Stop safely when a critical setting is invalid.

# 12. LOGGING AND MONITORING

Use Python logging. Support console logging by default and optional bounded rotating-file logging at a configurable runtime path outside the four deliverable files. Do not create log files during code generation or validation.

Log:

- Application startup.
- Trading mode.
- Selected instruments.
- Market data retrieval.
- Indicator calculations.
- Strategy signals.
- Entry and exit decisions.
- Order requests.
- Order responses.
- Executed prices and quantities.
- Stop-loss and target changes.
- P&L.
- Trading charges.
- Errors.
- Recovery operations.
- Shutdown.

Requirements:

- Do not log credentials.
- Keep logs bounded when file logging is enabled.
- Configure log levels.
- Make the log destination configurable; do not write logs into `.env` or overwrite source files.
- Provide clear error messages.
- Use graceful shutdown on SIGINT and SIGTERM.

# 13. LOW-MEMORY ARCHITECTURE

The application must run on a small AWS Linux VM with approximately 1 GB RAM.

Target memory usage below 500–600 MB wherever practical.

Requirements:

- Python 3.10 or newer.
- Single-process architecture.
- No multiprocessing.
- No heavy frameworks.
- No ML dependencies.
- No unnecessary libraries.
- Small rolling candle buffers.
- Efficient indicator calculations.
- Minimal API polling.
- Configurable polling interval.
- Reuse market data when possible.
- Bounded logs.
- Graceful shutdown.
- Avoid memory leaks.

Use lightweight dependencies such as:

- DhanHQ SDK.
- python-dotenv.
- pandas only when necessary.
- numpy only when necessary.

Do not install large packages without a clear technical requirement.

# 14. APPLICATION CODE QUALITY

All application code must be inside main.py.

Use clean, modular functions and classes within the same file.

Separate logical responsibilities:

- Configuration loading.
- Configuration validation.
- Dhan authentication.
- Instrument selection.
- Market data retrieval.
- Indicator calculation.
- Strategy signal generation.
- Risk management.
- Position sizing.
- Order execution.
- Paper execution.
- Backtesting.
- Position management.
- P&L calculation.
- Trading cost calculation.
- Logging.
- Recovery.
- Main application loop.

Requirements:

1. Use type hints where practical.
2. Add useful docstrings.
3. Handle exceptions.
4. Avoid duplicated code.
5. Avoid unnecessary API calls.
6. Do not leave TODOs.
7. Do not leave pseudocode.
8. Do not leave incomplete functions.
9. Do not use mock trading logic in LIVE mode.
10. Keep all strategy parameters configurable.

# 15. README.MD DOCUMENTATION

README.md must be a complete technical guide.

Include:

## A. Project Overview
- Strategy purpose.
- Market scope.
- Trading style.
- Timeframe.
- Supported modes.

## B. Complete Prompts
Save:
- This complete master common prompt.
- The complete strategy-specific prompt used to generate the application.

## C. Strategy Explanation
- Indicator explanations.
- Mathematical formulas.
- Entry rules.
- Exit rules.
- Stop-loss calculations.
- Target calculations.
- Position sizing.

## D. Example Trade
Provide a realistic worked example including:

- Instrument.
- Timeframe.
- Entry price.
- Exit price.
- Stop-loss.
- Target.
- Quantity.
- Gross P&L.
- Estimated trading charges.
- Slippage.
- Net P&L.

Clearly label hypothetical examples as illustrative.

## E. Function-by-Function Code Explanation
Explain every major function and the application execution flow.

## F. Configuration Reference
Explain every `.env` variable, including:

- Meaning.
- Default value.
- Allowed values.
- Valid ranges.
- Example settings.

Provide separate configuration examples for BACKTEST, PAPER and LIVE.

## G. Backtesting Guide
Explain:

- Historical data requirements.
- How to run a backtest.
- How to interpret results.
- Limitations.
- How to avoid look-ahead bias.
- How transaction costs are applied.

## H. Paper Trading Guide
Explain how to run the strategy with live market data and virtual execution.

## I. Live Trading Guide
Explain credentials, risk controls, LIVE confirmation and order monitoring.

Clearly warn that live trading involves financial risk.

## J. AWS Linux VM Deployment Guide

Explain deployment from a completely fresh Linux VM.

Include:

1. Create an appropriate small Linux VM.
2. Connect using SSH.
3. Install system dependencies.
4. Install Python 3.10 or newer.
5. Upload the four required files.
6. Create a Python virtual environment with `python3.11 -m venv .venv`.
7. Activate the environment.
8. Install requirements.
9. Configure `.env` securely.
10. Run configuration validation.
11. Run a backtest.
12. Run PAPER mode.
13. Enable LIVE mode only after validation.
14. Configure systemd.
15. Start the application.
16. Stop the application.
17. Restart the application.
18. View logs.
19. Check service status.
20. Monitor CPU and RAM.
21. Update the application.
22. Recover safely after a VM restart.

Use actual commands and explain each step.

## K. Dhan Cloud Verification

Do not assume Dhan Cloud supports arbitrary Python applications or custom deployment.

Verify currently documented capabilities.

If custom Python application deployment is unsupported, clearly state this and provide AWS Linux VM deployment as the practical alternative.

Never invent cloud-console features, SSH access or deployment functionality.

## L. Troubleshooting

Include solutions for:

- Authentication errors.
- Expired access tokens.
- API failures.
- Invalid security IDs.
- Missing candles.
- Insufficient funds.
- Order rejection.
- Partial fills.
- Duplicate orders.
- Incorrect positions.
- Application restart.
- Dependency installation.
- Memory problems.

# 16. MARKET SESSION, TIMEZONE AND DATA INTEGRITY

Use Asia/Kolkata (IST) consistently for Indian market-session rules and display. Store and compare timestamps consistently, convert explicitly where needed, and handle daylight-independent IST session boundaries, weekends, exchange holidays, special sessions and broker data timestamps.

Do not assume a candle is complete merely because it has arrived. Determine candle completion from its timestamp and configured timeframe. Prevent duplicate signal processing for the same completed candle. For daily strategies, use only completed daily candles and ensure that the current session's incomplete candle is excluded where the strategy requires prior-session values.

Before trading, validate market-data freshness. Stop new entries when data is stale, missing, out of order, duplicated or inconsistent. Do not reuse stale prices for live order decisions. Make the maximum permitted data age configurable and document its units and default.

# 17. LIVE-TRADING SAFETY AND OPERATIONAL LIMITS

In addition to the safeguards above:

1. Require an explicit startup confirmation in the terminal for LIVE mode, in addition to `TRADING_MODE=LIVE` and `LIVE_TRADING_CONFIRMATION=YES`. Do not make LIVE the default.
2. Display the account/environment identity, strategy name, selected instruments, product type, risk limits and order settings before enabling live execution. Never display credentials.
3. Provide a configurable kill switch that blocks new entries immediately. Define how open positions are managed when the kill switch is activated; do not assume that blocking entries automatically closes positions.
4. Do not place orders outside configured trading hours unless a strategy-specific rule explicitly requires it and the broker supports it.
5. Use broker-confirmed order IDs, order status, trade book and positions as the source of truth for live execution.
6. Use idempotency/reconciliation logic to prevent duplicate orders after timeouts, restarts or uncertain responses. Never blindly retry an uncertain order.
7. Enforce a maximum order value/quantity and maximum strategy exposure configurable in `.env`.
8. Do not assume an order acknowledgement means execution. Manage only confirmed filled quantities and prices.
9. For protective exits, verify the actual order state and remaining open quantity. If a protective order cannot be placed or verified, stop new entries and invoke the documented safe recovery procedure.
10. Never promise that stop-loss orders guarantee a maximum loss; gaps, liquidity and slippage can cause worse execution.

# 18. ENVIRONMENT FILE, CREDENTIALS AND DEPLOYMENT SAFETY

The `.env` file is local configuration and must never be committed with real credentials. Use placeholder values in examples. Do not print tokens in startup summaries, exceptions or logs. Do not ask the user to paste credentials into chat or README.

Use only authentication and token-refresh procedures explicitly documented by DhanHQ. Do not invent a refresh flow or assume tokens are permanent. If the user must manually renew a token, document that limitation and fail safely when authentication expires.

The application must clearly distinguish:
- Configuration values supplied by the user.
- Values discovered from verified Dhan instrument data.
- Live broker account values.
- Estimates used for backtesting or paper trading.

Do not silently substitute one category for another.

# 19. TESTING AND ACCEPTANCE CHECKLIST

Perform offline/static checks that do not place orders. Where broker credentials or market data are unavailable, state exactly which checks could not be performed. Do not claim live API integration, backtest validity or execution testing unless it was actually performed.

At minimum, review:
- Syntax and imports.
- Missing or invalid environment variables.
- Strategy signal calculations against hand-worked examples.
- Completed-candle handling and no look-ahead bias.
- Position sizing and risk-limit edge cases.
- Trading-charge calculations and assumptions.
- Instrument validation and invalid-symbol handling.
- Duplicate-signal and duplicate-order protection.
- Order timeout reconciliation.
- Partial-fill and multi-leg recovery.
- Restart reconciliation.
- PAPER/BACKTEST isolation from real order methods.
- LIVE confirmation and kill-switch behavior.
- Data staleness and market-session handling.

For BACKTEST and PAPER, prove by code-path review that real order-placement methods cannot be called. If a test cannot be run because a required dependency, credential, broker permission or dataset is missing, report it as NOT TESTED rather than PASS.

# 20. DEVELOPMENT WORKFLOW

Follow this sequence.

## Phase 1: Understand
- Read the DhanHQ skill.
- Read the strategy-specific prompt.
- Identify all required APIs.
- Identify data limitations, especially historical option data and Greeks.
- Identify the instruments and configurable `.env` variables required by this strategy.
- Explain the planned implementation and any unsupported requirements before coding.

## Phase 2: Design
- Plan configuration.
- Plan strategy calculations.
- Plan risk management.
- Plan order management.
- Plan three execution modes.

## Phase 3: Implement
- Create exactly four files.
- Implement complete strategy logic.
- Implement BACKTEST, PAPER and LIVE.
- Implement configuration validation.
- Implement order safety.
- Implement logging and recovery.

## Phase 4: Review
Review the complete application.

Check:

- All imports.
- All functions.
- All configuration parameters.
- All DhanHQ SDK calls.
- Indicator calculations.
- Entry and exit logic.
- Position sizing.
- Risk limits.
- P&L and charges.
- Order handling.
- Restart recovery.
- LIVE safeguards.
- Memory consumption.

## Phase 5: Validate
Run syntax checks and safe validation.

Do not place live orders during testing.

Verify that:

- BACKTEST never places broker orders.
- PAPER never places real orders.
- LIVE requires explicit confirmation.
- Risk limits are enforced.
- Duplicate orders are prevented.
- Uncertain order submissions are reconciled before retrying.

Finally, show:

1. The four generated files.
2. What each file contains.
3. Installation commands.
4. Backtest command.
5. Paper trading command.
6. Live trading command and safety requirements.

# FINAL INSTRUCTION

Build a complete working application based on the separate strategy-specific prompt.

The common requirements in this master prompt are mandatory for every application.

Do not silently omit requirements.

Do not invent DhanHQ functionality.

Do not claim that the application has been tested against live trading unless it actually has been.

Prioritize capital protection, correct calculations, execution safety, configuration flexibility, low memory consumption and maintainable code.

create env.example with env exact values without api keys and secret values 
add gitignore file

readme should have also all the step for running in local , aws lightsail vm or dhan cloud step by step 
```
