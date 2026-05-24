# Data Processing Guide for US Corn Futures and US Crude Oil Futures

This document explains the full data processing workflow used in the first stage of this project. It is written for teammates who will later work on modeling, backtesting, and validation. The corresponding script is `process_futures_data.py` in the project root. Raw data is stored in `raw_data/`, and processed outputs are stored in `processed_data/`.

## 1. Processing Goal

We start with four daily continuation futures datasets:

| File | Meaning | Asset |
| --- | --- | --- |
| `CLc1.xlsx` | WTI Crude Oil front-month continuation price | Crude Oil |
| `CLc2.xlsx` | WTI Crude Oil second-month continuation price | Crude Oil |
| `Cc1.xlsx` | Corn front-month continuation price | Corn |
| `Cc2.xlsx` | Corn second-month continuation price | Corn |

Definitions:

- `CL` means WTI Crude Oil Futures, quoted in USD/barrel.
- `C` means US Corn Futures, quoted in USD/bushel.
- `c1` means the front contract continuation price.
- `c2` means the second contract continuation price.

The script creates two core series:

1. `ratio-adjusted log price`
   - Used for unit root tests, cointegration tests, TVECM, and other level-based modeling.
   - The purpose is to construct a smooth price level series that does not jump simply because the futures contract rolls.

2. `rolled log return`
   - Used for realistic strategy PnL backtesting.
   - The purpose is to calculate the return of the contract we actually hold, without treating the price gap between old and new contracts as a real trading return.

Both series use the same roll dates. Therefore, in theory:


$$rolled\_log\_return_t ~= log\_ratio\_adjusted\_price_t - log\_ratio\_adjusted\_price_{t-1}$$


The script checks this relationship in the QA report.

## 2. Raw Data Loading and Cleaning

For each Excel file, the script only uses two columns:

| Raw Column | Processed Field | Meaning |
| --- | --- | --- |
| `Exchange Date` | `date` | Trading date |
| `Close` | `close` | Closing price |

Cleaning steps:

1. Convert `Exchange Date` into a normalized daily date.
2. Convert `Close` into a numeric value.
3. Drop rows where either `date` or `close` is missing.
4. Check for duplicate dates. If duplicates exist, the script raises an error because one trading date should not have two closing prices.
5. Sort the data by date in ascending order.
6. Record QA information, including raw row count, valid row count, date range, missing value count, duplicate date count, and non-positive price count.

Important note: the Corn data is already in decimal USD/bushel format, such as `2.0075`. Therefore, the script does not divide Corn prices by 100.

After cleaning, each asset is built from the intersection of its own `c1` and `c2` dates:

```text
CL: common dates between CLc1 and CLc2
C : common dates between Cc1 and Cc2
```

This ensures that both the front and second contract prices are available on every date used for roll ratio calculations.

## 3. Contract and Roll Date Definitions

Let the asset be:

```text
a in {CL, C}
```

where:

```text
CL = WTI Crude Oil Futures
C  = Corn Futures
```

For each asset `a`, we have two continuation prices:


$$P^{a,1}_t = c1\_close\_for\_asset\_a\_on\_date_t$$
$$P^{a,2}_t = c2\_close\_for\_asset\_a\_on\_date_t$$


For example:


$$P^{CL,1}_t = CLc1_t$$
$$P^{CL,2}_t = CLc2_t$$
$$P^{C,1}_t  = Cc1_t$$
$$P^{C,2}_t  = Cc2_t$$


### 3.1 CL Contract Months

WTI Crude Oil has contracts for every calendar month:

```text
Jan, Feb, Mar, Apr, May, Jun, Jul, Aug, Sep, Oct, Nov, Dec
```

The script estimates the last trading date for CL as:


$E^{CL}_j$ = the 3rd trading day before the 25th calendar day
           of the month before the delivery month


Here, a "trading day" is not simply Monday to Friday. It is a date that actually exists in the input data. This naturally handles holidays, exchange closures, and missing calendar dates.

### 3.2 Corn Contract Months

Corn uses the main contract months:

```text
March, May, July, September, December
```

These correspond to:

```text
H, K, N, U, Z
```

The script estimates the last trading date for Corn as:


$E^{C}_j$ = the last trading day before the 15th calendar day
          of the contract month


Again, trading days are based on actual dates available in the input data.

### 3.3 Roll Date

Let:


$E^a_j$ = the estimated last trading date of contract j for asset a
$R^a_j$ = the roll date of contract j for asset a


The roll rule is:


$R^a_j$ = the 5th asset trading day before $E^a_j$


In plain language, we roll at the close five trading days before the contract's estimated last trading date:

```text
At the close of the roll date:
sell the old front contract
buy the new second contract
```

The script only creates roll events whose anchor dates fall inside the available data range. This prevents incorrect future roll events from being generated at the end of the dataset.

## 4. Active Contract Definition

We do not always use `c1`, and we do not always use `c2`. Instead, we define the actually held contract based on the roll state.

