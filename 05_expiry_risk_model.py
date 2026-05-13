import os
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, text
from urllib.parse import quote_plus
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split
from sklearn.metrics import (classification_report, confusion_matrix,
                             roc_auc_score, accuracy_score)
import joblib

warnings.filterwarnings("ignore")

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
OUTPUT_DIR = "./data/risk_model"
MODEL_DIR  = "./models"
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(MODEL_DIR,  exist_ok=True)

# Risk thresholds
RISK_HIGH     = 0.70    # trigger transfer recommendation
RISK_CRITICAL = 0.90    # trigger immediate alert


# ─────────────────────────────────────────────────────────────────────────────
# STEP 1 — FETCH DATA FROM WAREHOUSE
# ─────────────────────────────────────────────────────────────────────────────

def fetch_inventory_data() -> pd.DataFrame:
    """
    Pull everything needed to compute and update expiry risk scores.
    Includes shelf life from dim_component and safety threshold from dim_blood_type.
    """
    sql = """
        SELECT
            fi.inventory_key,
            fi.date_key,
            d.full_date,
            d.is_dengue_peak,
            d.is_monsoon_season,
            d.is_ramadan,
            d.is_eid_travel_period,
            d.month_number,
            d.day_of_week,
            fi.facility_key,
            f.facility_code,
            f.facility_type,
            f.city,
            fi.blood_type_key,
            bt.short_code              AS blood_type,
            bt.safety_threshold_units,
            fi.component_key,
            c.component_code,
            c.shelf_life_days,
            fi.units_available,
            fi.units_collected,
            fi.units_transfused,
            fi.units_expired,
            fi.safety_threshold,
            fi.below_threshold_flag,
            fi.days_to_nearest_expiry,
            fi.expiry_risk_score       AS current_risk_score,
            fi.demand_forecast_30d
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
    df["full_date"] = pd.to_datetime(df["full_date"])
    print(f"    Fetched {len(df):,} inventory records")
    return df


# ─────────────────────────────────────────────────────────────────────────────
# STEP 2 — COMPUTE EXPIRY RISK SCORES
# ─────────────────────────────────────────────────────────────────────────────

def compute_risk_scores(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute expiry risk score for every row using a rolling 7-day consumption window.

    Formula:
      avg_daily_consumption = mean(units_transfused over last 7 days)
      days_to_consume       = units_available / avg_daily_consumption
      risk_score            = 1 - (days_to_nearest_expiry / days_to_consume)
      risk_score            = clip(risk_score, 0.0, 1.0)

    Special cases:
      - avg_daily_consumption == 0  → score = 0.95 (nothing being used, will expire)
      - units_available == 0        → score = 0.0  (nothing to expire)
      - days_to_nearest_expiry == 0 → score = 1.0  (already expired)
    """
    print("  Computing expiry risk scores...")

    df = df.copy()
    df = df.sort_values(["facility_key", "blood_type_key", "component_key", "full_date"])

    # Rolling 7-day average consumption per (facility × blood_type × component)
    df["avg_7d_consumption"] = (
        df.groupby(["facility_key", "blood_type_key", "component_key"])
          ["units_transfused"]
          .transform(lambda x: x.rolling(7, min_periods=1).mean())
    )

    # Compute risk score
    def risk_score_row(row):
        units     = row["units_available"]
        days_exp  = row["days_to_nearest_expiry"]
        avg_cons  = row["avg_7d_consumption"]

        if units == 0:
            return 0.0
        if days_exp is None or pd.isna(days_exp):
            return 0.0
        if days_exp == 0:
            return 1.0
        if avg_cons <= 0:
            return 0.95   # stock exists but nothing being consumed → will expire

        days_to_consume = units / avg_cons
        score = 1.0 - (float(days_exp) / days_to_consume)
        return float(np.clip(score, 0.0, 1.0))

    df["new_risk_score"] = df.apply(risk_score_row, axis=1).round(3)

    # Risk level label
    df["risk_level"] = pd.cut(
        df["new_risk_score"],
        bins=[-0.001, 0.399, 0.699, 0.899, 1.001],
        labels=["Low", "Medium", "High", "Critical"]
    )

    # Stats
    risk_dist = df["risk_level"].value_counts()
    high_pct  = round(100 * (df["new_risk_score"] >= RISK_HIGH).mean(), 1)
    print(f"    Risk distribution:")
    for level in ["Critical", "High", "Medium", "Low"]:
        cnt = risk_dist.get(level, 0)
        pct = round(100 * cnt / len(df), 1)
        print(f"      {level:<10}: {cnt:>8,} rows  ({pct}%)")
    print(f"    High + Critical combined: {high_pct}% of all rows")

    return df


