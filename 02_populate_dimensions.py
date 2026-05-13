import pandas as pd
from sqlalchemy import create_engine, text
from datetime import date, timedelta
from urllib.parse import quote_plus
import sys

# ─────────────────────────────────────────────────────────────────────────────
# DATABASE CONNECTION — update password only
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
    echo=False
)
SCHEMA = "blood_bank"

# ─────────────────────────────────────────────────────────────────────────────
# HELPER — truncates table first so re-running never creates duplicates
# ─────────────────────────────────────────────────────────────────────────────

def load_table(df: pd.DataFrame, table: str, label: str, truncate: bool = True):
    with ENGINE.begin() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        if truncate:
            conn.execute(text(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE"))
        df.to_sql(table, conn, if_exists="append", index=False)
    print(f"  ✓ {label}: {len(df):,} rows loaded → {SCHEMA}.{table}")


# ─────────────────────────────────────────────────────────────────────────────
# 1. DIM_DATE
#    2023-01-01 to 2024-12-31
#    NOTE: 2024 is a leap year → 365 + 366 = 731 rows (not 730)
# ─────────────────────────────────────────────────────────────────────────────

def build_dim_date() -> pd.DataFrame:

    START = date(2023, 1, 1)
    END   = date(2024, 12, 31)

    PUBLIC_HOLIDAYS = {
        date(2023,  2,  5): "Kashmir Solidarity Day",
        date(2023,  3, 23): "Pakistan Day",
        date(2023,  4, 21): "Eid ul-Fitr",
        date(2023,  4, 22): "Eid ul-Fitr Holiday",
        date(2023,  4, 23): "Eid ul-Fitr Holiday",
        date(2023,  5,  1): "Labour Day",
        date(2023,  6, 28): "Eid ul-Adha",
        date(2023,  6, 29): "Eid ul-Adha Holiday",
        date(2023,  6, 30): "Eid ul-Adha Holiday",
        date(2023,  7, 19): "Ashura (9 Muharram)",
        date(2023,  7, 20): "Ashura (10 Muharram)",
        date(2023,  8, 14): "Independence Day",
        date(2023,  9, 27): "Eid Milad-un-Nabi",
        date(2023, 11,  9): "Iqbal Day",
        date(2023, 12, 25): "Quaid-e-Azam Day / Christmas",
        date(2024,  2,  5): "Kashmir Solidarity Day",
        date(2024,  3, 23): "Pakistan Day",
        date(2024,  4, 10): "Eid ul-Fitr",
        date(2024,  4, 11): "Eid ul-Fitr Holiday",
        date(2024,  4, 12): "Eid ul-Fitr Holiday",
        date(2024,  5,  1): "Labour Day",
        date(2024,  6, 16): "Eid ul-Adha",
        date(2024,  6, 17): "Eid ul-Adha Holiday",
        date(2024,  6, 18): "Eid ul-Adha Holiday",
        date(2024,  7,  8): "Ashura (9 Muharram)",
        date(2024,  7,  9): "Ashura (10 Muharram)",
        date(2024,  8, 14): "Independence Day",
        date(2024,  9, 15): "Eid Milad-un-Nabi",
        date(2024, 11,  9): "Iqbal Day",
        date(2024, 12, 25): "Quaid-e-Azam Day / Christmas",
    }

    RAMADAN_RANGES = [
        (date(2023, 3, 23), date(2023, 4, 20)),
        (date(2024, 3, 11), date(2024, 4,  9)),
    ]

    EID_FITR_DATES = [date(2023, 4, 21), date(2024, 4, 10)]
    EID_ADHA_DATES = [date(2023, 6, 28), date(2024, 6, 16)]
    ALL_EID_DATES  = EID_FITR_DATES + EID_ADHA_DATES

    DAY_NAMES = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]
    rows      = []
    current   = START

    while current <= END:
        dow       = current.weekday()
        month     = current.month
        is_monsoon = month in (7, 8, 9, 10)
        is_dengue  = month in (8, 9, 10)

        if month in (3, 4, 5):
            season = "Spring"
        elif month == 6:
            season = "Summer"
        elif is_monsoon:
            season = "Monsoon"
        else:
            season = "Winter"

        rows.append({
            "date_key":              int(current.strftime("%Y%m%d")),
            "full_date":             current,
            "day_of_week":           DAY_NAMES[dow],
            "day_number":            dow + 1,
            "week_number":           current.isocalendar()[1],
            "day_of_month":          current.day,
            "month_number":          current.month,
            "month_name":            current.strftime("%B"),
            "quarter":               (current.month - 1) // 3 + 1,
            "year":                  current.year,
            "is_weekend":            dow >= 5,
            "is_public_holiday":     current in PUBLIC_HOLIDAYS,
            "holiday_name":          PUBLIC_HOLIDAYS.get(current),
            "is_ramadan":            any(s <= current <= e for s, e in RAMADAN_RANGES),
            "is_eid_ul_fitr":        current in EID_FITR_DATES,
            "is_eid_ul_adha":        current in EID_ADHA_DATES,
            "is_monsoon_season":     is_monsoon,
            "is_dengue_peak":        is_dengue,
            "is_eid_travel_period":  any(abs((current - e).days) <= 3 for e in ALL_EID_DATES),
            "season_label":          season,
        })
        current += timedelta(days=1)

    total_days = len(rows)
    print(f"    Generated {total_days} days "
          f"({START} to {END}, 2024 is leap year → 731 expected)")
    return pd.DataFrame(rows)


# ─────────────────────────────────────────────────────────────────────────────
# 2. DIM_TEHSIL — 6 rows, PBS Census 2023
# ─────────────────────────────────────────────────────────────────────────────

def build_dim_tehsil() -> pd.DataFrame:
    data = [
        {"tehsil_name": "Rawalpindi City",   "district": "Rawalpindi", "province_territory": "Punjab", "population_2023": 2_233_000, "area_sq_km": 259.0,  "hospital_count": 14, "blood_bank_count": 9, "geographic_zone": "Urban"},
        {"tehsil_name": "Rawalpindi Cantt",  "district": "Rawalpindi", "province_territory": "Punjab", "population_2023":   412_000, "area_sq_km": 148.0,  "hospital_count":  5, "blood_bank_count": 3, "geographic_zone": "Urban"},
        {"tehsil_name": "Taxila",            "district": "Rawalpindi", "province_territory": "Punjab", "population_2023":   395_000, "area_sq_km": 398.0,  "hospital_count":  3, "blood_bank_count": 2, "geographic_zone": "Peri-Urban"},
        {"tehsil_name": "Islamabad Zone-I",  "district": "Islamabad",  "province_territory": "ICT",    "population_2023":   980_000, "area_sq_km": 220.0,  "hospital_count":  8, "blood_bank_count": 5, "geographic_zone": "Urban"},
        {"tehsil_name": "Islamabad Zone-II", "district": "Islamabad",  "province_territory": "ICT",    "population_2023":   620_000, "area_sq_km": 440.0,  "hospital_count":  4, "blood_bank_count": 2, "geographic_zone": "Urban"},
        {"tehsil_name": "Islamabad Zone-III","district": "Islamabad",  "province_territory": "ICT",    "population_2023":   285_000, "area_sq_km": 646.0,  "hospital_count":  2, "blood_bank_count": 1, "geographic_zone": "Peri-Urban"},
    ]
    return pd.DataFrame(data)


# ─────────────────────────────────────────────────────────────────────────────
# 3. DIM_FACILITY — 16 real pilot hospitals and blood banks
# ─────────────────────────────────────────────────────────────────────────────

def build_dim_facility(tehsil_key_map: dict) -> pd.DataFrame:
    data = [
        # ── Rawalpindi District ──────────────────────────────────────────────
        {"facility_code": "RGH",   "facility_name": "Rawalpindi General Hospital (RGH)",              "facility_type": "Government", "managing_authority": "Punjab Health Department",           "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Tipu Road",              "latitude": 33.60055, "longitude": 73.06534, "total_beds": 800,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 38.5},
        {"facility_code": "HFH",   "facility_name": "Holy Family Hospital",                            "facility_type": "Government", "managing_authority": "Rawalpindi Medical University",      "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Satellite Town",         "latitude": 33.58991, "longitude": 73.04801, "total_beds": 1000, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 45.0},
        {"facility_code": "BBH",   "facility_name": "Benazir Bhutto Hospital (BBH)",                   "facility_type": "Government", "managing_authority": "Punjab Health Department",           "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "College Road",           "latitude": 33.58312, "longitude": 73.05476, "total_beds": 700,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 30.0},
        {"facility_code": "CMH",   "facility_name": "Combined Military Hospital (CMH) Rawalpindi",     "facility_type": "Military",   "managing_authority": "Pakistan Army Medical Corps",        "city": "Rawalpindi", "tehsil_name": "Rawalpindi Cantt",  "sector_or_area": "Rawalpindi Cantonment",  "latitude": 33.61250, "longitude": 73.09017, "total_beds": 1200, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 35.0},
        {"facility_code": "FFH",   "facility_name": "Fauji Foundation Hospital",                       "facility_type": "Government", "managing_authority": "Fauji Foundation",                   "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Kala Syedan Road",       "latitude": 33.54780, "longitude": 73.07650, "total_beds": 250,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 12.0},
        {"facility_code": "DHQ",   "facility_name": "District Headquarters Hospital Rawalpindi",       "facility_type": "Government", "managing_authority": "Punjab Health Department",           "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Murree Road",            "latitude": 33.60700, "longitude": 73.08900, "total_beds": 400,  "has_dedicated_blood_bank": True, "accreditation_status": "Pending",    "daily_transfusion_avg": 16.0},
        {"facility_code": "EDHI",  "facility_name": "Edhi Blood Bank (Murree Road)",                   "facility_type": "NGO",        "managing_authority": "Edhi Foundation",                   "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Murree Road",            "latitude": 33.60950, "longitude": 73.07200, "total_beds": None, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 8.0},
        {"facility_code": "SFRBB", "facility_name": "Safari Blood Bank (Saddar)",                      "facility_type": "Private",    "managing_authority": "Private",                            "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Saddar",                 "latitude": 33.60250, "longitude": 73.06100, "total_beds": None, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 5.0},
        {"facility_code": "ASTBB", "facility_name": "Al-Shifa Trust Blood Bank",                       "facility_type": "NGO",        "managing_authority": "Al-Shifa Trust",                    "city": "Rawalpindi", "tehsil_name": "Rawalpindi City",   "sector_or_area": "Old Airport Road",       "latitude": 33.56800, "longitude": 73.10200, "total_beds": None, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 6.0},
        # ── Islamabad Capital Territory ──────────────────────────────────────
        {"facility_code": "PIMS",  "facility_name": "Pakistan Institute of Medical Sciences (PIMS)",   "facility_type": "Government", "managing_authority": "Federal Ministry of Health",         "city": "Islamabad",  "tehsil_name": "Islamabad Zone-I",  "sector_or_area": "G-8/3",                  "latitude": 33.69870, "longitude": 73.04960, "total_beds": 1500, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 55.0},
        {"facility_code": "POLY",  "facility_name": "Polyclinic Hospital (FGSH)",                      "facility_type": "Government", "managing_authority": "Federal Government Services Hospital","city": "Islamabad",  "tehsil_name": "Islamabad Zone-I",  "sector_or_area": "G-6/2",                  "latitude": 33.72080, "longitude": 73.08870, "total_beds": 600,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 22.0},
        {"facility_code": "AMC",   "facility_name": "Ali Medical Centre",                               "facility_type": "Private",    "managing_authority": "Private",                            "city": "Islamabad",  "tehsil_name": "Islamabad Zone-I",  "sector_or_area": "F-8",                    "latitude": 33.71230, "longitude": 73.04380, "total_beds": 200,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 10.0},
        {"facility_code": "SHIFA", "facility_name": "Shifa International Hospital",                     "facility_type": "Private",    "managing_authority": "Shifa International Hospitals Ltd",  "city": "Islamabad",  "tehsil_name": "Islamabad Zone-II", "sector_or_area": "H-8/4",                  "latitude": 33.68470, "longitude": 73.05210, "total_beds": 400,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 18.0},
        {"facility_code": "CAPH",  "facility_name": "Capital Hospital (CDA)",                           "facility_type": "Government", "managing_authority": "Capital Development Authority",      "city": "Islamabad",  "tehsil_name": "Islamabad Zone-I",  "sector_or_area": "G-6",                    "latitude": 33.72500, "longitude": 73.08300, "total_beds": 350,  "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 14.0},
        {"facility_code": "IBTA",  "facility_name": "Islamabad Blood Transfusion Authority (IBTA)",     "facility_type": "Government", "managing_authority": "ICT Health Department",              "city": "Islamabad",  "tehsil_name": "Islamabad Zone-II", "sector_or_area": "G-10",                   "latitude": 33.69130, "longitude": 73.02960, "total_beds": None, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 20.0},
        {"facility_code": "CHHIPA","facility_name": "Chhipa Blood Bank Islamabad",                      "facility_type": "NGO",        "managing_authority": "Chhipa Welfare Association",         "city": "Islamabad",  "tehsil_name": "Islamabad Zone-II", "sector_or_area": "I-8",                    "latitude": 33.67830, "longitude": 73.06150, "total_beds": None, "has_dedicated_blood_bank": True, "accreditation_status": "Accredited", "daily_transfusion_avg": 7.0},
    ]
    df = pd.DataFrame(data)
    df["tehsil_key"]    = df["tehsil_name"].map(tehsil_key_map)
    df["scd_start_date"] = date(2023, 1, 1)
    df["scd_end_date"]   = None
    df["scd_is_current"] = True
    df.drop(columns=["tehsil_name"], inplace=True)

    # Verify all tehsil keys resolved
    missing = df[df["tehsil_key"].isna()]
    if not missing.empty:
        print(f"    WARNING: {len(missing)} facilities have unresolved tehsil_key:")
        print(missing[["facility_code", "facility_name"]])
    return df


# ─────────────────────────────────────────────────────────────────────────────
# 4. DIM_BLOOD_TYPE — 8 types, Shakir 2012 Rawalpindi/Islamabad frequencies
#    FIX: full_label values like "AB-Negative" need VARCHAR(20) not VARCHAR(10)
#         Run 01b_fix_schema.sql in pgAdmin before running this script
# ─────────────────────────────────────────────────────────────────────────────

def build_dim_blood_type() -> pd.DataFrame:
    data = [
        {"abo_group": "B",  "rh_factor": "Positive", "full_label": "B-Positive",  "short_code": "B+",  "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct": 30.37, "scarcity_rank": 8, "safety_threshold_units": 15},
        {"abo_group": "O",  "rh_factor": "Positive", "full_label": "O-Positive",  "short_code": "O+",  "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct": 29.49, "scarcity_rank": 7, "safety_threshold_units": 20},
        {"abo_group": "A",  "rh_factor": "Positive", "full_label": "A-Positive",  "short_code": "A+",  "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct": 22.19, "scarcity_rank": 6, "safety_threshold_units": 12},
        {"abo_group": "AB", "rh_factor": "Positive", "full_label": "AB-Positive", "short_code": "AB+", "is_universal_donor": False, "is_universal_recipient": True,  "rawalpindi_frequency_pct": 10.35, "scarcity_rank": 5, "safety_threshold_units": 8},
        {"abo_group": "B",  "rh_factor": "Negative", "full_label": "B-Negative",  "short_code": "B-",  "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct":  2.48, "scarcity_rank": 4, "safety_threshold_units": 6},
        {"abo_group": "O",  "rh_factor": "Negative", "full_label": "O-Negative",  "short_code": "O-",  "is_universal_donor": True,  "is_universal_recipient": False, "rawalpindi_frequency_pct":  2.41, "scarcity_rank": 3, "safety_threshold_units": 10},
        {"abo_group": "A",  "rh_factor": "Negative", "full_label": "A-Negative",  "short_code": "A-",  "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct":  1.81, "scarcity_rank": 2, "safety_threshold_units": 5},
        {"abo_group": "AB", "rh_factor": "Negative", "full_label": "AB-Negative", "short_code": "AB-", "is_universal_donor": False, "is_universal_recipient": False, "rawalpindi_frequency_pct":  0.85, "scarcity_rank": 1, "safety_threshold_units": 4},
    ]
    total = sum(r["rawalpindi_frequency_pct"] for r in data)
    print(f"    Blood type frequency total: {total:.2f}%  (expect ~99.95%)")
    return pd.DataFrame(data)


# ─────────────────────────────────────────────────────────────────────────────
# 5. DIM_COMPONENT — 5 WHO-standard blood components
# ─────────────────────────────────────────────────────────────────────────────

def build_dim_component() -> pd.DataFrame:
    data = [
        {"component_name": "Whole Blood",            "component_code": "WB",   "shelf_life_days": 35,  "storage_temp_min_c":  2.0, "storage_temp_max_c":  6.0, "requires_crossmatch": True,  "processing_time_hours": 2, "category": "Cellular"},
        {"component_name": "Packed Red Blood Cells", "component_code": "PRBC", "shelf_life_days": 42,  "storage_temp_min_c":  2.0, "storage_temp_max_c":  6.0, "requires_crossmatch": True,  "processing_time_hours": 4, "category": "Cellular"},
        {"component_name": "Platelets",              "component_code": "PLT",  "shelf_life_days": 5,   "storage_temp_min_c": 20.0, "storage_temp_max_c": 24.0, "requires_crossmatch": False, "processing_time_hours": 1, "category": "Cellular"},
        {"component_name": "Fresh Frozen Plasma",    "component_code": "FFP",  "shelf_life_days": 365, "storage_temp_min_c":-25.0, "storage_temp_max_c":-18.0, "requires_crossmatch": False, "processing_time_hours": 6, "category": "Plasma"},
        {"component_name": "Cryoprecipitate",        "component_code": "CRYO", "shelf_life_days": 365, "storage_temp_min_c":-25.0, "storage_temp_max_c":-18.0, "requires_crossmatch": False, "processing_time_hours": 8, "category": "Clotting"},
    ]
    return pd.DataFrame(data)


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*65)
    print("  Blood Bank DW — Dimension Population Script  (FIXED v2)")
    print("="*65)

    # Test connection
    try:
        with ENGINE.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("\n  ✓ Database connection successful\n")
    except Exception as e:
        print(f"\n  ✗ Connection failed: {e}")
        sys.exit(1)

    # Pre-flight: check fix script was run
    try:
        with ENGINE.connect() as conn:
            conn.execute(text("SET search_path TO blood_bank"))
            col_len = conn.execute(text(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_schema='blood_bank' AND table_name='dim_blood_type' "
                "AND column_name='full_label'"
            )).scalar()
        if col_len and col_len < 15:
            print(f"  ✗ full_label column is still VARCHAR({col_len}).")
            print("    Run 01b_fix_schema.sql in pgAdmin first, then re-run this script.")
            sys.exit(1)
        else:
            print(f"  ✓ full_label column width OK (VARCHAR({col_len}))\n")
    except Exception:
        pass  # if check fails just proceed

    # ── Load order matters: tehsil before facility (FK dependency) ────────────
    print("[ 1/5 ] DIM_DATE (731 rows — 2023+2024, 2024 is leap year)...")
    load_table(build_dim_date(), "dim_date", "DIM_DATE", truncate=True)

    print("\n[ 2/5 ] DIM_TEHSIL (6 rows — PBS Census 2023)...")
    # Must truncate facility first because it has FK to tehsil
    with ENGINE.begin() as conn:
        conn.execute(text("SET search_path TO blood_bank"))
        conn.execute(text("TRUNCATE TABLE dim_facility RESTART IDENTITY CASCADE"))
    load_table(build_dim_tehsil(), "dim_tehsil", "DIM_TEHSIL", truncate=True)

    # Read back keys
    with ENGINE.connect() as conn:
        conn.execute(text("SET search_path TO blood_bank"))
        tehsil_keys = pd.read_sql("SELECT tehsil_key, tehsil_name FROM dim_tehsil", conn)
    tehsil_key_map = dict(zip(tehsil_keys["tehsil_name"], tehsil_keys["tehsil_key"]))
    print(f"    Key map: {tehsil_key_map}")

    print("\n[ 3/5 ] DIM_FACILITY (16 pilot facilities)...")
    load_table(build_dim_facility(tehsil_key_map), "dim_facility", "DIM_FACILITY", truncate=False)
    # truncate=False because we already truncated it above before tehsil reload

    print("\n[ 4/5 ] DIM_BLOOD_TYPE (8 types — Shakir 2012)...")
    load_table(build_dim_blood_type(), "dim_blood_type", "DIM_BLOOD_TYPE", truncate=True)

    print("\n[ 5/5 ] DIM_COMPONENT (5 WHO components)...")
    load_table(build_dim_component(), "dim_component", "DIM_COMPONENT", truncate=True)

    # ── Verification ──────────────────────────────────────────────────────────
    print("\n" + "─"*65)
    print("  VERIFICATION")
    print("─"*65)

    # 2023=365 days + 2024=366 days (leap) = 731
    expected = {
        "dim_date":       731,
        "dim_tehsil":     6,
        "dim_facility":   16,
        "dim_blood_type": 8,
        "dim_component":  5,
    }
    all_ok = True
    with ENGINE.connect() as conn:
        conn.execute(text("SET search_path TO blood_bank"))
        for table, exp in expected.items():
            count  = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
            status = "✓" if count == exp else "✗"
            note   = "" if count == exp else f"  ← expected {exp}"
            if count != exp:
                all_ok = False
            print(f"  {status}  {table:<22} {count:>5} rows{note}")

    print("\n" + "="*65)
    if all_ok:
        print("  ✓ ALL DIMENSIONS LOADED CORRECTLY")
        print("  Next: run 03_generate_synthetic.py")
    else:
        print("  ✗ Some counts are wrong — check output above")
    print("="*65 + "\n")


if __name__ == "__main__":
    main()