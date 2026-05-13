import os
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, text
from urllib.parse import quote_plus

warnings.filterwarnings("ignore")

# Prophet import with helpful error message
try:
    from prophet import Prophet
    from prophet.diagnostics import cross_validation, performance_metrics
    PROPHET_AVAILABLE = True
except ImportError:
    PROPHET_AVAILABLE = False
    print("""
  ✗ Prophet not installed.
  Run in CMD:  pip install prophet
  Then re-run this script.
  Note: Prophet requires a C++ compiler. If pip install fails:
    1. Install Visual Studio Build Tools from:
       https://visualstudio.microsoft.com/visual-cpp-build-tools/
    2. Then: pip install prophet
    """)

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

DB_CONFIG = {
    "host":     "localhost",
    "port":     5432,
    "database": "blood_bank_dw",
    "user":     "postgres",
    "password": "Zain60180",      
}
ENGINE = create_engine(
    f"postgresql+psycopg2://{DB_CONFIG['user']}:{quote_plus(DB_CONFIG['password'])}"
    f"@{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['database']}",
    echo=False, pool_pre_ping=True,
)
SCHEMA     = "blood_bank"
OUTPUT_DIR = "./data/forecasts"
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Forecast horizon: 30 days ahead
FORECAST_DAYS = 30

# Training cutoff: use first 18 months to train, last 6 months to evaluate
TRAIN_END   = date(2024, 6, 30)
EVAL_START  = date(2024, 7,  1)
EVAL_END    = date(2024, 12, 31)
FUTURE_END  = EVAL_END + timedelta(days=FORECAST_DAYS)

# ─────────────────────────────────────────────────────────────────────────────
# PAKISTANI PUBLIC HOLIDAYS  (passed to Prophet as known holidays)
# Prophet uses these to model holiday effects on demand
# ─────────────────────────────────────────────────────────────────────────────

def build_pakistan_holidays() -> pd.DataFrame:
    """
    Prophet expects a DataFrame with columns: holiday, ds (date), lower_window, upper_window
    lower/upper_window defines how many days before/after the holiday are affected.
    """
    holidays_list = [
        # 2023
        ("Pakistan Day",            "2023-03-23", 0, 1),
        ("Eid ul-Fitr",             "2023-04-21", -1, 2),
        ("Labour Day",              "2023-05-01", 0, 0),
        ("Eid ul-Adha",             "2023-06-28", -1, 2),
        ("Independence Day",        "2023-08-14", 0, 1),
        ("Eid Milad-un-Nabi",       "2023-09-27", 0, 1),
        ("Iqbal Day",               "2023-11-09", 0, 0),
        ("Quaid-e-Azam Day",        "2023-12-25", 0, 0),
        # 2024
        ("Pakistan Day",            "2024-03-23", 0, 1),
        ("Eid ul-Fitr",             "2024-04-10", -1, 2),
        ("Labour Day",              "2024-05-01", 0, 0),
        ("Eid ul-Adha",             "2024-06-16", -1, 2),
        ("Independence Day",        "2024-08-14", 0, 1),
        ("Eid Milad-un-Nabi",       "2024-09-15", 0, 1),
        ("Iqbal Day",               "2024-11-09", 0, 0),
        ("Quaid-e-Azam Day",        "2024-12-25", 0, 0),
    ]
    rows = []
    for name, ds, lw, uw in holidays_list:
        rows.append({"holiday": name, "ds": pd.to_datetime(ds),
                     "lower_window": lw, "upper_window": uw})
    return pd.DataFrame(rows)


PAKISTAN_HOLIDAYS = build_pakistan_holidays()

# ─────────────────────────────────────────────────────────────────────────────
# FETCH TRAINING DATA FROM WAREHOUSE
# ─────────────────────────────────────────────────────────────────────────────

def fetch_transfusion_history() -> pd.DataFrame:
    """
    Pull daily aggregated transfusion volumes from the fact table.
    This is the time series Prophet will learn from.
    Returns one row per (date, facility_key, blood_type_key, component_key).
    """
    sql = """
        SELECT
            d.full_date                    AS ds,
            fi.facility_key,
            fi.blood_type_key,
            fi.component_key,
            fi.units_transfused            AS y,
            d.is_ramadan,
            d.is_dengue_peak,
            d.is_monsoon_season,
            d.is_eid_travel_period,
            f.facility_code,
            f.facility_name,
            bt.short_code                  AS blood_type,
            c.component_code
        FROM fact_blood_inventory fi
        JOIN dim_date       d   ON fi.date_key       = d.date_key
        JOIN dim_facility   f   ON fi.facility_key   = f.facility_key
        JOIN dim_blood_type bt  ON fi.blood_type_key = bt.blood_type_key
        JOIN dim_component  c   ON fi.component_key  = c.component_key
        WHERE f.scd_is_current = TRUE
        ORDER BY fi.facility_key, fi.blood_type_key, fi.component_key, d.full_date
    """
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        df = pd.read_sql(sql, conn)
    df["ds"] = pd.to_datetime(df["ds"])
    print(f"    Fetched {len(df):,} rows of transfusion history")
    return df


