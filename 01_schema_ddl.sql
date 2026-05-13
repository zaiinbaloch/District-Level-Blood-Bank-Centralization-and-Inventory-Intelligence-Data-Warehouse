-- =============================================================================
--  BLOOD BANK DATA WAREHOUSE — SCHEMA DDL
--  Project : District-Level Blood Bank Centralization DW
--  District : Rawalpindi & Islamabad
--  University: Riphah International University
--  Run this file FIRST before any ETL or data loading script
-- =============================================================================
--  Execution order:
--    1. Run this file  → creates all tables
--    2. Run 02_populate_dimensions.py → loads real data into dimensions
--    3. Run 03_generate_synthetic.py  → generates and loads synthetic data
-- =============================================================================

-- Drop schema and recreate cleanly (safe to re-run during development)
DROP SCHEMA IF EXISTS blood_bank CASCADE;
CREATE SCHEMA blood_bank;
SET search_path TO blood_bank;

-- =============================================================================
-- DIMENSION TABLES  (populated with REAL data first)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- DIM_DATE
-- 730 rows — one per calendar day for 2 years (2023-01-01 to 2024-12-31)
-- All Pakistani seasonal flags are set here so every query can filter by season
-- -----------------------------------------------------------------------------
CREATE TABLE dim_date (
    date_key            INT             PRIMARY KEY,    -- YYYYMMDD integer e.g. 20230115
    full_date           DATE            NOT NULL UNIQUE,
    day_of_week         VARCHAR(10)     NOT NULL,       -- Monday, Tuesday …
    day_number          SMALLINT        NOT NULL,       -- 1 (Mon) to 7 (Sun)
    week_number         SMALLINT        NOT NULL,       -- ISO week 1–53
    day_of_month        SMALLINT        NOT NULL,
    month_number        SMALLINT        NOT NULL,
    month_name          VARCHAR(10)     NOT NULL,
    quarter             SMALLINT        NOT NULL,       -- 1–4
    year                SMALLINT        NOT NULL,
    is_weekend          BOOLEAN         NOT NULL DEFAULT FALSE,
    is_public_holiday   BOOLEAN         NOT NULL DEFAULT FALSE,
    holiday_name        VARCHAR(80),                    -- NULL if not a holiday
    is_ramadan          BOOLEAN         NOT NULL DEFAULT FALSE,
    is_eid_ul_fitr      BOOLEAN         NOT NULL DEFAULT FALSE,
    is_eid_ul_adha      BOOLEAN         NOT NULL DEFAULT FALSE,
    is_monsoon_season   BOOLEAN         NOT NULL DEFAULT FALSE,  -- July–October
    is_dengue_peak      BOOLEAN         NOT NULL DEFAULT FALSE,  -- Aug–October RWP/ISB
    is_eid_travel_period BOOLEAN        NOT NULL DEFAULT FALSE,  -- 3 days before/after Eid
    season_label        VARCHAR(20)     NOT NULL        -- Spring/Summer/Monsoon/Winter
);

COMMENT ON TABLE dim_date IS
'Calendar dimension with Pakistani public holidays, Ramadan, Eid, and dengue season flags.
 Generated programmatically by 02_populate_dimensions.py.';

-- -----------------------------------------------------------------------------
-- DIM_TEHSIL
-- 6 rows — real geographic data from PBS Census 2023
-- -----------------------------------------------------------------------------
CREATE TABLE dim_tehsil (
    tehsil_key          SERIAL          PRIMARY KEY,
    tehsil_name         VARCHAR(60)     NOT NULL,
    district            VARCHAR(60)     NOT NULL,
    province_territory  VARCHAR(60)     NOT NULL,       -- Punjab / ICT
    population_2023     INT             NOT NULL,       -- PBS Census 2023
    area_sq_km          NUMERIC(8,2),
    hospital_count      SMALLINT,
    blood_bank_count    SMALLINT,
    geographic_zone     VARCHAR(20)     NOT NULL        -- Urban / Peri-Urban
);

