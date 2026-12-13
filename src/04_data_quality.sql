-- =============================================================================
-- 04_data_quality.sql
--
-- Purpose : Run a few simple checks on the pipeline output and store the
--           results, so we can see at a glance if something went wrong.
-- Inputs  : Bronze, Silver and Gold tables
-- Outputs : city_pulse.audit.dq_results  (one row per check, rebuilt each run)
-- Pipeline: Step 4, the last step.
--
-- Each check counts "bad" rows. 0 bad rows = PASS.
-- =============================================================================

CREATE OR REPLACE TABLE city_pulse.audit.dq_results AS
WITH checks AS (
  SELECT 'silver has rows' AS check_name,
         CASE WHEN COUNT(*) > 0 THEN 0 ELSE 1 END AS bad_rows
  FROM city_pulse.silver.service_requests

  UNION ALL
  SELECT 'unique_key is never null', COUNT_IF(unique_key IS NULL)
  FROM city_pulse.silver.service_requests

  UNION ALL
  -- After dedupe every unique_key must appear exactly once.
  SELECT 'unique_key is unique', COUNT(*) - COUNT(DISTINCT unique_key)
  FROM city_pulse.silver.service_requests

  UNION ALL
  SELECT 'created_at is never null', COUNT_IF(created_at IS NULL)
  FROM city_pulse.silver.service_requests

  UNION ALL
  SELECT 'hours_to_close is never negative', COUNT_IF(hours_to_close < 0)
  FROM city_pulse.silver.service_requests

  UNION ALL
  SELECT 'borough is a known value',
         COUNT_IF(borough NOT IN ('BRONX', 'BROOKLYN', 'MANHATTAN', 'QUEENS', 'STATEN ISLAND', 'UNKNOWN'))
  FROM city_pulse.silver.service_requests

  UNION ALL
  -- Every day with 311 data should have a weather row, otherwise the Gold join drops that day.
  SELECT 'every 311 day has weather', COUNT(DISTINCT r.created_day)
  FROM city_pulse.silver.service_requests AS r
  LEFT JOIN city_pulse.silver.weather_daily AS w ON r.created_day = w.weather_day
  WHERE w.weather_day IS NULL

  UNION ALL
  -- Not a failure by itself, but we want to see how many rows were rejected. 1% is our limit.
  SELECT 'rejected rows under 1%',
         CASE WHEN (SELECT COUNT(*) FROM city_pulse.silver.service_requests_rejected)
                   > 0.01 * (SELECT COUNT(*) FROM city_pulse.silver.service_requests)
              THEN 1 ELSE 0 END
)
SELECT
  check_name,
  bad_rows,
  CASE WHEN bad_rows = 0 THEN 'PASS' ELSE 'FAIL' END AS result,
  current_timestamp() AS checked_at
FROM checks;