# ─────────────────────────────────────────────────────────────────────────────
# TRAIN PROPHET MODEL FOR ONE COMBINATION
# ─────────────────────────────────────────────────────────────────────────────

def train_forecast_one(series_df: pd.DataFrame,
                       facility_code: str,
                       blood_type: str,
                       component_code: str) -> dict:
    """
    Train a Prophet model on one (facility × blood_type × component) series.
    Returns dict with: forecasts DataFrame + accuracy metrics.
    """
    # Prophet needs columns: ds (datetime), y (numeric target)
    train = series_df[series_df["ds"] <= pd.Timestamp(TRAIN_END)][["ds", "y",
            "is_ramadan", "is_dengue_peak", "is_monsoon_season", "is_eid_travel_period"]].copy()
    train["y"] = train["y"].clip(lower=0)   # no negative transfusions

    if len(train) < 60:
        # Not enough data for Prophet — use simple moving average fallback
        avg     = float(train["y"].mean()) if len(train) > 0 else 0.0
        return {"method": "moving_average", "avg_daily": avg,
                "forecast_30d": round(avg * FORECAST_DAYS, 1),
                "mae": None, "rmse": None}

    # Add binary regressors for Pakistani seasonality
    # Prophet treats these as additional predictors alongside its base trend
    model = Prophet(
        yearly_seasonality  = True,
        weekly_seasonality  = True,
        daily_seasonality   = False,
        seasonality_mode    = "multiplicative",  # demand multiplies (not adds) in peaks
        holidays            = PAKISTAN_HOLIDAYS,
        changepoint_prior_scale   = 0.05,   # conservative — blood demand is stable
        seasonality_prior_scale   = 10.0,
        interval_width      = 0.80,
    )

    # Add Pakistani seasonality as custom regressors
    model.add_regressor("is_ramadan",       standardize=False)
    model.add_regressor("is_dengue_peak",   standardize=False)
    model.add_regressor("is_monsoon_season",standardize=False)
    model.add_regressor("is_eid_travel_period", standardize=False)

    # Suppress Prophet's verbose output
    import logging
    logging.getLogger("prophet").setLevel(logging.WARNING)
    logging.getLogger("cmdstanpy").setLevel(logging.WARNING)

    # Fit
    model.fit(train)

    # Build future DataFrame: eval period + 30 days ahead
    future_dates = pd.date_range(
        start=pd.Timestamp(EVAL_START),
        end=pd.Timestamp(FUTURE_END),
        freq="D"
    )
    future = pd.DataFrame({"ds": future_dates})

    # Add regressor values for future dates
    def flag(d, ranges):
        return int(any(s <= d.date() <= e for s, e in ranges))

    ramadan_ranges = [(date(2024, 3, 11), date(2024, 4, 9))]
    dengue_ranges  = [(date(2024, 8, 1),  date(2024, 10, 31))]
    monsoon_ranges = [(date(2024, 7, 1),  date(2024, 10, 31))]
    eid_dates_2024 = [date(2024, 4, 10), date(2024, 6, 16)]

    future["is_ramadan"]           = future["ds"].apply(lambda d: flag(d, ramadan_ranges))
    future["is_dengue_peak"]       = future["ds"].apply(lambda d: flag(d, dengue_ranges))
    future["is_monsoon_season"]    = future["ds"].apply(lambda d: flag(d, monsoon_ranges))
    future["is_eid_travel_period"] = future["ds"].apply(
        lambda d: int(any(abs((d.date() - e).days) <= 3 for e in eid_dates_2024))
    )

    forecast = model.predict(future)

    # Clip negative forecasts to 0 (demand can't be negative)
    forecast["yhat"]       = forecast["yhat"].clip(lower=0)
    forecast["yhat_lower"] = forecast["yhat_lower"].clip(lower=0)
    forecast["yhat_upper"] = forecast["yhat_upper"].clip(lower=0)

    # Evaluate on eval period (Jul-Dec 2024) if actual data available
    eval_actual = series_df[
        (series_df["ds"] >= pd.Timestamp(EVAL_START)) &
        (series_df["ds"] <= pd.Timestamp(EVAL_END))
    ][["ds","y"]].copy()

    mae, rmse = None, None
    if len(eval_actual) > 0:
        merged = eval_actual.merge(
            forecast[["ds","yhat"]], on="ds", how="inner"
        )
        if len(merged) > 0:
            errors = merged["y"] - merged["yhat"]
            mae    = round(float(errors.abs().mean()), 3)
            rmse   = round(float(np.sqrt((errors**2).mean())), 3)

    # 30-day forecast sum (last 30 rows = Nov 26 – Dec 25 2024 or future)
    forecast_rows  = forecast[forecast["ds"] > pd.Timestamp(EVAL_END)]
    forecast_30d   = round(float(forecast_rows["yhat"].head(FORECAST_DAYS).sum()), 1)

    return {
        "method":       "prophet",
        "model":        model,
        "forecast_df":  forecast[["ds","yhat","yhat_lower","yhat_upper",
                                   "trend","weekly","yearly"]],
        "forecast_30d": forecast_30d,
        "mae":          mae,
        "rmse":         rmse,
    }