# ─────────────────────────────────────────────────────────────────────────────
# STEP 3 — BULK-UPDATE EXPIRY RISK SCORES IN WAREHOUSE
# ─────────────────────────────────────────────────────────────────────────────

def update_risk_scores_in_db(df: pd.DataFrame):
    """
    Write the newly computed expiry_risk_score back to fact_blood_inventory.
    Uses chunked updates for performance.
    """
    print("\n  Updating expiry_risk_score in fact_blood_inventory...")

    update_df = df[["inventory_key", "new_risk_score"]].copy()
    update_df.columns = ["inventory_key", "expiry_risk_score"]

    # Chunk the updates — PostgreSQL handles large batches well
    CHUNK = 10_000
    total   = len(update_df)
    updated = 0

    for start in range(0, total, CHUNK):
        chunk = update_df.iloc[start:start + CHUNK]
        with ENGINE.begin() as conn:
            conn.execute(text(f"SET search_path TO {SCHEMA}"))
            for _, row in chunk.iterrows():
                conn.execute(text("""
                    UPDATE fact_blood_inventory
                       SET expiry_risk_score = :score
                     WHERE inventory_key = :key
                """), {"score": float(row["expiry_risk_score"]),
                       "key":   int(row["inventory_key"])})
        updated += len(chunk)
        pct = updated / total * 100
        print(f"\r    Updated {updated:,} / {total:,} ({pct:.0f}%)", end="", flush=True)

    print(f"\r  ✓ Updated {total:,} expiry risk scores in warehouse          ")


# ─────────────────────────────────────────────────────────────────────────────
# STEP 4 — GENERATE TRANSFER RECOMMENDATIONS
# ─────────────────────────────────────────────────────────────────────────────

