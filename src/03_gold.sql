-- =============================================================================
-- 03_gold.sql
--
-- Purpose : One small table per business question, ready for a dashboard.
-- Inputs  : city_pulse.silver.service_requests, city_pulse.silver.weather_daily
-- Outputs : city_pulse.gold.top_complaints_by_borough
--           city_pulse.gold.agency_response_times
--           city_pulse.gold.daily_complaints_weather
-- Pipeline: Step 3, after 02_silver.sql.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- Question 1: What are the top complaint types in each borough?
-- RANK() numbers complaint types inside each borough (PARTITION BY borough),
-- biggest first. We keep the top 10 per borough.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.gold.top_complaints_by_borough AS
SELECT *
FROM (
  SELECT
    borough,
    complaint_type,
    COUNT(*) AS requests,
    RANK() OVER (PARTITION BY borough ORDER BY COUNT(*) DESC) AS rank_in_borough
  FROM city_pulse.silver.service_requests
  WHERE borough <> 'UNKNOWN'
  GROUP BY borough, complaint_type
)
WHERE rank_in_borough <= 10;


-- -----------------------------------------------------------------------------
-- Question 2: How fast does each agency close requests?
-- We use the median (middle value), not the average: a few requests that take
-- weeks would pull an average far up. p90 = 90% of requests closed within this time.
-- percentile_approx(column, 0.5) gives the median.
-- We also show how many are still open, because those are not in the times yet.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.gold.agency_response_times AS
SELECT
  agency,
  COUNT(*)                                             AS requests,
  COUNT(hours_to_close)                                AS closed_requests,
  COUNT(*) - COUNT(hours_to_close)                     AS not_closed_requests,
  ROUND(percentile_approx(hours_to_close, 0.5), 1)     AS median_hours_to_close,
  ROUND(percentile_approx(hours_to_close, 0.9), 1)     AS p90_hours_to_close
FROM city_pulse.silver.service_requests
GROUP BY agency;


-- -----------------------------------------------------------------------------
-- Question 3: Does the weather change complaints?
-- One row per day: number of requests (total and a few weather-sensitive
-- types) next to that day's weather. COUNT_IF() counts rows where a condition is true.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE city_pulse.gold.daily_complaints_weather AS
SELECT
  r.created_day,
  DAYOFWEEK(r.created_day) IN (1, 7)                                AS is_weekend,
  COUNT(*)                                                          AS requests,
  COUNT_IF(r.complaint_type LIKE 'Noise%')                          AS noise_requests,
  COUNT_IF(r.complaint_type IN ('Heat/Hot Water'))                  AS heat_requests,
  COUNT_IF(r.complaint_type IN ('Sewer', 'Water Leak', 'Sewer Maintenance')) AS water_requests,
  w.temp_mean_c,
  w.precipitation_mm,
  w.day_type
FROM city_pulse.silver.service_requests AS r
JOIN city_pulse.silver.weather_daily AS w
  ON r.created_day = w.weather_day
GROUP BY r.created_day, w.temp_mean_c, w.precipitation_mm, w.day_type;