# ─────────────────────────────────────────────────────────────────────────────
# RUN ALL MODELS AND UPDATE WAREHOUSE
# ─────────────────────────────────────────────────────────────────────────────

def run_all_forecasts(history_df: pd.DataFrame):
    """
    Train one model per unique (facility × blood_type × component) combination.
    Update demand_forecast_30d in fact_blood_inventory.
    Save all model outputs and accuracy metrics.
    """
    combos = history_df[["facility_key","blood_type_key","component_key",
                          "facility_code","blood_type","component_code"]
                        ].drop_duplicates()

    print(f"\n  Training {len(combos)} Prophet models...")
    print(f"  (one per facility × blood type × component combination)\n")

    all_metrics    = []
    all_forecasts  = []
    update_records = []   # for SQL UPDATE of demand_forecast_30d

    for idx, row in combos.iterrows():
        fac_key   = row["facility_key"]
        bt_key    = row["blood_type_key"]
        comp_key  = row["component_key"]
        fac_code  = row["facility_code"]
        bt        = row["blood_type"]
        comp      = row["component_code"]

        label = f"{fac_code} | {bt} | {comp}"

        # Get this combination's time series
        mask   = (
            (history_df["facility_key"]   == fac_key)  &
            (history_df["blood_type_key"] == bt_key)   &
            (history_df["component_key"]  == comp_key)
        )
        series = history_df[mask].copy()

        try:
            result = train_forecast_one(series, fac_code, bt, comp)
            method = result["method"]
            f30d   = result["forecast_30d"]
            mae    = result.get("mae")
            rmse   = result.get("rmse")

            status = "✓"
            if method == "prophet" and mae is not None:
                status_detail = f"MAE={mae:.2f}  RMSE={rmse:.2f}  Forecast30d={f30d:.0f}"
            else:
                status_detail = f"method={method}  Forecast30d={f30d:.0f}"

            # Collect for bulk SQL update
            update_records.append({
                "facility_key":   int(fac_key),
                "blood_type_key": int(bt_key),
                "component_key":  int(comp_key),
                "forecast_30d":   float(f30d),
            })

            # Save forecast detail CSV
            if method == "prophet" and "forecast_df" in result:
                fc_df = result["forecast_df"].copy()
                fc_df["facility_key"]   = fac_key
                fc_df["blood_type_key"] = bt_key
                fc_df["component_key"]  = comp_key
                fc_df["facility_code"]  = fac_code
                fc_df["blood_type"]     = bt
                fc_df["component_code"] = comp
                all_forecasts.append(fc_df)

            # Collect metrics
            all_metrics.append({
                "facility_code": fac_code,
                "blood_type":    bt,
                "component":     comp,
                "method":        method,
                "n_train_rows":  int(mask.sum()),
                "forecast_30d":  f30d,
                "mae":           mae,
                "rmse":          rmse,
            })

            done = idx + 1
            print(f"  [{done:>3}/{len(combos)}] {status} {label:<35} {status_detail}")

        except Exception as e:
            print(f"  [{'?':>3}/{len(combos)}] ✗ {label:<35} Error: {e}")
            all_metrics.append({
                "facility_code": fac_code, "blood_type": bt, "component": comp,
                "method": "failed", "n_train_rows": 0,
                "forecast_30d": None, "mae": None, "rmse": None,
            })

    # ── Bulk-update demand_forecast_30d in fact table ─────────────────────────
    print(f"\n  Updating demand_forecast_30d for {len(update_records):,} combinations...")
    updated = 0
    with ENGINE.begin() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        for rec in update_records:
            conn.execute(text("""
                UPDATE fact_blood_inventory
                   SET demand_forecast_30d    = :forecast_30d,
                       forecast_generated_at  = NOW()
                 WHERE facility_key   = :facility_key
                   AND blood_type_key = :blood_type_key
                   AND component_key  = :component_key
            """), rec)
            updated += 1
    print(f"  ✓ Updated {updated:,} combinations in fact_blood_inventory")

    # ── Save metrics CSV ──────────────────────────────────────────────────────
    metrics_df = pd.DataFrame(all_metrics)
    metrics_path = os.path.join(OUTPUT_DIR, "forecast_accuracy_metrics.csv")
    metrics_df.to_csv(metrics_path, index=False)
    print(f"  ✓ Accuracy metrics saved → {metrics_path}")

    # ── Save combined forecast CSV ────────────────────────────────────────────
    if all_forecasts:
        forecast_df = pd.concat(all_forecasts, ignore_index=True)
        fc_path = os.path.join(OUTPUT_DIR, "all_forecasts.csv")
        forecast_df.to_csv(fc_path, index=False)
        print(f"  ✓ All forecast outputs saved → {fc_path}")

    return metrics_df