def generate_transfer_recommendations(df: pd.DataFrame) -> pd.DataFrame:
    """
    For each date, match:
      - SURPLUS facilities: new_risk_score >= 0.70 AND units_available > safety_threshold
      - SHORTAGE facilities: below_threshold_flag = True
      - Same blood_type_key + component_key + date

    Output one recommendation row per matched pair.
    """
    print("\n  Generating inter-facility transfer recommendations...")

    # Get the most recent date in the data as "today"
    latest_date = df["full_date"].max()

    # Surplus: high expiry risk and above threshold (units to give away)
    surplus = df[
        (df["new_risk_score"] >= RISK_HIGH) &
        (df["units_available"] > df["safety_threshold"])
    ][["full_date","facility_key","facility_code","city",
       "blood_type_key","blood_type","component_key","component_code",
       "units_available","safety_threshold","new_risk_score",
       "days_to_nearest_expiry","avg_7d_consumption"]].copy()
    surplus.columns = [
        "date","surplus_facility_key","surplus_facility","surplus_city",
        "blood_type_key","blood_type","component_key","component",
        "surplus_units","surplus_threshold","expiry_risk_score",
        "days_to_expiry","avg_daily_consumption"
    ]

    # Shortage: below safety threshold
    shortage = df[
        df["below_threshold_flag"] == True
    ][["full_date","facility_key","facility_code","city",
       "blood_type_key","blood_type","component_key","component_code",
       "units_available","safety_threshold","demand_forecast_30d"]].copy()
    shortage.columns = [
        "date","shortage_facility_key","shortage_facility","shortage_city",
        "blood_type_key","blood_type","component_key","component",
        "shortage_units","shortage_threshold","demand_forecast_30d"
    ]

    # Merge on date + blood type + component (same day, same product)
    recs = pd.merge(
        surplus, shortage,
        on=["date", "blood_type_key", "blood_type", "component_key", "component"],
        how="inner"
    )

    # Remove self-transfers
    recs = recs[recs["surplus_facility_key"] != recs["shortage_facility_key"]]

    # Compute recommended units to transfer
    recs["units_surplus_above_threshold"] = (
        recs["surplus_units"] - recs["surplus_threshold"]
    ).clip(lower=0)
    recs["units_shortage_gap"] = (
        recs["shortage_threshold"] - recs["shortage_units"]
    ).clip(lower=0)
    recs["recommended_transfer_units"] = recs[[
        "units_surplus_above_threshold", "units_shortage_gap"
    ]].min(axis=1).astype(int)

    # Remove zero-transfer rows
    recs = recs[recs["recommended_transfer_units"] > 0]

    # Priority score: higher expiry risk + bigger shortage gap = higher priority
    recs["priority_score"] = (
        recs["expiry_risk_score"] * 0.6 +
        (recs["units_shortage_gap"] / (recs["shortage_threshold"] + 1)) * 0.4
    ).round(3)

    recs = recs.sort_values(["date","priority_score"], ascending=[False, False])

    print(f"    Generated {len(recs):,} transfer recommendations")
    print(f"    Covering {recs['date'].nunique()} unique dates")
    print(f"    Blood types with most recommendations:")
    print(recs.groupby("blood_type")["recommended_transfer_units"]
            .count().sort_values(ascending=False).head(5).to_string())

    # Save CSV
    recs_path = os.path.join(OUTPUT_DIR, "transfer_recommendations.csv")
    recs.to_csv(recs_path, index=False)
    print(f"\n  ✓ Transfer recommendations saved → {recs_path}")

    return recs


# ─────────────────────────────────────────────────────────────────────────────
# STEP 5 — SHORTAGE PREDICTION MODEL (Logistic Regression)
# Predicts: will this (facility × blood_type × component) hit shortage in 7 days?
# ─────────────────────────────────────────────────────────────────────────────

