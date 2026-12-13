-- =============================================================================
-- 02_silver.sql
--
-- Purpose : Clean the raw data: pick the newest version of each record, cast
--           text to proper types, fix known problems found in data profiling,
--           and set aside rows that break basic rules.
-- Inputs  : city_pulse.bronze.nyc_311_raw, city_pulse.bronze.weather_raw
-- Outputs : city_pulse.silver.service_requests          (clean 311 requests)
--           city_pulse.silver.service_requests_rejected (rows that failed a rule, with reject_reason)
--           city_pulse.silver.weather_daily              (one row per day)
-- Pipeline: Step 2, after 01_bronze.sql.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 1. Clean 311 requests
--
-- Dedupe: the same request can arrive in several files, because the extract
-- re-pulls recent days. ROW_NUMBER() numbers the copies of each unique_key,
-- newest file first (file names contain the run time, so a later name = newer).
-- QUALIFY keeps only row number 1. It is like a WHERE clause for window functions.
--
-- Rule: a request closed before it was created is impossible, so it goes to
-- the rejected table instead (section 2), not here.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.silver.service_requests AS
WITH latest AS (
  SELECT *
  FROM city_pulse.bronze.nyc_311_raw
  QUALIFY ROW_NUMBER() OVER (PARTITION BY unique_key ORDER BY _source_file DESC) = 1
)
SELECT
  CAST(unique_key AS STRING)                         AS unique_key,
  -- Timestamps arrive as text like 2026-12-01T09:50:43.000 (New York local time).
  CAST(created_date AS TIMESTAMP)                    AS created_at,
  CAST(closed_date AS TIMESTAMP)                     AS closed_at,
  CAST(created_date AS DATE)                         AS created_day,
  agency,
  -- HPD writes some types in UPPERCASE ("HEAT/HOT WATER") and some in Title Case.
  -- We make them all look the same: lower-case everything, then INITCAP()
  -- capitalises each word. The two REPLACE calls add and remove a space after "/"
  -- so the word after a slash is capitalised too ("Heat/Hot Water").
  REPLACE(INITCAP(REPLACE(LOWER(TRIM(complaint_type)), '/', '/ ')), '/ ', '/') AS complaint_type,
  complaint_type                                     AS complaint_type_raw,
  descriptor,
  -- 'Unspecified' is a placeholder, not a borough. We label it clearly instead.
  CASE WHEN borough IS NULL OR borough = 'Unspecified' THEN 'UNKNOWN' ELSE borough END AS borough,
  status,
  open_data_channel_type                             AS channel,
  incident_zip,
  CAST(latitude AS DOUBLE)                           AS latitude,
  CAST(longitude AS DOUBLE)                          AS longitude,
  -- Hours from created to closed, only when the request is really closed.
  -- unix_timestamp() turns a timestamp into seconds, so the difference / 3600 = hours.
  CASE
    WHEN status = 'Closed' AND closed_date IS NOT NULL
    THEN ROUND((unix_timestamp(CAST(closed_date AS TIMESTAMP)) - unix_timestamp(CAST(created_date AS TIMESTAMP))) / 3600, 2)
  END                                                AS hours_to_close,
  _source_file
FROM latest
WHERE closed_date IS NULL
   OR CAST(closed_date AS TIMESTAMP) >= CAST(created_date AS TIMESTAMP);


-- -----------------------------------------------------------------------------
-- 2. Rejected 311 rows (quarantine)
-- We keep bad rows with the reason, instead of silently dropping them, so we
-- can count them and look at them later.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.silver.service_requests_rejected AS
WITH latest AS (
  SELECT *
  FROM city_pulse.bronze.nyc_311_raw
  QUALIFY ROW_NUMBER() OVER (PARTITION BY unique_key ORDER BY _source_file DESC) = 1
)
SELECT
  *,
  'closed_before_created' AS reject_reason
FROM latest
WHERE CAST(closed_date AS TIMESTAMP) < CAST(created_date AS TIMESTAMP);


-- -----------------------------------------------------------------------------
-- 3. Daily weather
-- Each Bronze row holds arrays with one value, so [0] takes that single value.
-- We dedupe on the day the same way, newest file wins.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.silver.weather_daily AS
SELECT
  CAST(daily.time[0] AS DATE)                   AS weather_day,
  CAST(daily.temperature_2m_max[0] AS DOUBLE)   AS temp_max_c,
  CAST(daily.temperature_2m_min[0] AS DOUBLE)   AS temp_min_c,
  CAST(daily.temperature_2m_mean[0] AS DOUBLE)  AS temp_mean_c,
  CAST(daily.precipitation_sum[0] AS DOUBLE)    AS precipitation_mm,
  CAST(daily.rain_sum[0] AS DOUBLE)             AS rain_mm,
  CAST(daily.snowfall_sum[0] AS DOUBLE)         AS snowfall_cm,
  CAST(daily.wind_speed_10m_max[0] AS DOUBLE)   AS wind_max_kmh,
  -- A simple label that makes the weather question easy to answer.
  CASE WHEN daily.precipitation_sum[0] >= 1 THEN 'Rainy' ELSE 'Dry' END AS day_type
FROM city_pulse.bronze.weather_raw
QUALIFY ROW_NUMBER() OVER (PARTITION BY daily.time[0] ORDER BY _source_file DESC) = 1;