COMMENT ON TABLE dim_tehsil IS
'Geographic dimension. 6 rows: Rawalpindi City, Rawalpindi Cantt, Taxila,
 Islamabad Zone-I, Islamabad Zone-II, Islamabad Zone-III.
 Population from PBS Census 2023.';

-- -----------------------------------------------------------------------------
-- DIM_FACILITY
-- 16 rows — real hospitals and blood banks in Rawalpindi & Islamabad
-- -----------------------------------------------------------------------------
CREATE TABLE dim_facility (
    facility_key        SERIAL          PRIMARY KEY,
    facility_code       VARCHAR(10)     NOT NULL UNIQUE,  -- e.g. RGH, HFH, PIMS
    facility_name       VARCHAR(100)    NOT NULL,
    facility_type       VARCHAR(30)     NOT NULL,         -- Government/Military/Private/NGO
    managing_authority  VARCHAR(80),
    city                VARCHAR(30)     NOT NULL,         -- Rawalpindi / Islamabad
    tehsil_key          INT             REFERENCES dim_tehsil(tehsil_key),
    sector_or_area      VARCHAR(30),                      -- e.g. G-8/3, Saddar, Murree Rd
    latitude            NUMERIC(9,6),
    longitude           NUMERIC(9,6),
    total_beds          SMALLINT,
    has_dedicated_blood_bank  BOOLEAN   NOT NULL DEFAULT TRUE,
    accreditation_status      VARCHAR(30),                -- Accredited / Pending / N/A
    daily_transfusion_avg     NUMERIC(6,1),               -- average units/day (calibration)
    is_active           BOOLEAN         NOT NULL DEFAULT TRUE,
    scd_start_date      DATE            NOT NULL DEFAULT CURRENT_DATE,
    scd_end_date        DATE,                             -- NULL = currently active (SCD Type 2)
    scd_is_current      BOOLEAN         NOT NULL DEFAULT TRUE
);

COMMENT ON TABLE dim_facility IS
'16 pilot facilities across Rawalpindi District and Islamabad Capital Territory.
 Includes SCD Type 2 columns to track future changes to facility attributes.';

-- -----------------------------------------------------------------------------
-- DIM_BLOOD_TYPE
-- 8 rows — A+, A-, B+, B-, AB+, AB-, O+, O-
-- Frequencies from Shakir et al. 2012 (Rawalpindi/Islamabad specific)
-- -----------------------------------------------------------------------------
CREATE TABLE dim_blood_type (
    blood_type_key          SERIAL      PRIMARY KEY,
    abo_group               CHAR(2)     NOT NULL,    -- A, B, AB, O
    rh_factor               VARCHAR(10) NOT NULL,    -- Positive / Negative
    full_label              VARCHAR(10) NOT NULL UNIQUE,  -- O-Negative, A-Positive …
    short_code              VARCHAR(4)  NOT NULL UNIQUE,  -- O-, A+, B+, AB- …
    is_universal_donor      BOOLEAN     NOT NULL DEFAULT FALSE,   -- O-Negative only
    is_universal_recipient  BOOLEAN     NOT NULL DEFAULT FALSE,   -- AB-Positive only
    rawalpindi_frequency_pct NUMERIC(5,2) NOT NULL,  -- % of donors in RWP/ISB (Shakir 2012)
    scarcity_rank           SMALLINT    NOT NULL,    -- 1 = rarest, 8 = most common
    safety_threshold_units  SMALLINT    NOT NULL     -- min stock per facility per component
);

COMMENT ON TABLE dim_blood_type IS
'8 ABO/Rh blood type combinations. Frequency percentages are Rawalpindi/Islamabad
 specific from: Shakir CM, Khan SA, Ghani E (2012). Pak Armed Forces Med J 62:304-306.';