Suppose a roll date is `R_j`, and the old contract's last trading date is `E_j`.

The active source is defined as:

```text
t <= R_j:
    active_source = c1

R_j < t <= E_j:
    active_source = c2

t > E_j:
    active_source = c1
```

Interpretation:

- On the roll date itself, we still hold the old front contract during the trading day, so the active source remains `c1`.
- After the roll date close, we hold the contract that used to be the second contract, so the active source is `c2` until the old contract expires.
- After the old contract expires, the contract we bought becomes the new front contract, so the active source returns to `c1`.

Therefore, the active raw price is:


$P^{a,raw}_t$ =
    $P^{a,1}_t$, if active_source_t = c1
    $P^{a,2}_t$, if active_source_t = c2


This definition is important. For example, CL had a negative front-month price on `2020-04-20`, where `CLc1 = -37.63`. If we directly took the log of `CLc1`, the series would break. Under our roll rule, however, the active contract on that date is `CLc2`, so the active raw price is `CLc2 = 20.43`, and we do not take the log of the negative front-month price.

## 5. Ratio-Adjusted Price

The ratio-adjusted price is used for modeling price levels. It is not meant to simulate actual PnL. Its purpose is to construct a smooth series across futures rolls.

### 5.1 Roll Ratio

On roll date `R_j`, we observe both the old and new contract prices:


old price = $P^{a,1}_{R_j}$
new price = $P^{a,2}_{R_j}$


The roll ratio is:


$$q^a_j = P^{a,2}_{R_j} / P^{a,1}_{R_j}$$


In the output:

```text
roll_ratio = new_close_c2 / old_close_c1
```

Example:

```text
old price = 70
new price = 73.5
q = 73.5 / 70 = 1.05
```

Multiplying the old historical prices before the roll date by `1.05` makes the old contract connect smoothly to the new contract at the roll date.

### 5.2 Cumulative Adjustment Factor

For any date `t`, we multiply all future roll ratios:


$$A^a_t = product(q^a_j\ for\ all\ j\ where\ t <= R^a_j)$$


Interpretation:

- Older dates have more future rolls ahead of them, so they receive more ratio adjustments.
- Later dates have fewer future rolls ahead of them, so their adjustment factor is closer to 1.

The final ratio-adjusted price is:


$$P^{a,RA}_t = P^{a,raw}_t * A^a_t$$


where:

- $P^{a,RA}_t$ is the ratio-adjusted price.
- $P^{a,raw}_t$ is the raw price of the active contract.
- $A^a_t$ is the cumulative ratio adjustment factor.

Then we take the log:

$$x^a_t = log(P^{a,RA}_t)$$


In the output:


ratio_adjusted_price     = $P^{a,RA}_t$
log_ratio_adjusted_price = $x^a_t$


## 6. Rolled Log Return

The rolled return is used for backtesting. The core principle is:

```text
Only calculate the price change of the actual contract being held.
Do not treat the price gap between old and new contracts as a return.
```

### 6.1 Normal Trading Days

If there is no special contract transition between `t-1` and `t`, the return is:


$$r^a_t = log(P^{a,held}_t / P^{a,held}_{t-1})$$


where `P^{a,held}` is the price of the contract actually held.

### 6.2 On the Roll Date

The roll is executed at the close of the roll date. During the trading day, we still hold the old front contract.

Therefore:


$$r^a_{R_j} = log(P^{a,1}_{R_j} / P^{a,1}_{previous trading day})$$


The trade happens after the close:

```text
sell c1
buy c2
```

### 6.3 First Day After the Roll

After the roll date close, we hold the new contract, which was `c2` on the roll date.

Therefore, on the first trading day after the roll:


$$r^a_{R_j+1} = log(P^{a,2}_{R_j+1} / P^{a,2}_{R_j})$$


We must not calculate:


$$log(P^{a,2}_{R_j} / P^{a,1}_{R_j})$$


That value is the same-day price gap between the new and old contracts. It is a roll gap, not a real trading return.

### 6.4 When c2 Becomes the New c1

After the old front contract expires, the contract we bought becomes the new front contract.

Example for Corn:

```text
Before roll:
Cc1 = July contract
Cc2 = September contract

After roll:
we hold the September contract

After July expires:
Cc1 = September contract
Cc2 = December contract
```

Although the data label changes from `c2` to `c1`, the actual contract is still the same September contract. Therefore, the return on that label switch date should be:


$$r^a_t = log(P^{a,1}_t / P^{a,2}_{t-1})$$


This is not a roll gap, because $P^{a,2}_{t-1}$ and $P^{a,1}_t$ refer to the same actual futures contract on two adjacent trading dates.

In the detail output, these dates are marked with:

```text
is_label_switch_date = True
```

## 7. Why the Ratio-Adjusted Log Price and Rolled Return Should Match

If the ratio-adjusted price and rolled return use the same roll rule, then:


$$r^a_t ~= x^a_t - x^a_{t-1}$$