def train_shortage_predictor(df: pd.DataFrame):
    """
    Binary classification:
      Target   : will_hit_shortage_7d = 1 if below_threshold_flag becomes True
                 within the next 7 days for this combination
      Features : current inventory levels, risk score, seasonal flags,
                 rolling consumption, facility type encoding

    Model: Logistic Regression (interpretable, fast, appropriate for this size)
    Evaluation: Accuracy, F1, AUC-ROC on 20% test split
    """
    print("\n  Training Shortage Prediction Model (Logistic Regression)...")

    df_model = df.copy()
    df_model = df_model.sort_values(
        ["facility_key", "blood_type_key", "component_key", "full_date"]
    )

    # Create target: will_hit_shortage in next 7 days?
    df_model["will_hit_shortage_7d"] = (
        df_model.groupby(["facility_key", "blood_type_key", "component_key"])
                ["below_threshold_flag"]
                .transform(lambda x: x.rolling(7).max().shift(-7))
    ).fillna(0).astype(int)

    # Encode facility type
    df_model["facility_type_enc"] = df_model["facility_code"].map({
        "RGH": 1, "HFH": 1, "BBH": 1, "CMH": 1, "PIMS": 1, "POLY": 1,  # large govt
        "FFH": 2, "DHQ": 2, "AMC": 2, "CAPH": 2, "IBTA": 2, "SHIFA": 2, # medium
        "EDHI": 3, "SFRBB": 3, "ASTBB": 3, "CHHIPA": 3,                  # small NGO
    }).fillna(2)

    # Feature matrix
    FEATURES = [
        "units_available",
        "units_transfused",
        "units_collected",
        "avg_7d_consumption",
        "new_risk_score",
        "days_to_nearest_expiry",
        "safety_threshold",
        "shelf_life_days",
        "is_dengue_peak",
        "is_monsoon_season",
        "is_ramadan",
        "is_eid_travel_period",
        "month_number",
        "facility_type_enc",
    ]

    # Drop rows with nulls in features or target
    model_df = df_model[FEATURES + ["will_hit_shortage_7d"]].dropna()

    X = model_df[FEATURES].values
    y = model_df["will_hit_shortage_7d"].values

    print(f"    Dataset size: {len(X):,} rows")
    print(f"    Class balance: {y.mean()*100:.1f}% shortage events")

    # Train/test split (80/20 — keep temporal order)
    split_idx = int(len(X) * 0.80)
    X_train, X_test = X[:split_idx], X[split_idx:]
    y_train, y_test = y[:split_idx], y[split_idx:]

    # Scale features
    scaler  = StandardScaler()
    X_train = scaler.fit_transform(X_train)
    X_test  = scaler.transform(X_test)

    # Train Logistic Regression
    model = LogisticRegression(
        class_weight = "balanced",   # handle class imbalance
        max_iter     = 500,
        C            = 0.1,          # regularisation
        solver       = "lbfgs",
        random_state = 42,
    )
    model.fit(X_train, y_train)

    # Evaluate
    y_pred      = model.predict(X_test)
    y_pred_prob = model.predict_proba(X_test)[:, 1]

    acc     = accuracy_score(y_test, y_pred)
    auc     = roc_auc_score(y_test, y_pred_prob)
    report  = classification_report(y_test, y_pred, target_names=["No Shortage","Shortage"])
    cm      = confusion_matrix(y_test, y_pred)

    print(f"\n  ── Shortage Prediction Model Results ──────────────────────")
    print(f"  Accuracy  : {acc:.4f}  ({acc*100:.1f}%)")
    print(f"  AUC-ROC   : {auc:.4f}")
    print(f"\n  Classification Report:")
    print(report)
    print(f"  Confusion Matrix:")
    print(f"    [[TN={cm[0,0]:>6}   FP={cm[0,1]:>6}]")
    print(f"     [FN={cm[1,0]:>6}   TP={cm[1,1]:>6}]]")

    # Feature importance (logistic regression coefficients)
    coef_df = pd.DataFrame({
        "feature":    FEATURES,
        "coefficient": model.coef_[0],
        "abs_coef":   np.abs(model.coef_[0])
    }).sort_values("abs_coef", ascending=False)

    print(f"\n  Feature Importance (top 8 by |coefficient|):")
    print(coef_df[["feature","coefficient"]].head(8).to_string(index=False))

    # Save model and scaler
    model_path  = os.path.join(MODEL_DIR, "shortage_predictor.pkl")
    scaler_path = os.path.join(MODEL_DIR, "shortage_scaler.pkl")
    joblib.dump(model,  model_path)
    joblib.dump(scaler, scaler_path)
    print(f"\n  ✓ Model saved  → {model_path}")
    print(f"  ✓ Scaler saved → {scaler_path}")

    # Save metrics
    metrics = {
        "accuracy": round(acc, 4),
        "auc_roc":  round(auc, 4),
        "n_train":  len(X_train),
        "n_test":   len(X_test),
        "shortage_rate_pct": round(y.mean() * 100, 2),
    }
    metrics_df = pd.DataFrame([metrics])
    metrics_df.to_csv(os.path.join(OUTPUT_DIR, "shortage_model_metrics.csv"), index=False)

    return model, scaler, coef_df


# ─────────────────────────────────────────────────────────────────────────────
# STEP 6 — GENERATE FINAL RISK SUMMARY REPORT
# ─────────────────────────────────────────────────────────────────────────────