# ─────────────────────────────────────────────────────────────────────────────
# PRINT ACCURACY SUMMARY
# ─────────────────────────────────────────────────────────────────────────────

def print_accuracy_summary(metrics_df: pd.DataFrame):
    print("\n" + "="*65)
    print("  FORECAST ACCURACY SUMMARY")
    print("="*65)

    prophet_rows = metrics_df[metrics_df["method"] == "prophet"].dropna(subset=["mae"])
    fallback_rows = metrics_df[metrics_df["method"] == "moving_average"]
    failed_rows   = metrics_df[metrics_df["method"] == "failed"]

    print(f"\n  Models trained with Prophet      : {len(prophet_rows)}")
    print(f"  Models using moving avg fallback : {len(fallback_rows)}")
    print(f"  Models that failed               : {len(failed_rows)}")

    if len(prophet_rows) > 0:
        print(f"\n  Overall Prophet accuracy (eval Jul–Dec 2024):")
        print(f"    Mean MAE  : {prophet_rows['mae'].mean():.3f} units/day")
        print(f"    Mean RMSE : {prophet_rows['rmse'].mean():.3f} units/day")
        print(f"    Best MAE  : {prophet_rows['mae'].min():.3f} "
              f"({prophet_rows.loc[prophet_rows['mae'].idxmin(), 'facility_code']} "
              f"| {prophet_rows.loc[prophet_rows['mae'].idxmin(), 'blood_type']})")
        print(f"    Worst MAE : {prophet_rows['mae'].max():.3f} "
              f"({prophet_rows.loc[prophet_rows['mae'].idxmax(), 'facility_code']} "
              f"| {prophet_rows.loc[prophet_rows['mae'].idxmax(), 'blood_type']})")

        print(f"\n  Top 10 best-forecasted combinations (lowest MAE):")
        top10 = prophet_rows.nsmallest(10, "mae")[
            ["facility_code","blood_type","component","mae","rmse","forecast_30d"]
        ]
        print(top10.to_string(index=False))

    print(f"\n  Output files:")
    print(f"    ./data/forecasts/forecast_accuracy_metrics.csv")
    print(f"    ./data/forecasts/all_forecasts.csv")
    print("\n  Next step: run 05_expiry_risk_model.py")
    print("="*65 + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    if not PROPHET_AVAILABLE:
        return

    print("\n" + "="*65)
    print("  Phase 3 — Script 1: Demand Forecasting (Prophet)")
    print("  Blood Bank DW — Rawalpindi & Islamabad")
    print("="*65)

    # Connection test
    try:
        with ENGINE.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("\n  ✓ Database connection successful")
    except Exception as e:
        print(f"\n  ✗ Connection failed: {e}")
        return

    # Fetch history
    print("\n  Fetching transfusion history from warehouse...")
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
    history_df = fetch_transfusion_history()

    # Run all models
    metrics_df = run_all_forecasts(history_df)

    # Summary
    print_accuracy_summary(metrics_df)


if __name__ == "__main__":
    main()