-- -----------------------------------------------------------------------------
-- DIM_COMPONENT
-- 5 rows — WHO-standard blood product types with shelf lives
-- -----------------------------------------------------------------------------
CREATE TABLE dim_component (
    component_key           SERIAL      PRIMARY KEY,
    component_name          VARCHAR(40) NOT NULL UNIQUE,
    component_code          VARCHAR(10) NOT NULL UNIQUE,  -- WB, PRBC, PLT, FFP, CRYO
    shelf_life_days         SMALLINT    NOT NULL,
    storage_temp_min_c      NUMERIC(4,1) NOT NULL,
    storage_temp_max_c      NUMERIC(4,1) NOT NULL,
    requires_crossmatch     BOOLEAN     NOT NULL DEFAULT TRUE,
    processing_time_hours   SMALLINT,
    category                VARCHAR(20) NOT NULL          -- Cellular / Plasma / Clotting
);

COMMENT ON TABLE dim_component IS
'5 blood product components per WHO standards.
 Shelf lives: Whole Blood 35d, Packed RBCs 42d, Platelets 5-7d, FFP 12mo, Cryo 12mo.';

-- -----------------------------------------------------------------------------
-- DIM_DONOR
-- ~60,000 rows — SYNTHETIC, calibrated to WHO GDBS demographics
-- -----------------------------------------------------------------------------
CREATE TABLE dim_donor (
    donor_key               SERIAL      PRIMARY KEY,
    donor_hash_id           VARCHAR(32) NOT NULL UNIQUE,  -- MD5 hash, anonymized
    age_group               VARCHAR(15) NOT NULL,         -- 18-24, 25-34, 35-44, 45-54, 55+
    gender                  VARCHAR(10) NOT NULL,
    blood_type_key          INT         REFERENCES dim_blood_type(blood_type_key),
    city                    VARCHAR(30) NOT NULL,
    tehsil_key              INT         REFERENCES dim_tehsil(tehsil_key),
    registration_facility_key INT       REFERENCES dim_facility(facility_key),
    total_donations         SMALLINT    NOT NULL DEFAULT 0,
    first_donation_date     DATE,
    last_donation_date      DATE,
    next_eligible_date      DATE,       -- last_donation_date + 90 days (Pakistan standard)
    donor_category          VARCHAR(20) NOT NULL,  -- Voluntary / Replacement / Family
    is_regular_donor        BOOLEAN     NOT NULL DEFAULT FALSE,  -- 3+ donations
    is_lapsed               BOOLEAN     NOT NULL DEFAULT FALSE,  -- >6 months inactive
    campaign_source         VARCHAR(40),           -- Walk-in / Camp / App / Referral
    registered_date         DATE        NOT NULL
);

COMMENT ON TABLE dim_donor IS
'~60,000 synthetic donor records. Demographics calibrated to WHO GDBS age/gender
 distribution. Donation categories: 10.6% voluntary, 89.4% replacement (WHO Pakistan).';

