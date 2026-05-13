SET search_path TO blood_bank;

-- ── STEP 1: Drop all 5 views that depend on dim_blood_type ──────────────────
DROP VIEW IF EXISTS vw_transfer_recommendations CASCADE;
DROP VIEW IF EXISTS vw_active_shortages         CASCADE;
DROP VIEW IF EXISTS vw_wastage_rate             CASCADE;
DROP VIEW IF EXISTS vw_daily_inventory_status   CASCADE;
DROP VIEW IF EXISTS vw_donor_activity           CASCADE;

-- ── STEP 2: Widen the problem columns ───────────────────────────────────────
ALTER TABLE dim_blood_type ALTER COLUMN full_label  TYPE VARCHAR(20);
ALTER TABLE dim_blood_type ALTER COLUMN rh_factor   TYPE VARCHAR(20);
ALTER TABLE dim_blood_type ALTER COLUMN abo_group   TYPE VARCHAR(5);

-- Verify
SELECT column_name, character_maximum_length
FROM   information_schema.columns
WHERE  table_schema = 'blood_bank'
  AND  table_name   = 'dim_blood_type'
  AND  column_name  IN ('full_label','rh_factor','abo_group');
-- Expected: full_label=20, rh_factor=20, abo_group=5

-- ── STEP 3: Recreate all 5 views ─────────────────────────────────────────────

-- View 1 ─────────────────────────────────────────────────────────────────────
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
        WHEN fi.below_threshold_flag                          THEN 'Below Threshold'
        WHEN fi.units_available <= fi.safety_threshold * 1.5 THEN 'Low'
        WHEN fi.units_available <= fi.safety_threshold * 3   THEN 'Adequate'
        ELSE 'Surplus'
    END AS stock_status
FROM fact_blood_inventory fi
JOIN dim_date       d   ON fi.date_key       = d.date_key
JOIN dim_facility   f   ON fi.facility_key   = f.facility_key
JOIN dim_tehsil     t   ON fi.tehsil_key     = t.tehsil_key
JOIN dim_blood_type bt  ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c   ON fi.component_key  = c.component_key
WHERE f.scd_is_current = TRUE;

-- View 2 ─────────────────────────────────────────────────────────────────────
CREATE VIEW vw_wastage_rate AS
SELECT
    d.full_date,
    f.facility_name,
    f.city,
    bt.full_label   AS blood_type,
    c.component_name,
    SUM(fi.units_expired)   OVER w AS rolling_7d_expired,
    SUM(fi.units_collected) OVER w AS rolling_7d_collected,
    CASE
        WHEN SUM(fi.units_collected) OVER w = 0 THEN 0
        ELSE ROUND(
            100.0 * SUM(fi.units_expired) OVER w
            / NULLIF(SUM(fi.units_collected) OVER w, 0), 2)
    END AS wastage_rate_pct
FROM fact_blood_inventory fi
JOIN dim_date       d   ON fi.date_key       = d.date_key
JOIN dim_facility   f   ON fi.facility_key   = f.facility_key
JOIN dim_blood_type bt  ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c   ON fi.component_key  = c.component_key
WINDOW w AS (
    PARTITION BY fi.facility_key, fi.blood_type_key, fi.component_key
    ORDER BY d.full_date
    ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
);

-- View 3 ─────────────────────────────────────────────────────────────────────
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
JOIN dim_date       d   ON fi.date_key       = d.date_key
JOIN dim_facility   f   ON fi.facility_key   = f.facility_key
JOIN dim_tehsil     t   ON fi.tehsil_key     = t.tehsil_key
JOIN dim_blood_type bt  ON fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c   ON fi.component_key  = c.component_key
WHERE fi.below_threshold_flag = TRUE
  AND f.scd_is_current        = TRUE
ORDER BY d.full_date DESC, shortage_gap DESC;

-- View 4 ─────────────────────────────────────────────────────────────────────
CREATE VIEW vw_transfer_recommendations AS
SELECT
    surplus.facility_name   AS surplus_facility,
    surplus.city            AS surplus_city,
    shortage.facility_name  AS shortage_facility,
    shortage.city           AS shortage_city,
    bt.full_label           AS blood_type,
    c.component_name,
    surplus_fi.units_available        AS surplus_units,
    surplus_fi.expiry_risk_score,
    surplus_fi.days_to_nearest_expiry,
    shortage_fi.units_available       AS shortage_units,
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
JOIN dim_blood_type bt       ON surplus_fi.blood_type_key = bt.blood_type_key
JOIN dim_component  c        ON surplus_fi.component_key  = c.component_key
WHERE surplus_fi.expiry_risk_score  >= 0.70
  AND shortage_fi.below_threshold_flag = TRUE
  AND surplus_fi.units_available    >  surplus_fi.safety_threshold
  AND surplus.scd_is_current  = TRUE
  AND shortage.scd_is_current = TRUE;

-- View 5 ─────────────────────────────────────────────────────────────────────
CREATE VIEW vw_donor_activity AS
SELECT
    f.facility_name         AS registration_facility,
    f.city,
    t.tehsil_name,
    bt.full_label           AS blood_type,
    d.age_group,
    d.gender,
    d.donor_category,
    COUNT(*)                                                          AS total_donors,
    SUM(d.total_donations)                                            AS total_donations,
    SUM(CASE WHEN d.is_regular_donor THEN 1 ELSE 0 END)              AS regular_donors,
    SUM(CASE WHEN d.is_lapsed        THEN 1 ELSE 0 END)              AS lapsed_donors,
    ROUND(100.0 * SUM(CASE WHEN d.is_regular_donor THEN 1 ELSE 0 END)
          / NULLIF(COUNT(*), 0), 1)                                   AS regular_donor_pct,
    ROUND(100.0 * SUM(CASE WHEN d.is_lapsed THEN 1 ELSE 0 END)
          / NULLIF(COUNT(*), 0), 1)                                   AS lapsed_donor_pct
FROM dim_donor d
JOIN dim_facility   f   ON d.registration_facility_key = f.facility_key
JOIN dim_tehsil     t   ON d.tehsil_key                = t.tehsil_key
JOIN dim_blood_type bt  ON d.blood_type_key            = bt.blood_type_key
GROUP BY
    f.facility_name, f.city, t.tehsil_name,
    bt.full_label, d.age_group, d.gender, d.donor_category;

-- ── STEP 4: Confirm views are back ───────────────────────────────────────────
SELECT viewname
FROM   pg_views
WHERE  schemaname = 'blood_bank'
ORDER  BY viewname;
-- Expected 5 rows:
--   vw_active_shortages
--   vw_daily_inventory_status
--   vw_donor_activity
--   vw_transfer_recommendations
--   vw_wastage_rate
