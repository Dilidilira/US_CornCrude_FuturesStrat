from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "raw_data"
OUT_DIR = ROOT / "processed_data"

ASSETS = {
    "CL": {
        "c1_file": "CLc1.xlsx",
        "c2_file": "CLc2.xlsx",
        "contract_months": tuple(range(1, 13)),
        "last_trade_rule": "cl",
    },
    "C": {
        "c1_file": "Cc1.xlsx",
        "c2_file": "Cc2.xlsx",
        "contract_months": (3, 5, 7, 9, 12),
        "last_trade_rule": "corn",
    },
}


def read_price_file(path: Path) -> tuple[pd.DataFrame, dict]:
    raw = pd.read_excel(path, engine="openpyxl")
    if "Exchange Date" not in raw.columns or "Close" not in raw.columns:
        raise ValueError(f"{path.name} must contain Exchange Date and Close columns")

    parsed = raw.copy()
    parsed["date"] = pd.to_datetime(parsed["Exchange Date"], errors="coerce").dt.normalize()
    parsed["close"] = pd.to_numeric(parsed["Close"], errors="coerce")

    null_mask = parsed["date"].isna() | parsed["close"].isna()
    clean = parsed.loc[~null_mask, ["date", "close"]].copy()
    duplicate_dates = int(clean["date"].duplicated().sum())
    if duplicate_dates:
        duplicated = clean.loc[clean["date"].duplicated(), "date"].dt.strftime("%Y-%m-%d").tolist()
        raise ValueError(f"{path.name} has duplicate dates: {duplicated[:10]}")

    clean = clean.sort_values("date").set_index("date")
    nonpositive = clean.loc[clean["close"] <= 0, "close"]

    stats = {
        "file": path.name,
        "rows_raw": int(len(raw)),
        "rows_used": int(len(clean)),
        "date_min": clean.index.min().strftime("%Y-%m-%d"),
        "date_max": clean.index.max().strftime("%Y-%m-%d"),
        "null_date_or_close_rows": int(null_mask.sum()),
        "duplicate_dates": duplicate_dates,
        "close_min": float(clean["close"].min()),
        "close_max": float(clean["close"].max()),
        "nonpositive_count": int(len(nonpositive)),
        "nonpositive_sample": [
            {"date": idx.strftime("%Y-%m-%d"), "close": float(value)}
            for idx, value in nonpositive.head(20).items()
        ],
    }
    return clean, stats


def previous_month(year: int, month: int) -> tuple[int, int]:
    if month == 1:
        return year - 1, 12
    return year, month - 1


def nth_trading_day_before(trading_days: pd.DatetimeIndex, anchor: pd.Timestamp, n: int) -> pd.Timestamp | None:
    candidates = trading_days[trading_days < anchor]
    if len(candidates) < n:
        return None
    return candidates[-n]


def generate_roll_calendar(asset: str, cfg: dict, prices: pd.DataFrame) -> pd.DataFrame:
    trading_days = pd.DatetimeIndex(prices.index).sort_values()
    start = trading_days.min()
    end = trading_days.max()
    rows: list[dict] = []

    for year in range(start.year, end.year + 2):
        for month in cfg["contract_months"]:
            contract_month = pd.Timestamp(year=year, month=month, day=1)

            if cfg["last_trade_rule"] == "cl":
                anchor_year, anchor_month = previous_month(year, month)
                anchor = pd.Timestamp(year=anchor_year, month=anchor_month, day=25)
                if anchor > end:
                    continue
                last_trade = nth_trading_day_before(trading_days, anchor, 3)
            elif cfg["last_trade_rule"] == "corn":
                anchor = pd.Timestamp(year=year, month=month, day=15)
                if anchor > end:
                    continue
                last_trade = nth_trading_day_before(trading_days, anchor, 1)
            else:
                raise ValueError(f"Unknown rule for {asset}: {cfg['last_trade_rule']}")

            if last_trade is None or last_trade < start or last_trade > end:
                continue

            expiry_pos = trading_days.get_indexer([last_trade])[0]
            if expiry_pos < 5:
                continue
            roll_date = trading_days[expiry_pos - 5]
            if roll_date < start or roll_date > end:
                continue

            old_close = float(prices.loc[roll_date, "c1_close"])
            new_close = float(prices.loc[roll_date, "c2_close"])
            if old_close <= 0 or new_close <= 0:
                continue

            rows.append(
                {
                    "asset": asset,
                    "contract_month": contract_month.strftime("%Y-%m"),
                    "last_trading_date": last_trade,
                    "roll_date": roll_date,
                    "old_close_c1": old_close,
                    "new_close_c2": new_close,
                    "roll_ratio": new_close / old_close,
                }
            )

    calendar = pd.DataFrame(rows)
    if calendar.empty:
        raise ValueError(f"No roll calendar rows generated for {asset}")

    calendar = calendar.drop_duplicates(subset=["asset", "contract_month"])
    calendar = calendar.sort_values("roll_date").reset_index(drop=True)
    return calendar