-- =============================================================================
-- FACT TABLE  (populated with SYNTHETIC data)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- FACT_BLOOD_INVENTORY
-- ~1.2 million rows — daily snapshot per facility × blood type × component
-- 16 facilities × 8 blood types × 5 components × 730 days ≈ 467,200 rows
-- (not all combinations exist at all facilities)
-- -----------------------------------------------------------------------------
CREATE TABLE fact_blood_inventory (
    inventory_key           BIGSERIAL   PRIMARY KEY,

    -- ── Foreign keys to dimensions ──────────────────────────────────────────
    date_key                INT         NOT NULL REFERENCES dim_date(date_key),
    facility_key            INT         NOT NULL REFERENCES dim_facility(facility_key),
    blood_type_key          INT         NOT NULL REFERENCES dim_blood_type(blood_type_key),
    component_key           INT         NOT NULL REFERENCES dim_component(component_key),
    tehsil_key              INT         NOT NULL REFERENCES dim_tehsil(tehsil_key),

    -- ── Core inventory measures ──────────────────────────────────────────────
    units_available         INT         NOT NULL CHECK (units_available >= 0),
    units_collected         INT         NOT NULL DEFAULT 0 CHECK (units_collected >= 0),
    units_transfused        INT         NOT NULL DEFAULT 0 CHECK (units_transfused >= 0),
    units_expired           INT         NOT NULL DEFAULT 0 CHECK (units_expired >= 0),
    units_transferred_in    INT         NOT NULL DEFAULT 0 CHECK (units_transferred_in >= 0),
    units_transferred_out   INT         NOT NULL DEFAULT 0 CHECK (units_transferred_out >= 0),

    -- ── Safety threshold ─────────────────────────────────────────────────────
    safety_threshold        INT         NOT NULL,
    below_threshold_flag    BOOLEAN     NOT NULL GENERATED ALWAYS AS
                                        (units_available < safety_threshold) STORED,

    -- ── Expiry risk (computed by ETL / scoring model) ────────────────────────
    days_to_nearest_expiry  SMALLINT,   -- minimum days remaining across units in stock
    expiry_risk_score       NUMERIC(4,3) CHECK (expiry_risk_score BETWEEN 0 AND 1),
    -- formula: days_remaining / (shelf_life_days × 7d_avg_daily_consumption)
    -- score → 1.0 = high waste risk, triggers inter-facility transfer recommendation

    -- ── Forecasting output (populated by Prophet model in Phase 3) ───────────
    demand_forecast_30d     NUMERIC(8,1),   -- predicted units needed next 30 days
    forecast_generated_at   TIMESTAMP,      -- when the forecast was last computed

    -- ── Audit ────────────────────────────────────────────────────────────────
    created_at              TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,

    -- ── Composite unique constraint: one row per day/facility/type/component ──
    CONSTRAINT uq_daily_snapshot UNIQUE (date_key, facility_key, blood_type_key, component_key)
);

COMMENT ON TABLE fact_blood_inventory IS
'Central fact table. One row = daily snapshot of one blood type + component at one facility.
 below_threshold_flag is a generated column (auto-computed from units_available vs safety_threshold).
 expiry_risk_score populated by scoring model in Phase 3.
 demand_forecast_30d populated by Prophet model in Phase 3.';

-- =============================================================================
-- SUPPORTING TRANSACTION TABLES
-- These feed the fact table through the ETL pipeline
-- =============================================================================