where:


$$x^a_t = log(P^{a,RA}_t)$$


Intuition:

- Ratio adjustment removes the artificial price gap caused by rolling from one contract to another.
- Rolled return avoids counting that same gap as a trading return.
- Both methods are designed to exclude the roll gap.

The script calculates:


$$abs(rolled\_log\_return - diff(log\_ratio\_adjusted\_price))$$


If the error is larger than `1e-9`, the date is written into `qa_report.json`.

Current results:

```text
CL max error ~= 3.32e-15
C  max error ~= 1.87e-15
```

These are floating-point errors only, so the two series are consistent.

## 8. Output Files

All outputs are stored in `processed_data/`.

### 8.1 `futures_processed_wide.csv`

This is the main wide-format dataset for later modeling and strategy research.

Current date range:

```text
2000-01-04 to 2025-12-31
```

Current row count:

```text
6532
```

Fields:

| Field | Meaning |
| --- | --- |
| `date` | Trading date |
| `CL_ratio_adjusted_price` | CL ratio-adjusted price |
| `CL_log_ratio_adjusted_price` | CL ratio-adjusted log price |
| `CL_rolled_log_return` | CL rolled log return |
| `C_ratio_adjusted_price` | Corn ratio-adjusted price |
| `C_log_ratio_adjusted_price` | Corn ratio-adjusted log price |
| `C_rolled_log_return` | Corn rolled log return |

Recommended use:

- For cointegration, unit root tests, and TVECM: use `*_log_ratio_adjusted_price`.
- For daily returns and PnL backtesting: use `*_rolled_log_return`.

### 8.2 `CL_processed_detail.csv` and `C_processed_detail.csv`

These are asset-level detail files used for validation and debugging.

Fields:

| Field | Meaning |
| --- | --- |
| `date` | Date |
| `c1_close` | c1 close price |
| `c2_close` | c2 close price |
| `active_source` | Active contract label, either `c1` or `c2` |
| `is_roll_date` | Whether the date is a roll date |
| `is_label_switch_date` | Whether the held contract changes label from `c2` to `c1` |
| `active_raw_price` | Raw price of the active contract |
| `adjustment_factor` | Cumulative ratio adjustment factor |
| `ratio_adjusted_price` | Ratio-adjusted price |
| `log_ratio_adjusted_price` | Ratio-adjusted log price |
| `rolled_log_return` | Rolled log return |

### 8.3 `roll_calendar.csv`

This is the audit table for all roll events.

Fields:

| Field | Meaning |
| --- | --- |
| `asset` | Asset, either `CL` or `C` |
| `contract_month` | Contract month |
| `last_trading_date` | Estimated last trading date |
| `roll_date` | 5th trading day before the estimated last trading date |
| `old_close_c1` | Old front contract price on the roll date |
| `new_close_c2` | New second contract price on the roll date |
| `roll_ratio` | `new_close_c2 / old_close_c1` |

Current roll counts:

```text
CL: 312
C : 130
Total: 442
```

### 8.4 `qa_report.json`

This is the quality assurance report. It contains:

- Raw and valid row counts for each input file.
- Date ranges.
- Missing value counts.
- Duplicate date counts.
- Non-positive price counts.
- Active non-positive price counts for each asset.
- Consistency check between rolled return and adjusted log price differences.
- Output file row counts and date ranges.

Important current QA result:

```text
CLc1.xlsx contains a non-positive price on 2020-04-20: -37.63
but CL active_nonpositive_count = 0
```

This means the raw front-month crude oil price was negative on that date, but under our roll rule the active contract was not `CLc1`, so the final active price and log price did not use the negative price.

## 9. How to Reproduce the Outputs

Run the following command from the project root:

```powershell
& 'C:\Users\user\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe' .\process_futures_data.py
```

The script reads:

```text
raw_data/CLc1.xlsx
raw_data/CLc2.xlsx
raw_data/Cc1.xlsx
raw_data/Cc2.xlsx
```

Then it overwrites:

```text
processed_data/futures_processed_wide.csv
processed_data/CL_processed_detail.csv
processed_data/C_processed_detail.csv
processed_data/roll_calendar.csv
processed_data/qa_report.json
```

## 10. Important Limitations

1. The roll calendar is based on the simplified project rule and adjusted using actual dates in the input data. It is not a fully manual, contract-by-contract CME official last trading date audit.
2. This processing step only creates price and return series. It does not include transaction costs, bid-ask spread, slippage, contract multipliers, margin, or position sizing.
3. `rolled_log_return` is a log return, not a simple return. If simple returns are needed:

```text
simple_return_t = exp(rolled_log_return_t) - 1
```

4. The wide table uses dates common to both CL and Corn, so it starts on `2000-01-04`, not Corn's own first date of `2000-01-03`.
5. If the raw data is replaced or extended, rerun the script and check `qa_report.json` first. Pay special attention to duplicate dates, active non-positive prices, and return consistency errors.