def build_asset_series(asset: str, prices: pd.DataFrame, roll_calendar: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    detail = prices.copy()
    detail["active_source"] = "c1"
    detail["is_roll_date"] = False
    detail["is_label_switch_date"] = False

    roll_dates = set(pd.to_datetime(roll_calendar["roll_date"]))
    for row in roll_calendar.itertuples(index=False):
        roll_date = pd.Timestamp(row.roll_date)
        last_trade = pd.Timestamp(row.last_trading_date)
        detail.loc[detail.index == roll_date, "is_roll_date"] = True
        detail.loc[(detail.index > roll_date) & (detail.index <= last_trade), "active_source"] = "c2"

        later_dates = detail.index[detail.index > last_trade]
        if len(later_dates):
            detail.loc[later_dates[0], "is_label_switch_date"] = True

    detail["active_raw_price"] = np.where(
        detail["active_source"].eq("c1"), detail["c1_close"], detail["c2_close"]
    )

    adjustment = pd.Series(1.0, index=detail.index, dtype="float64")
    for row in roll_calendar.itertuples(index=False):
        roll_date = pd.Timestamp(row.roll_date)
        adjustment.loc[adjustment.index <= roll_date] *= float(row.roll_ratio)

    detail["adjustment_factor"] = adjustment
    detail["ratio_adjusted_price"] = detail["active_raw_price"] * detail["adjustment_factor"]
    detail["log_ratio_adjusted_price"] = np.where(
        detail["ratio_adjusted_price"] > 0, np.log(detail["ratio_adjusted_price"]), np.nan
    )

    returns = [np.nan]
    index = detail.index
    for i in range(1, len(detail)):
        current_date = index[i]
        previous_date = index[i - 1]
        current_source = detail.at[current_date, "active_source"]
        previous_source = detail.at[previous_date, "active_source"]

        if previous_date in roll_dates and current_source == "c2":
            previous_price = detail.at[previous_date, "c2_close"]
            current_price = detail.at[current_date, "c2_close"]
        else:
            previous_price = detail.at[previous_date, f"{previous_source}_close"]
            current_price = detail.at[current_date, f"{current_source}_close"]

        if previous_price > 0 and current_price > 0:
            returns.append(float(np.log(current_price / previous_price)))
        else:
            returns.append(np.nan)

    detail["rolled_log_return"] = returns

    log_diff = detail["log_ratio_adjusted_price"].diff()
    comparable = detail[["rolled_log_return"]].join(log_diff.rename("log_ra_diff")).dropna()
    comparable["abs_error"] = (comparable["rolled_log_return"] - comparable["log_ra_diff"]).abs()
    bad = comparable[comparable["abs_error"] > 1e-9]

    nonpositive_active = detail.loc[detail["active_raw_price"] <= 0, ["active_source", "active_raw_price"]]
    qa = {
        "asset": asset,
        "rows": int(len(detail)),
        "date_min": detail.index.min().strftime("%Y-%m-%d"),
        "date_max": detail.index.max().strftime("%Y-%m-%d"),
        "roll_count": int(len(roll_calendar)),
        "active_nonpositive_count": int(len(nonpositive_active)),
        "active_nonpositive_sample": [
            {
                "date": idx.strftime("%Y-%m-%d"),
                "active_source": str(row["active_source"]),
                "active_raw_price": float(row["active_raw_price"]),
            }
            for idx, row in nonpositive_active.head(20).iterrows()
        ],
        "return_vs_log_ra_diff_max_abs_error": float(comparable["abs_error"].max())
        if len(comparable)
        else None,
        "return_vs_log_ra_diff_bad_count": int(len(bad)),
        "return_vs_log_ra_diff_bad_sample": [
            {
                "date": idx.strftime("%Y-%m-%d"),
                "rolled_log_return": float(row["rolled_log_return"]),
                "log_ra_diff": float(row["log_ra_diff"]),
                "abs_error": float(row["abs_error"]),
            }
            for idx, row in bad.head(20).iterrows()
        ],
    }
    return detail, qa


def prepare_asset(asset: str, cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    c1, c1_stats = read_price_file(RAW_DIR / cfg["c1_file"])
    c2, c2_stats = read_price_file(RAW_DIR / cfg["c2_file"])

    prices = c1.rename(columns={"close": "c1_close"}).join(
        c2.rename(columns={"close": "c2_close"}), how="inner"
    )
    prices = prices.sort_index()

    roll_calendar = generate_roll_calendar(asset, cfg, prices)
    detail, asset_qa = build_asset_series(asset, prices, roll_calendar)

    qa = {
        "input_files": {cfg["c1_file"]: c1_stats, cfg["c2_file"]: c2_stats},
        "asset_summary": asset_qa,
    }
    return detail, roll_calendar, qa


def write_outputs(details: dict[str, pd.DataFrame], calendars: dict[str, pd.DataFrame], qa: dict) -> None:
    OUT_DIR.mkdir(exist_ok=True)

    calendar = pd.concat(calendars.values(), ignore_index=True)
    calendar_out = calendar.copy()
    for col in ("last_trading_date", "roll_date"):
        calendar_out[col] = pd.to_datetime(calendar_out[col]).dt.strftime("%Y-%m-%d")
    calendar_out.to_csv(OUT_DIR / "roll_calendar.csv", index=False)

    wide_parts = []
    for asset, detail in details.items():
        out = detail.copy()
        out.index.name = "date"
        out_reset = out.reset_index()
        out_reset["date"] = pd.to_datetime(out_reset["date"]).dt.strftime("%Y-%m-%d")
        out_reset.to_csv(OUT_DIR / f"{asset}_processed_detail.csv", index=False)

        wide = detail[
            ["ratio_adjusted_price", "log_ratio_adjusted_price", "rolled_log_return"]
        ].rename(
            columns={
                "ratio_adjusted_price": f"{asset}_ratio_adjusted_price",
                "log_ratio_adjusted_price": f"{asset}_log_ratio_adjusted_price",
                "rolled_log_return": f"{asset}_rolled_log_return",
            }
        )
        wide_parts.append(wide)

    wide_df = pd.concat(wide_parts, axis=1, join="inner").sort_index()
    wide_df.index.name = "date"
    wide_out = wide_df.reset_index()
    wide_out["date"] = pd.to_datetime(wide_out["date"]).dt.strftime("%Y-%m-%d")
    wide_out.to_csv(OUT_DIR / "futures_processed_wide.csv", index=False)

    qa["outputs"] = {
        "futures_processed_wide.csv": {
            "rows": int(len(wide_df)),
            "date_min": wide_df.index.min().strftime("%Y-%m-%d"),
            "date_max": wide_df.index.max().strftime("%Y-%m-%d"),
        },
        "roll_calendar.csv": {"rows": int(len(calendar_out))},
        "detail_files": {asset: {"rows": int(len(detail))} for asset, detail in details.items()},
    }
    with (OUT_DIR / "qa_report.json").open("w", encoding="utf-8") as f:
        json.dump(qa, f, ensure_ascii=False, indent=2)


def main() -> None:
    details: dict[str, pd.DataFrame] = {}
    calendars: dict[str, pd.DataFrame] = {}
    qa: dict = {
        "method": {
            "roll_rule": "Roll 5 asset trading days before estimated last trading date",
            "calendar_basis": "Input data trading dates after c1/c2 close intersection",
            "outputs": "Research wide table, asset detail tables, roll calendar, QA report",
        }
    }

    for asset, cfg in ASSETS.items():
        detail, calendar, asset_qa = prepare_asset(asset, cfg)
        details[asset] = detail
        calendars[asset] = calendar
        qa[asset] = asset_qa

    write_outputs(details, calendars, qa)


if __name__ == "__main__":
    main()