-- Donation events
CREATE TABLE stg_donation_events (
    donation_id         BIGSERIAL   PRIMARY KEY,
    donation_date       DATE        NOT NULL,
    facility_key        INT         REFERENCES dim_facility(facility_key),
    donor_key           INT         REFERENCES dim_donor(donor_key),
    blood_type_key      INT         REFERENCES dim_blood_type(blood_type_key),
    component_key       INT         REFERENCES dim_component(component_key),
    units_donated       SMALLINT    NOT NULL DEFAULT 1,
    donation_category   VARCHAR(20) NOT NULL,  -- Voluntary / Replacement / Family
    camp_or_walkin      VARCHAR(20),
    expiry_date         DATE        NOT NULL,
    created_at          TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Transfusion events
CREATE TABLE stg_transfusion_events (
    transfusion_id      BIGSERIAL   PRIMARY KEY,
    transfusion_date    DATE        NOT NULL,
    facility_key        INT         REFERENCES dim_facility(facility_key),
    blood_type_key      INT         REFERENCES dim_blood_type(blood_type_key),
    component_key       INT         REFERENCES dim_component(component_key),
    units_transfused    SMALLINT    NOT NULL,
    department          VARCHAR(50),  -- Emergency, Surgery, Maternity, ICU, Oncology…
    patient_blood_type_key INT      REFERENCES dim_blood_type(blood_type_key),
    created_at          TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Inter-facility transfer events
CREATE TABLE stg_transfer_events (
    transfer_id         BIGSERIAL   PRIMARY KEY,
    transfer_date       DATE        NOT NULL,
    sending_facility_key    INT     REFERENCES dim_facility(facility_key),
    receiving_facility_key  INT     REFERENCES dim_facility(facility_key),
    blood_type_key      INT         REFERENCES dim_blood_type(blood_type_key),
    component_key       INT         REFERENCES dim_component(component_key),
    units_transferred   SMALLINT    NOT NULL CHECK (units_transferred > 0),
    trigger_reason      VARCHAR(50),  -- ExpiryRisk / Shortage / Routine
    expiry_risk_score_at_transfer NUMERIC(4,3),
    created_at          TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Expiry events
CREATE TABLE stg_expiry_events (
    expiry_id           BIGSERIAL   PRIMARY KEY,
    expiry_recorded_date DATE       NOT NULL,
    facility_key        INT         REFERENCES dim_facility(facility_key),
    blood_type_key      INT         REFERENCES dim_blood_type(blood_type_key),
    component_key       INT         REFERENCES dim_component(component_key),
    units_expired       SMALLINT    NOT NULL,
    collection_date     DATE,
    days_held           SMALLINT,
    created_at          TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- =============================================================================
-- INDEXES  (add after bulk data load for performance)
-- =============================================================================

CREATE INDEX idx_fact_date        ON fact_blood_inventory (date_key);
CREATE INDEX idx_fact_facility    ON fact_blood_inventory (facility_key);
CREATE INDEX idx_fact_blood_type  ON fact_blood_inventory (blood_type_key);
CREATE INDEX idx_fact_component   ON fact_blood_inventory (component_key);
CREATE INDEX idx_fact_below_threshold ON fact_blood_inventory (below_threshold_flag)
    WHERE below_threshold_flag = TRUE;
CREATE INDEX idx_fact_expiry_risk ON fact_blood_inventory (expiry_risk_score)
    WHERE expiry_risk_score > 0.70;
CREATE INDEX idx_donor_blood_type ON dim_donor (blood_type_key);
CREATE INDEX idx_donor_lapsed     ON dim_donor (is_lapsed) WHERE is_lapsed = TRUE;
CREATE INDEX idx_donation_date    ON stg_donation_events (donation_date);
CREATE INDEX idx_transfusion_date ON stg_transfusion_events (transfusion_date);

-- =============================================================================
-- ANALYTICAL VIEWS  (used by Power BI / Tableau — created after data load)
-- =============================================================================

-- View 1: Daily inventory status across all facilities
CREATE VIEW vw_daily_inventory_status AS
SELECT
    d.full_date,
    d.month_name,
    d.year,
    d.is_ramadan,
    d.is_dengue_peak,
    d.is_monsoon_season,
    f.facility_name,
    f.facility_type,
    f.city,
    t.tehsil_name,
    bt.full_label          AS blood_type,
    bt.short_code,
    bt.is_universal_donor,
    c.component_name,
    c.shelf_life_days,
    fi.units_available,
    fi.units_collected,
    fi.units_transfused,
    fi.units_expired,
    fi.units_transferred_in,
    fi.units_transferred_out,
    fi.safety_threshold,
    fi.below_threshold_flag,
    fi.days_to_nearest_expiry,
    fi.expiry_risk_score,
    fi.demand_forecast_30d,
    CASE
        WHEN fi.expiry_risk_score >= 0.90 THEN 'Critical'
        WHEN fi.expiry_risk_score >= 0.70 THEN 'High'
        WHEN fi.expiry_risk_score >= 0.40 THEN 'Medium'
        ELSE 'Low'
    END AS expiry_risk_level,
    CASE
        WHEN fi.below_threshold_flag THEN 'Below Threshold'
        WHEN fi.units_available <= fi.safety_threshold * 1.5 THEN 'Low'
        WHEN fi.units_available <= fi.safety_threshold * 3   THEN 'Adequate'
        ELSE 'Surplus'
    END AS stock_status
FROM fact_blood_inventory fi
JOIN dim_date        d   ON fi.date_key      = d.date_key
JOIN dim_facility    f   ON fi.facility_key  = f.facility_key
JOIN dim_tehsil      t   ON fi.tehsil_key    = t.tehsil_key
JOIN dim_blood_type  bt  ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component   c   ON fi.component_key  = c.component_key
WHERE f.scd_is_current = TRUE;

COMMENT ON VIEW vw_daily_inventory_status IS
'Primary dashboard view. Joins all dimensions to the fact table.
 Includes computed stock_status and expiry_risk_level labels.
 Connect Power BI / Tableau directly to this view.';

-- View 2: 7-day rolling wastage rate per facility
CREATE VIEW vw_wastage_rate AS
SELECT
    d.full_date,
    f.facility_name,
    f.city,
    bt.full_label          AS blood_type,
    c.component_name,
    SUM(fi.units_expired)  OVER w AS rolling_7d_expired,
    SUM(fi.units_collected) OVER w AS rolling_7d_collected,
    CASE
        WHEN SUM(fi.units_collected) OVER w = 0 THEN 0
        ELSE ROUND(
            100.0 * SUM(fi.units_expired) OVER w
            / NULLIF(SUM(fi.units_collected) OVER w, 0), 2
        )
    END AS wastage_rate_pct
FROM fact_blood_inventory fi
JOIN dim_date       d  ON fi.date_key       = d.date_key
JOIN dim_facility   f  ON fi.facility_key   = f.facility_key
JOIN dim_blood_type bt ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c  ON fi.component_key  = c.component_key
WINDOW w AS (
    PARTITION BY fi.facility_key, fi.blood_type_key, fi.component_key
    ORDER BY d.full_date
    ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
);

COMMENT ON VIEW vw_wastage_rate IS
'7-day rolling wastage rate per facility/blood type/component.
 Target: < 10% (WHO recommendation). Pakistan average: 15-25%.';

-- View 3: Facilities currently below safety threshold (alert view)
CREATE VIEW vw_active_shortages AS
SELECT
    d.full_date,
    f.facility_name,
    f.facility_type,
    f.city,
    t.tehsil_name,
    f.latitude,
    f.longitude,
    bt.full_label           AS blood_type,
    bt.is_universal_donor,
    c.component_name,
    fi.units_available,
    fi.safety_threshold,
    fi.safety_threshold - fi.units_available AS shortage_gap,
    fi.demand_forecast_30d
FROM fact_blood_inventory fi
JOIN dim_date       d  ON fi.date_key       = d.date_key
JOIN dim_facility   f  ON fi.facility_key   = f.facility_key
JOIN dim_tehsil     t  ON fi.tehsil_key     = t.tehsil_key
JOIN dim_blood_type bt ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c  ON fi.component_key  = c.component_key
WHERE fi.below_threshold_flag = TRUE
  AND f.scd_is_current        = TRUE
ORDER BY d.full_date DESC, shortage_gap DESC;

COMMENT ON VIEW vw_active_shortages IS
'Real-time shortage alert view. Filters only below-threshold rows.
 Used for the alert panel in the operational dashboard.
 In production, refresh this view every hour.';

-- View 4: Inter-facility transfer recommendations
CREATE VIEW vw_transfer_recommendations AS
SELECT
    surplus.facility_name     AS surplus_facility,
    surplus.city              AS surplus_city,
    shortage.facility_name    AS shortage_facility,
    shortage.city             AS shortage_city,
    bt.full_label             AS blood_type,
    c.component_name,
    surplus_fi.units_available AS surplus_units,
    surplus_fi.expiry_risk_score,
    surplus_fi.days_to_nearest_expiry,
    shortage_fi.units_available AS shortage_units,
    shortage_fi.safety_threshold,
    LEAST(
        surplus_fi.units_available - surplus_fi.safety_threshold,
        shortage_fi.safety_threshold - shortage_fi.units_available
    ) AS recommended_transfer_units
FROM fact_blood_inventory surplus_fi
JOIN fact_blood_inventory shortage_fi
    ON  surplus_fi.blood_type_key = shortage_fi.blood_type_key
    AND surplus_fi.component_key  = shortage_fi.component_key
    AND surplus_fi.date_key       = shortage_fi.date_key
    AND surplus_fi.facility_key  != shortage_fi.facility_key
JOIN dim_facility   surplus  ON surplus_fi.facility_key  = surplus.facility_key
JOIN dim_facility   shortage ON shortage_fi.facility_key = shortage.facility_key
JOIN dim_blood_type bt ON surplus_fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c  ON surplus_fi.component_key  = c.component_key
WHERE surplus_fi.expiry_risk_score >= 0.70       -- surplus facility has high waste risk
  AND shortage_fi.below_threshold_flag = TRUE     -- shortage facility is below threshold
  AND surplus_fi.units_available > surplus_fi.safety_threshold
  AND surplus.scd_is_current  = TRUE
  AND shortage.scd_is_current = TRUE;

COMMENT ON VIEW vw_transfer_recommendations IS
'Matches facilities with surplus + high expiry risk against those with shortage.
 Core output of the expiry risk module. Drives the transfer recommendation panel.';

-- View 5: Donor activity summary
CREATE VIEW vw_donor_activity AS
SELECT
    f.facility_name         AS registration_facility,
    f.city,
    t.tehsil_name,
    bt.full_label           AS blood_type,
    d.age_group,
    d.gender,
    d.donor_category,
    COUNT(*)                AS total_donors,
    SUM(d.total_donations)  AS total_donations,
    SUM(CASE WHEN d.is_regular_donor THEN 1 ELSE 0 END) AS regular_donors,
    SUM(CASE WHEN d.is_lapsed        THEN 1 ELSE 0 END) AS lapsed_donors,
    ROUND(100.0 * SUM(CASE WHEN d.is_regular_donor THEN 1 ELSE 0 END)
          / NULLIF(COUNT(*), 0), 1) AS regular_donor_pct,
    ROUND(100.0 * SUM(CASE WHEN d.is_lapsed THEN 1 ELSE 0 END)
          / NULLIF(COUNT(*), 0), 1) AS lapsed_donor_pct
FROM dim_donor d
JOIN dim_facility   f  ON d.registration_facility_key = f.facility_key
JOIN dim_tehsil     t  ON d.tehsil_key                = t.tehsil_key
JOIN dim_blood_type bt ON d.blood_type_key            = bt.blood_type_key
GROUP BY
    f.facility_name, f.city, t.tehsil_name,
    bt.full_label, d.age_group, d.gender, d.donor_category;

COMMENT ON VIEW vw_donor_activity IS
'Donor base health by facility, blood type, and demographics.
 Use for the donor re-engagement analysis in the strategic dashboard.';

-- =============================================================================
-- QUICK VERIFICATION QUERIES  (run after data load to confirm everything works)
-- =============================================================================
-- SELECT COUNT(*) FROM dim_date;            -- expect 730
-- SELECT COUNT(*) FROM dim_tehsil;          -- expect 6
-- SELECT COUNT(*) FROM dim_facility;        -- expect 16
-- SELECT COUNT(*) FROM dim_blood_type;      -- expect 8
-- SELECT COUNT(*) FROM dim_component;       -- expect 5
-- SELECT COUNT(*) FROM dim_donor;           -- expect ~60,000
-- SELECT COUNT(*) FROM fact_blood_inventory;-- expect ~400,000-500,000
-- SELECT * FROM vw_active_shortages LIMIT 10;
-- SELECT * FROM vw_transfer_recommendations LIMIT 5;
-- SELECT wastage_rate_pct FROM vw_wastage_rate WHERE wastage_rate_pct > 20 LIMIT 10;

-- =============================================================================
-- END OF SCHEMA DDL
-- =============================================================================
