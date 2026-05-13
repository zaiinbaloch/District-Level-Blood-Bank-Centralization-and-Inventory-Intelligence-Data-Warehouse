import os
import random
import hashlib
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd
from faker import Faker
from sqlalchemy import create_engine, text
from urllib.parse import quote_plus

warnings.filterwarnings("ignore")
fake = Faker("en_PK")
rng  = np.random.default_rng(seed=42)   # fixed seed → reproducible results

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
    echo=False,
    pool_pre_ping=True,
)
SCHEMA     = "blood_bank"
OUTPUT_DIR = "./data/synthetic"
os.makedirs(OUTPUT_DIR, exist_ok=True)

START_DATE = date(2023, 1, 1)
END_DATE   = date(2024, 12, 31)
ALL_DATES  = [START_DATE + timedelta(days=i)
              for i in range((END_DATE - START_DATE).days + 1)]   # 731 days

# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def db_query(sql: str) -> pd.DataFrame:
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        return pd.read_sql(sql, conn)

def db_load(df: pd.DataFrame, table: str, label: str,
            chunksize: int = 5000, truncate: bool = True):
    """Load DataFrame into warehouse table with progress indicator."""
    with ENGINE.begin() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        if truncate:
            conn.execute(text(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE"))
    total   = len(df)
    loaded  = 0
    chunks  = [df.iloc[i:i+chunksize] for i in range(0, total, chunksize)]
    for chunk in chunks:
        with ENGINE.begin() as conn:
            conn.execute(text(f"SET search_path TO {SCHEMA}"))
            chunk.to_sql(table, conn, if_exists="append", index=False)
        loaded += len(chunk)
        pct = loaded / total * 100
        print(f"\r    {label}: {loaded:>7,} / {total:,} rows  ({pct:.0f}%)", end="", flush=True)
    print(f"\r  ✓ {label}: {total:,} rows loaded → {SCHEMA}.{table}           ")

    # Save CSV backup
    csv_path = os.path.join(OUTPUT_DIR, f"{table}.csv")
    df.to_csv(csv_path, index=False)
    print(f"    CSV backup → {csv_path}")


def date_flags(d: date) -> dict:
    """Return seasonal flags for a given date (mirrors DIM_DATE logic)."""
    m = d.month
    ramadan = (
        (date(2023, 3, 23) <= d <= date(2023, 4, 20)) or
        (date(2024, 3, 11) <= d <= date(2024, 4,  9))
    )
    eid_dates = [
        date(2023, 4, 21), date(2023, 6, 28),
        date(2024, 4, 10), date(2024, 6, 16),
    ]
    eid_travel = any(abs((d - e).days) <= 3 for e in eid_dates)
    return {
        "is_ramadan":      ramadan,
        "is_eid_travel":   eid_travel,
        "is_dengue_peak":  m in (8, 9, 10),
        "is_monsoon":      m in (7, 8, 9, 10),
        "date_key":        int(d.strftime("%Y%m%d")),
    }


def normalize_probs(series):
    """Convert a pandas Series to normalized probabilities."""
    arr = series.values.astype(float)
    # Handle negative or zero sums
    total = arr.sum()
    if total <= 0:
        return [1.0 / len(arr)] * len(arr)
    return (arr / total).tolist()


# ─────────────────────────────────────────────────────────────────────────────
# STEP 1 — LOAD DIMENSION REFERENCE DATA
# ─────────────────────────────────────────────────────────────────────────────

def load_dim_references():
    """Read all dimension keys and calibration values from the warehouse."""
    print("  Loading dimension reference data from warehouse...")

    facilities = db_query("""
        SELECT facility_key, facility_code, facility_name, facility_type,
               city, tehsil_key, daily_transfusion_avg
        FROM dim_facility WHERE scd_is_current = TRUE
    """)

    blood_types = db_query("""
        SELECT blood_type_key, full_label, short_code,
               rawalpindi_frequency_pct, safety_threshold_units
        FROM dim_blood_type
    """)

    components = db_query("""
        SELECT component_key, component_code, component_name, shelf_life_days
        FROM dim_component
    """)

    tehsils = db_query("""
        SELECT tehsil_key, tehsil_name, district, population_2023
        FROM dim_tehsil
    """)

    print(f"    Facilities  : {len(facilities)}")
    print(f"    Blood types : {len(blood_types)}")
    print(f"    Components  : {len(components)}")
    print(f"    Tehsils     : {len(tehsils)}")

    return facilities, blood_types, components, tehsils


# ─────────────────────────────────────────────────────────────────────────────
# STEP 2 — DIM_DONOR  (~60,000 synthetic donors)
# ─────────────────────────────────────────────────────────────────────────────
# Calibration:
#   Age distribution  → WHO GDBS 2021: 31% aged 18-24, 35% aged 25-44
#   Gender            → Pakistan Blood Safety: ~85% male donors
#   Category          → WHO Pakistan 2021: 10.6% voluntary, 89.4% replacement
#   Regular donors    → ~45% of total (donated 3+ times)
#   Lapsed donors     → ~35% (no donation in >6 months)
# ─────────────────────────────────────────────────────────────────────────────

DONOR_COUNT = 60_000

AGE_GROUPS   = ["18-24", "25-34", "35-44", "45-54", "55+"]
AGE_WEIGHTS  = [0.31,    0.35,    0.20,    0.10,    0.04]   # WHO GDBS 2021

DONOR_CATEGORIES = ["Voluntary", "Replacement", "Family"]
DONOR_CAT_WEIGHTS = [0.106, 0.744, 0.150]   # WHO Pakistan 2021

CAMPAIGN_SOURCES = ["Walk-in", "Camp", "Referral", "App", "Drive"]
CAMPAIGN_WEIGHTS = [0.45,      0.30,   0.15,       0.05,  0.05]

def generate_donors(facilities, blood_types, tehsils) -> pd.DataFrame:
    print(f"\n  Generating {DONOR_COUNT:,} synthetic donors...")

    bt_keys    = blood_types["blood_type_key"].tolist()
    bt_weights = normalize_probs(blood_types["rawalpindi_frequency_pct"])

    fac_keys  = facilities["facility_key"].tolist()
    teh_keys  = tehsils["tehsil_key"].tolist()

    rows = []
    reg_start = date(2020, 1, 1)

    # Pre-generate arrays for speed
    blood_draws    = rng.choice(bt_keys,     size=DONOR_COUNT, p=bt_weights)
    age_draws      = rng.choice(AGE_GROUPS,  size=DONOR_COUNT, p=AGE_WEIGHTS)
    gender_draws   = rng.choice(["Male","Female"], size=DONOR_COUNT, p=[0.85, 0.15])
    cat_draws      = rng.choice(DONOR_CATEGORIES, size=DONOR_COUNT, p=DONOR_CAT_WEIGHTS)
    camp_draws     = rng.choice(CAMPAIGN_SOURCES, size=DONOR_COUNT, p=CAMPAIGN_WEIGHTS)
    fac_draws      = rng.choice(fac_keys,    size=DONOR_COUNT)
    teh_draws      = rng.choice(teh_keys,    size=DONOR_COUNT)
    city_draws     = rng.choice(["Rawalpindi","Islamabad"], size=DONOR_COUNT, p=[0.58, 0.42])

    # Donation count distribution: regular(3+), occasional(1-2), lapsed
    # 45% regular → total_donations in [3,12], 20% occasional [1,2], 35% none/lapsed [0,1]
    donation_profile = rng.choice(["regular","occasional","lapsed"],
                                   size=DONOR_COUNT, p=[0.45, 0.20, 0.35])

    reg_days_range = (END_DATE - reg_start).days

    for i in range(DONOR_COUNT):
        profile       = donation_profile[i]
        total_don     = int(rng.integers(3, 13)) if profile == "regular" \
                        else int(rng.integers(1, 3))  if profile == "occasional" \
                        else int(rng.integers(0, 2))

        # Registration date: random day in 2020-2023
        reg_offset    = int(rng.integers(0, reg_days_range))
        reg_date      = reg_start + timedelta(days=reg_offset)

        # Last donation: within data window if active, older if lapsed
        if profile == "lapsed":
            last_don_offset = int(rng.integers(200, 500))   # >6 months ago
            last_don = END_DATE - timedelta(days=last_don_offset)
        elif total_don > 0:
            last_don_offset = int(rng.integers(30, 300))
            last_don = END_DATE - timedelta(days=last_don_offset)
        else:
            last_don = None

        next_eligible = (last_don + timedelta(days=90)) if last_don else None

        hash_id = hashlib.md5(f"donor_{i}_{rng.integers(999999)}".encode()).hexdigest()

        rows.append({
            "donor_hash_id":             hash_id,
            "age_group":                 age_draws[i],
            "gender":                    gender_draws[i],
            "blood_type_key":            int(blood_draws[i]),
            "city":                      city_draws[i],
            "tehsil_key":                int(teh_draws[i]),
            "registration_facility_key": int(fac_draws[i]),
            "total_donations":           total_don,
            "first_donation_date":       reg_date if total_don > 0 else None,
            "last_donation_date":        last_don,
            "next_eligible_date":        next_eligible,
            "donor_category":            cat_draws[i],
            "is_regular_donor":          profile == "regular",
            "is_lapsed":                 profile == "lapsed",
            "campaign_source":           camp_draws[i],
            "registered_date":           reg_date,
        })

        if (i + 1) % 10_000 == 0:
            print(f"    Generated {i+1:,} donors...", end="\r")

    print(f"    Generated {DONOR_COUNT:,} donors          ")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# STEP 3 — STG_DONATION_EVENTS  (~80,000 events)
# ─────────────────────────────────────────────────────────────────────────────
# Each record = one donation event at one facility on one day
# Calibration:
#   Volume per facility  → scales with daily_transfusion_avg
#   Seasonal adjustment  → -20% Ramadan, +15% pre-Eid camps, +5% World Blood Donor Day (Jun 14)
#   Blood type draw      → Shakir 2012 frequencies
#   Component type       → most donations are Whole Blood or PRBC (90%)
# ─────────────────────────────────────────────────────────────────────────────

def get_donation_multiplier(flags: dict) -> float:
    mult = 1.0
    if flags["is_ramadan"]:
        mult *= 0.80                    # 20% drop (Fatimid Foundation data)
    if flags["is_eid_travel"]:
        mult *= 0.85                    # people travelling, fewer donors
    if flags["is_monsoon"]:
        mult *= 1.05                    # slight uptick from awareness campaigns
    return mult

def generate_donations(facilities, blood_types, components, donor_df) -> pd.DataFrame:
    print("\n  Generating donation events...")

    bt_keys     = blood_types["blood_type_key"].tolist()
    bt_weights = normalize_probs(blood_types["rawalpindi_frequency_pct"])

    # Donation component mix: 55% WB, 30% PRBC, 10% PLT, 3% FFP, 2% CRYO
    comp_map    = components.set_index("component_code")["component_key"].to_dict()
    shelf_map   = components.set_index("component_key")["shelf_life_days"].to_dict()
    comp_keys   = [comp_map[c] for c in ["WB","PRBC","PLT","FFP","CRYO"]]
    comp_weights= [0.55, 0.30, 0.10, 0.03, 0.02]

    rows = []
    for fac_row in facilities.itertuples():
        # base daily donations ~ 60% of avg transfusion volume (we collect more than we use)
        base_daily = max(2, int(fac_row.daily_transfusion_avg * 0.60))

        for d in ALL_DATES:
            flags = date_flags(d)
            mult  = get_donation_multiplier(flags)
            n_don = max(0, int(rng.poisson(base_daily * mult)))

            if n_don == 0:
                continue

            bts   = rng.choice(bt_keys,   size=n_don, p=bt_weights)
            comps = rng.choice(comp_keys, size=n_don, p=comp_weights)
            cats  = rng.choice(["Voluntary","Replacement","Family"],
                                size=n_don, p=[0.106, 0.744, 0.150])

            for j in range(n_don):
                comp_key    = int(comps[j])
                shelf_days  = shelf_map[comp_key]
                expiry      = d + timedelta(days=shelf_days)

                rows.append({
                    "donation_date":     d,
                    "facility_key":      fac_row.facility_key,
                    "donor_key":         None,          # filled after donor insert
                    "blood_type_key":    int(bts[j]),
                    "component_key":     comp_key,
                    "units_donated":     1,
                    "donation_category": cats[j],
                    "camp_or_walkin":    "Walk-in" if rng.random() < 0.6 else "Camp",
                    "expiry_date":       expiry,
                })

    print(f"    Generated {len(rows):,} donation events")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# STEP 4 — STG_TRANSFUSION_EVENTS  (~70,000 events)
# ─────────────────────────────────────────────────────────────────────────────
# Calibration:
#   Volume per facility  → daily_transfusion_avg from DIM_FACILITY
#   Seasonal demand:
#     PLT in Aug-Oct     → +40-55% (dengue season, NIH Pakistan)
#     WB/PRBC in Eid     → +30% (trauma from road accidents)
#     Overall Ramadan    → -5% elective surgery drop, emergency stays same
#   Department mix       → Emergency 30%, Surgery 25%, Maternity 15%,
#                          ICU 15%, Oncology 10%, Other 5%
# ─────────────────────────────────────────────────────────────────────────────

DEPARTMENTS      = ["Emergency","Surgery","Maternity","ICU","Oncology","Other"]
DEPT_WEIGHTS     = [0.30,       0.25,     0.15,       0.15, 0.10,      0.05]

# Component demand weights per department (which component each dept uses most)
DEPT_COMP_PREFS = {
    "Emergency":  {"WB": 0.45, "PRBC": 0.35, "PLT": 0.10, "FFP": 0.07, "CRYO": 0.03},
    "Surgery":    {"WB": 0.20, "PRBC": 0.50, "PLT": 0.10, "FFP": 0.15, "CRYO": 0.05},
    "Maternity":  {"WB": 0.30, "PRBC": 0.40, "PLT": 0.15, "FFP": 0.12, "CRYO": 0.03},
    "ICU":        {"WB": 0.15, "PRBC": 0.45, "PLT": 0.20, "FFP": 0.15, "CRYO": 0.05},
    "Oncology":   {"WB": 0.10, "PRBC": 0.30, "PLT": 0.45, "FFP": 0.10, "CRYO": 0.05},
    "Other":      {"WB": 0.30, "PRBC": 0.35, "PLT": 0.15, "FFP": 0.15, "CRYO": 0.05},
}

def get_transfusion_multiplier(flags: dict, component_code: str) -> float:
    mult = 1.0
    if component_code == "PLT":
        if flags["is_dengue_peak"]:   mult *= 1.55
        elif flags["is_monsoon"]:     mult *= 1.20
    elif component_code in ("WB", "PRBC"):
        if flags["is_eid_travel"]:    mult *= 1.30
    if flags["is_ramadan"]:
        mult *= 0.95   # slight drop in elective surgery
    return mult

def generate_transfusions(facilities, blood_types, components) -> pd.DataFrame:
    print("\n  Generating transfusion events...")

    bt_keys    = blood_types["blood_type_key"].tolist()
    bt_weights = normalize_probs(blood_types["rawalpindi_frequency_pct"])
    comp_map   = components.set_index("component_code")["component_key"].to_dict()

    rows = []
    for fac_row in facilities.itertuples():
        base_daily = max(1, int(fac_row.daily_transfusion_avg))

        for d in ALL_DATES:
            flags = date_flags(d)
            dept  = rng.choice(DEPARTMENTS, p=DEPT_WEIGHTS)
            comp_prefs = DEPT_COMP_PREFS[dept]

            # Pick component for this transfusion event
            comp_codes  = list(comp_prefs.keys())
            comp_wts    = list(comp_prefs.values())
            comp_code   = rng.choice(comp_codes, p=comp_wts)
            comp_key    = comp_map[comp_code]

            mult        = get_transfusion_multiplier(flags, comp_code)
            n_units     = max(0, int(rng.poisson(base_daily * mult)))
            if n_units == 0:
                continue

            # Patient blood type (slightly skewed toward common types)
            pt_bt = int(rng.choice(bt_keys, p=bt_weights))

            rows.append({
                "transfusion_date":       d,
                "facility_key":           fac_row.facility_key,
                "blood_type_key":         int(rng.choice(bt_keys, p=bt_weights)),
                "component_key":          comp_key,
                "units_transfused":       n_units,
                "department":             dept,
                "patient_blood_type_key": pt_bt,
            })

    print(f"    Generated {len(rows):,} transfusion events")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# STEP 5 — STG_EXPIRY_EVENTS  (~12,000 events)
# ─────────────────────────────────────────────────────────────────────────────
# Calibration:
#   Overall wastage  → 15-25% of platelet collections (WHO Pakistan)
#   Wastage rate     → higher at small NGO/private facilities (less volume)
#   Platelet expiry  → most common (5-day shelf life, hardest to manage)
# ─────────────────────────────────────────────────────────────────────────────

# Facility-level wastage rate: larger hospitals waste less (better management)
# small NGO blood banks waste more
FACILITY_WASTAGE_RATE = {
    "RGH":   0.08,  "HFH":   0.07,  "BBH":   0.09,  "CMH":   0.06,
    "FFH":   0.12,  "DHQ":   0.13,  "EDHI":  0.18,  "SFRBB": 0.20,
    "ASTBB": 0.17,  "PIMS":  0.06,  "POLY":  0.09,  "AMC":   0.14,
    "SHIFA": 0.08,  "CAPH":  0.10,  "IBTA":  0.07,  "CHHIPA":0.19,
}

def generate_expiry_events(facilities, blood_types, components, donation_df) -> pd.DataFrame:
    print("\n  Generating expiry events (calibrated to 6-20% wastage rate)...")

    bt_keys    = blood_types["blood_type_key"].tolist()
    bt_weights = normalize_probs(blood_types["rawalpindi_frequency_pct"])
    comp_map   = components.set_index("component_code")["component_key"].to_dict()
    shelf_map  = components.set_index("component_key")["shelf_life_days"].to_dict()

    # PLT is wasted most often due to 5-day shelf life
    comp_expiry_weights = {
        comp_map["PLT"]:  0.55,
        comp_map["WB"]:   0.20,
        comp_map["PRBC"]: 0.15,
        comp_map["FFP"]:  0.07,
        comp_map["CRYO"]: 0.03,
    }
    comp_keys   = list(comp_expiry_weights.keys())
    comp_wts    = list(comp_expiry_weights.values())

    rows = []
    for fac_row in facilities.itertuples():
        wastage_rate = FACILITY_WASTAGE_RATE.get(fac_row.facility_code, 0.12)
        base_daily   = max(1, int(fac_row.daily_transfusion_avg))

        for d in ALL_DATES:
            # Expiry events are sparse — not every day
            if rng.random() > 0.35:
                continue

            comp_key    = int(rng.choice(comp_keys, p=comp_wts))
            shelf_days  = shelf_map[comp_key]

            # units expired today = small fraction of daily collection
            n_expired   = max(0, int(rng.poisson(base_daily * wastage_rate * 0.4)))
            if n_expired == 0:
                continue

            collection_date = d - timedelta(days=int(rng.integers(shelf_days - 2, shelf_days + 1)))
            days_held       = (d - collection_date).days

            rows.append({
                "expiry_recorded_date": d,
                "facility_key":         fac_row.facility_key,
                "blood_type_key":       int(rng.choice(bt_keys, p=bt_weights)),
                "component_key":        comp_key,
                "units_expired":        n_expired,
                "collection_date":      collection_date,
                "days_held":            days_held,
            })

    print(f"    Generated {len(rows):,} expiry events")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# STEP 6 — STG_TRANSFER_EVENTS  (~5,000 events)
# ─────────────────────────────────────────────────────────────────────────────
# Transfers are triggered when:
#   - Surplus facility has expiry_risk_score >= 0.70 (unit about to expire)
#   - Shortage facility is below safety threshold for same blood type
# Volume: ~5-10% of monthly inventory movement
# ─────────────────────────────────────────────────────────────────────────────

TRANSFER_REASONS = ["ExpiryRisk", "Shortage", "Routine"]
TRANSFER_WEIGHTS = [0.55,         0.35,        0.10]

def generate_transfer_events(facilities, blood_types, components) -> pd.DataFrame:
    print("\n  Generating inter-facility transfer events...")

    bt_keys  = blood_types["blood_type_key"].tolist()
    bt_wts = normalize_probs(blood_types["rawalpindi_frequency_pct"])
    comp_map = components.set_index("component_code")["component_key"].to_dict()
    fac_keys = facilities["facility_key"].tolist()

    rows = []
    # One transfer event every ~3 days per facility pair
    for d in ALL_DATES:
        if rng.random() > 0.25:    # ~25% of days have at least one transfer
            continue

        n_transfers = int(rng.integers(1, 5))
        for _ in range(n_transfers):
            sender, receiver = rng.choice(fac_keys, size=2, replace=False)
            comp_code  = rng.choice(["WB","PRBC","PLT","FFP","CRYO"],
                                     p=[0.30, 0.35, 0.25, 0.07, 0.03])
            comp_key   = comp_map[comp_code]
            bt_key     = int(rng.choice(bt_keys, p=bt_wts))
            reason     = rng.choice(TRANSFER_REASONS, p=TRANSFER_WEIGHTS)
            risk_score = round(float(rng.uniform(0.70, 0.98)), 3) \
                         if reason == "ExpiryRisk" else None
            units      = int(rng.integers(1, 12))

            rows.append({
                "transfer_date":              d,
                "sending_facility_key":       int(sender),
                "receiving_facility_key":     int(receiver),
                "blood_type_key":             bt_key,
                "component_key":              comp_key,
                "units_transferred":          units,
                "trigger_reason":             reason,
                "expiry_risk_score_at_transfer": risk_score,
            })

    print(f"    Generated {len(rows):,} transfer events")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# STEP 7 — FACT_BLOOD_INVENTORY  (~400,000 rows)
# ─────────────────────────────────────────────────────────────────────────────
# One row per (date × facility × blood_type × component)
# Not every combination exists at every facility — small NGO blood banks
# don't stock all components. Availability matrix defined below.
#
# Measures computed:
#   units_available       → opening stock + collected - transfused - expired - transferred_out
#   expiry_risk_score     → days_remaining / (shelf_life × 7d_avg_consumption)
#   demand_forecast_30d   → simple moving average × seasonal multiplier
#                           (Prophet will replace this in Phase 3)
# ─────────────────────────────────────────────────────────────────────────────

# Which components each facility type stocks
# Large hospitals: all 5 | Small NGO/private: WB + PRBC + PLT only
FACILITY_COMPONENT_MAP = {
    "RGH":   ["WB","PRBC","PLT","FFP","CRYO"],
    "HFH":   ["WB","PRBC","PLT","FFP","CRYO"],
    "BBH":   ["WB","PRBC","PLT","FFP","CRYO"],
    "CMH":   ["WB","PRBC","PLT","FFP","CRYO"],
    "FFH":   ["WB","PRBC","PLT","FFP"],
    "DHQ":   ["WB","PRBC","PLT","FFP"],
    "EDHI":  ["WB","PRBC","PLT"],
    "SFRBB": ["WB","PRBC","PLT"],
    "ASTBB": ["WB","PRBC","PLT"],
    "PIMS":  ["WB","PRBC","PLT","FFP","CRYO"],
    "POLY":  ["WB","PRBC","PLT","FFP","CRYO"],
    "AMC":   ["WB","PRBC","PLT","FFP"],
    "SHIFA": ["WB","PRBC","PLT","FFP","CRYO"],
    "CAPH":  ["WB","PRBC","PLT","FFP"],
    "IBTA":  ["WB","PRBC","PLT","FFP","CRYO"],
    "CHHIPA":["WB","PRBC","PLT"],
}

def compute_expiry_risk(units_available: int, days_to_expiry: int,
                        shelf_life: int, avg_daily_consumption: float) -> float:
    """
    Risk score 0.0 → 1.0 where 1.0 = unit will expire before it can be used.
    Formula: 1 - (days_remaining / (shelf_life × avg_daily_consumption))
    Clamped to [0, 1].
    """
    if avg_daily_consumption <= 0 or units_available == 0:
        return 0.0
    expected_days_to_use = units_available / avg_daily_consumption
    score = 1.0 - (days_to_expiry / (expected_days_to_use + 0.001))
    return round(float(np.clip(score, 0.0, 1.0)), 3)


def generate_fact_inventory(facilities, blood_types, components) -> pd.DataFrame:
    print("\n  Generating FACT_BLOOD_INVENTORY (this is the largest table)...")
    print("  Estimated time: 5-15 minutes\n")

    comp_map   = components.set_index("component_code")["component_key"].to_dict()
    shelf_map  = components.set_index("component_key")["shelf_life_days"].to_dict()
    bt_keys    = blood_types["blood_type_key"].tolist()
    bt_wts = normalize_probs(blood_types["rawalpindi_frequency_pct"])
    safety_map = blood_types.set_index("blood_type_key")["safety_threshold_units"].to_dict()

    all_rows = []
    total_combos = sum(
        len(FACILITY_COMPONENT_MAP.get(fac.facility_code, [])) * len(bt_keys)
        for fac in facilities.itertuples()
    )
    print(f"    Total dimension combinations: {total_combos:,} × {len(ALL_DATES)} days")

    processed = 0
    for fac_row in facilities.itertuples():
        comp_codes  = FACILITY_COMPONENT_MAP.get(fac_row.facility_code, ["WB","PRBC","PLT"])
        base_trans  = max(1.0, float(fac_row.daily_transfusion_avg))

        for comp_code in comp_codes:
            comp_key    = comp_map[comp_code]
            shelf_days  = shelf_map[comp_key]

            for bt_key in bt_keys:
                bt_freq   = float(blood_types.loc[
                    blood_types["blood_type_key"] == bt_key,
                    "rawalpindi_frequency_pct"
                ].values[0]) / 100.0
                safety_th = int(safety_map[bt_key])

                # Opening stock on Jan 1 2023: ~7-day supply
                avg_daily = base_trans * bt_freq
                stock     = max(safety_th, int(avg_daily * 7 * rng.uniform(0.8, 1.3)))

                # Rolling 7-day window for expiry risk computation
                recent_consumption = []

                for d in ALL_DATES:
                    flags = date_flags(d)

                    # Daily collection (donations for this bt/component at this facility)
                    don_mult  = get_donation_multiplier(flags)
                    collected = max(0, int(rng.poisson(avg_daily * don_mult * 0.65)))

                    # Daily transfusion demand
                    trans_mult  = get_transfusion_multiplier(flags, comp_code)
                    transfused  = max(0, int(rng.poisson(avg_daily * trans_mult)))
                    transfused  = min(transfused, stock + collected)   # can't transfuse what you don't have

                    # Expiry: based on facility wastage rate and shelf life
                    wastage_rate = FACILITY_WASTAGE_RATE.get(fac_row.facility_code, 0.12)
                    # PLT expires much more than other components
                    comp_wastage = wastage_rate * (2.5 if comp_code == "PLT" else 0.5)
                    expired = max(0, int(rng.poisson(collected * comp_wastage)))
                    expired = min(expired, stock)   # can't expire more than you have

                    # Inter-facility transfers (small)
                    transferred_out = 0
                    transferred_in  = 0
                    if rng.random() < 0.03:   # 3% chance of a transfer day
                        transferred_out = min(stock, int(rng.integers(1, 5)))
                    if rng.random() < 0.03:
                        transferred_in  = int(rng.integers(1, 5))

                    # Update stock
                    stock = max(0,
                        stock + collected + transferred_in
                        - transfused - expired - transferred_out
                    )

                    # Rolling 7-day consumption
                    recent_consumption.append(transfused)
                    if len(recent_consumption) > 7:
                        recent_consumption.pop(0)
                    avg_7d_consumption = np.mean(recent_consumption) if recent_consumption else avg_daily

                    # Days to nearest expiry: simplified estimate
                    days_to_expiry = int(rng.integers(1, shelf_days + 1))

                    # Expiry risk score
                    risk_score = compute_expiry_risk(
                        stock, days_to_expiry, shelf_days, avg_7d_consumption
                    )

                    # 30-day demand forecast (naïve moving avg × seasonal factor)
                    # Prophet will replace this in Phase 3
                    forecast_mult  = get_transfusion_multiplier(flags, comp_code)
                    demand_30d     = round(float(avg_7d_consumption * 30 * forecast_mult), 1)

                    all_rows.append({
                        "date_key":              flags["date_key"],
                        "facility_key":          fac_row.facility_key,
                        "blood_type_key":        bt_key,
                        "component_key":         comp_key,
                        "tehsil_key":            fac_row.tehsil_key,
                        "units_available":       stock,
                        "units_collected":       collected,
                        "units_transfused":      transfused,
                        "units_expired":         expired,
                        "units_transferred_in":  transferred_in,
                        "units_transferred_out": transferred_out,
                        "safety_threshold":      safety_th,
                        "days_to_nearest_expiry": days_to_expiry,
                        "expiry_risk_score":      risk_score,
                        "demand_forecast_30d":    demand_30d,
                        "forecast_generated_at":  None,
                    })

                processed += 1
                if processed % 50 == 0:
                    total_est = total_combos
                    pct = processed / total_combos * 100
                    print(f"    Progress: {processed}/{total_combos} combos ({pct:.1f}%)  "
                          f"Rows so far: {len(all_rows):,}", end="\r")

    print(f"\n    Generated {len(all_rows):,} fact rows across all combos")
    return pd.DataFrame(all_rows)


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*65)
    print("  Blood Bank DW — Synthetic Data Generator")
    print("  Generating 2 years of operational data (2023-01-01 to 2024-12-31)")
    print("="*65)

    # ── Connection test ───────────────────────────────────────────────────────
    try:
        with ENGINE.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("\n  ✓ Database connection successful")
    except Exception as e:
        print(f"\n  ✗ Connection failed: {e}")
        return

    # ── Pre-flight: confirm dimensions are loaded ─────────────────────────────
    print("\n  Checking dimension tables are populated...")
    checks = {
        "dim_facility":   16,
        "dim_blood_type": 8,
        "dim_component":  5,
        "dim_tehsil":     6,
        "dim_date":       731,
    }
    all_ok = True
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        for tbl, expected in checks.items():
            cnt = conn.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar()
            ok  = cnt == expected
            if not ok:
                all_ok = False
            print(f"    {'✓' if ok else '✗'}  {tbl:<22} {cnt} rows  "
                  f"{'OK' if ok else f'EXPECTED {expected} — run 02_populate_dimensions_v2.py first'}")
    if not all_ok:
        print("\n  ✗ Dimensions not ready. Run 02_populate_dimensions_v2.py first.")
        return

    # ── Load dimension references ─────────────────────────────────────────────
    facilities, blood_types, components, tehsils = load_dim_references()

    print(f"\n  Date range  : {START_DATE} → {END_DATE}  ({len(ALL_DATES)} days)")
    print(f"  Facilities  : {len(facilities)}")
    print(f"  Blood types : {len(blood_types)}")
    print(f"  Components  : {len(components)}")
    print(f"  Output dir  : {os.path.abspath(OUTPUT_DIR)}")

    # ── Generate and load each table ─────────────────────────────────────────
    print("\n" + "─"*65)

    # 1. Donors
    donor_df = generate_donors(facilities, blood_types, tehsils)
    db_load(donor_df, "dim_donor", "DIM_DONOR")

    # Read back donor keys for FK use in donations
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        donor_keys_df = pd.read_sql("SELECT donor_key FROM dim_donor", conn)
    donor_keys = donor_keys_df["donor_key"].tolist()

    # 2. Donations
    donation_df = generate_donations(facilities, blood_types, components, donor_df)
    # Assign random donor keys (realistic enough for prototype)
    donation_df["donor_key"] = rng.choice(donor_keys, size=len(donation_df))
    db_load(donation_df, "stg_donation_events", "STG_DONATION_EVENTS")

    # 3. Transfusions
    transfusion_df = generate_transfusions(facilities, blood_types, components)
    db_load(transfusion_df, "stg_transfusion_events", "STG_TRANSFUSION_EVENTS")

    # 4. Expiry events
    expiry_df = generate_expiry_events(facilities, blood_types, components, donation_df)
    db_load(expiry_df, "stg_expiry_events", "STG_EXPIRY_EVENTS")

    # 5. Transfer events
    transfer_df = generate_transfer_events(facilities, blood_types, components)
    db_load(transfer_df, "stg_transfer_events", "STG_TRANSFER_EVENTS")

    # 6. Fact table (largest — load last)
    print("\n" + "─"*65)
    fact_df = generate_fact_inventory(facilities, blood_types, components)
    db_load(fact_df, "fact_blood_inventory", "FACT_BLOOD_INVENTORY", chunksize=10_000)

    # ── Final verification ────────────────────────────────────────────────────
    print("\n" + "─"*65)
    print("  FINAL VERIFICATION")
    print("─"*65)
    tables = [
        "dim_donor", "stg_donation_events", "stg_transfusion_events",
        "stg_expiry_events", "stg_transfer_events", "fact_blood_inventory"
    ]
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        for tbl in tables:
            cnt = conn.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar()
            print(f"  ✓  {tbl:<35} {cnt:>10,} rows")

    # Quick sanity check on views
    print("\n  Testing analytical views...")
    with ENGINE.connect() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        shortage_cnt  = conn.execute(text("SELECT COUNT(*) FROM vw_active_shortages")).scalar()
        transfer_cnt  = conn.execute(text("SELECT COUNT(*) FROM vw_transfer_recommendations")).scalar()
        print(f"  ✓  vw_active_shortages          {shortage_cnt:>10,} rows")
        print(f"  ✓  vw_transfer_recommendations  {transfer_cnt:>10,} rows")

    print("\n" + "="*65)
    print("  ✓ SYNTHETIC DATA GENERATION COMPLETE")
    print("="*65 + "\n")


if __name__ == "__main__":
    main()