def generate_risk_summary(df: pd.DataFrame, recs_df: pd.DataFrame):
    """
    Generate summary stats for the project report and dashboard.
    Shows: overall wastage rate, transfer recommendation count,
    most at-risk facilities and blood types.
    """
    print("\n" + "="*65)
    print("  EXPIRY RISK & TRANSFER RECOMMENDATION SUMMARY")
    print("="*65)

    # Overall wastage rate
    total_collected  = df["units_collected"].sum()
    total_expired    = df["units_expired"].sum()
    wastage_rate_pct = round(100 * total_expired / max(total_collected, 1), 2)
    print(f"\n  Overall wastage rate     : {wastage_rate_pct}%")
    print(f"  Total units collected    : {total_collected:,}")
    print(f"  Total units expired      : {total_expired:,}")
    print(f"  Target (WHO Pakistan)    : 10–15%")

    # High risk rows
    high_risk = df[df["new_risk_score"] >= RISK_HIGH]
    print(f"\n  High/Critical risk rows  : {len(high_risk):,}  "
          f"({100*len(high_risk)/len(df):.1f}% of all inventory records)")

    # Most at-risk facilities
    print(f"\n  Most at-risk facilities (avg risk score):")
    fac_risk = (df.groupby("facility_code")["new_risk_score"]
                  .mean().sort_values(ascending=False).head(5))
    for fac, score in fac_risk.items():
        print(f"    {fac:<8} avg risk = {score:.3f}")

    # Most at-risk blood types
    print(f"\n  Most at-risk blood types (avg risk score):")
    bt_risk = (df.groupby("blood_type")["new_risk_score"]
                 .mean().sort_values(ascending=False))
    for bt, score in bt_risk.items():
        print(f"    {bt:<5} avg risk = {score:.3f}")

    # Transfer recommendations summary
    if len(recs_df) > 0:
        print(f"\n  Transfer recommendations : {len(recs_df):,}")
        print(f"  Total units recommended  : {recs_df['recommended_transfer_units'].sum():,}")
        print(f"\n  Top 5 surplus facilities (most frequently recommending):")
        top_surplus = (recs_df.groupby("surplus_facility")["recommended_transfer_units"]
                              .sum().sort_values(ascending=False).head(5))
        for fac, units in top_surplus.items():
            print(f"    {fac:<45} {units:>5} units to transfer")

    # Save full risk-scored dataset
    risk_output_path = os.path.join(OUTPUT_DIR, "inventory_with_risk_scores.csv")
    out_cols = ["full_date","facility_code","city","blood_type","component_code",
                "units_available","units_transfused","units_expired",
                "safety_threshold","below_threshold_flag",
                "days_to_nearest_expiry","avg_7d_consumption",
                "new_risk_score","risk_level"]
    df[out_cols].to_csv(risk_output_path, index=False)
    print(f"\n  ✓ Full risk-scored dataset saved → {risk_output_path}")
    print("="*65 + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*65)
    print("  Phase 3 — Script 2: Expiry Risk Scoring & Shortage Prediction")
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

    # Step 1: Fetch data
    print("\n  [1/5] Fetching inventory data from warehouse...")
    df = fetch_inventory_data()

    # Step 2: Compute risk scores
    print("\n  [2/5] Computing expiry risk scores...")
    df = compute_risk_scores(df)

    # Step 3: Update warehouse
    print("\n  [3/5] Writing risk scores back to warehouse...")
    update_risk_scores_in_db(df)

    # Step 4: Transfer recommendations
    print("\n  [4/5] Generating inter-facility transfer recommendations...")
    recs_df = generate_transfer_recommendations(df)

    # Step 5: Shortage predictor
    print("\n  [5/5] Training shortage prediction model...")
    model, scaler, coef_df = train_shortage_predictor(df)

    # Step 6: Summary
    generate_risk_summary(df, recs_df)


if __name__ == "__main__":
    main()
