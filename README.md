# Blood Bank Data Warehouse — Rawalpindi & Islamabad
## Riphah International University | DWBI Project

---

## Project Folder Structure

```
blood_bank_dw/
│
├── sql/
│   └── 01_schema_ddl.sql          ← RUN FIRST — creates all tables and views
│
├── etl/
│   ├── 02_populate_dimensions.py  ← RUN SECOND — loads real data into dimensions
│   └── 03_generate_synthetic.py   ← RUN THIRD — generates synthetic fact data
│
├── data/
│   ├── raw/                       ← put any downloaded real data files here
│   └── synthetic/                 ← generated CSVs saved here before DB load
│
└── docs/
    └── README.md                  ← this file
```

---

## One-Time Setup (do this before running any scripts)

### Step 1 — Install PostgreSQL
1. Download PostgreSQL 16 from https://www.postgresql.org/download/windows/
2. Install with default settings
3. Remember the password you set for the `postgres` user
4. Open pgAdmin (installed with PostgreSQL)

### Step 2 — Create the database
In pgAdmin:
1. Right-click "Databases" → Create → Database
2. Name it: `blood_bank_dw`
3. Click Save

### Step 3 — Install Python libraries
Open Command Prompt and run:
```
pip install pandas sqlalchemy psycopg2-binary numpy faker scikit-learn prophet
```

### Step 4 — Update the password in scripts
In `02_populate_dimensions.py`, line 30:
```python
"password": "your_password",   # ← change this to your PostgreSQL password
```
Do the same in `03_generate_synthetic.py`.

---

## Execution Order — Follow This Exactly

### Run 1: Create the schema
In pgAdmin → Query Tool → open `sql/01_schema_ddl.sql` → click Run (F5)

Expected output: No errors. Tables created in `blood_bank` schema.

Verify:
```sql
SET search_path TO blood_bank;
SELECT table_name FROM information_schema.tables WHERE table_schema = 'blood_bank';
```
You should see: dim_date, dim_tehsil, dim_facility, dim_blood_type, dim_component,
dim_donor, fact_blood_inventory, stg_donation_events, stg_transfusion_events,
stg_transfer_events, stg_expiry_events

---

### Run 2: Load real dimension data
```
python etl/02_populate_dimensions.py
```

Expected output:
```
✓ DIM_DATE       730 rows
✓ DIM_TEHSIL       6 rows
✓ DIM_FACILITY    16 rows
✓ DIM_BLOOD_TYPE   8 rows
✓ DIM_COMPONENT    5 rows
ALL DIMENSIONS LOADED SUCCESSFULLY
```

---

### Run 3: Generate synthetic data
```
python etl/03_generate_synthetic.py
```

Expected output:
```
✓ DIM_DONOR            ~60,000 rows
✓ STG_DONATION_EVENTS  ~80,000 rows
✓ STG_TRANSFUSION_EVENTS ~70,000 rows
✓ STG_EXPIRY_EVENTS    ~12,000 rows
✓ STG_TRANSFER_EVENTS   ~5,000 rows
✓ FACT_BLOOD_INVENTORY ~400,000 rows
```
This script will take 5–15 minutes depending on your machine.

---

## Verification Queries (run in pgAdmin after all 3 scripts)

```sql
SET search_path TO blood_bank;

-- Check row counts
SELECT COUNT(*) FROM dim_date;             -- 730
SELECT COUNT(*) FROM dim_tehsil;           -- 6
SELECT COUNT(*) FROM dim_facility;         -- 16
SELECT COUNT(*) FROM dim_blood_type;       -- 8
SELECT COUNT(*) FROM dim_component;        -- 5
SELECT COUNT(*) FROM dim_donor;            -- ~60,000
SELECT COUNT(*) FROM fact_blood_inventory; -- ~400,000

-- Test the views
SELECT * FROM vw_active_shortages LIMIT 10;
SELECT * FROM vw_transfer_recommendations LIMIT 5;
SELECT facility_name, blood_type, wastage_rate_pct
  FROM vw_wastage_rate
 WHERE wastage_rate_pct > 15
 LIMIT 10;

-- Sample inventory check
SELECT full_date, facility_name, blood_type, units_available, stock_status
  FROM vw_daily_inventory_status
 WHERE full_date = '2023-07-15'
 ORDER BY facility_name, blood_type;
```

---

## Connecting Power BI to PostgreSQL

1. Open Power BI Desktop
2. Home → Get Data → PostgreSQL database
3. Server: `localhost`
4. Database: `blood_bank_dw`
5. Data Connectivity mode: Import (for prototype) or DirectQuery (for live demo)
6. When asked for tables, select the 5 views:
   - `blood_bank.vw_daily_inventory_status`
   - `blood_bank.vw_wastage_rate`
   - `blood_bank.vw_active_shortages`
   - `blood_bank.vw_transfer_recommendations`
   - `blood_bank.vw_donor_activity`
7. Build your dashboards on top of these views

---

## What Each File Does

| File | Type | What it creates |
|---|---|---|
| `01_schema_ddl.sql` | SQL | All tables, indexes, and 5 analytical views |
| `02_populate_dimensions.py` | Python | 5 dimension tables with real data |
| `03_generate_synthetic.py` | Python | Donors, transactions, and fact table |

---

## Key Calibration Sources

| Data | Source |
|---|---|
| Blood type frequencies (Rawalpindi) | Shakir CM, Khan SA, Ghani E (2012). Pak Armed Forces Med J 62:304-306 |
| Donation category ratio (10.6% voluntary) | WHO Global Blood Safety Report 2021 |
| Wastage rate target (15–25%) | WHO Pakistan Blood Safety Report 2022 |
| Dengue season (Aug–Oct, Rawalpindi) | NIH Pakistan Dengue Surveillance Data |
| Population figures | PBS Census 2023 |
| Ramadan/Eid donation drop (20%) | Fatimid Foundation Published Reports |
