-- =============================================================================
-- 01_bronze.sql
--
-- Purpose : Load the raw JSON files from the landing Volume into Bronze tables,
--           unchanged, plus two columns that say where and when each row came from.
-- Inputs  : /Volumes/city_pulse/bronze/landing/nyc_311/<day>/*.json.gz
--           /Volumes/city_pulse/bronze/landing/weather/<day>/*.json.gz
-- Outputs : city_pulse.bronze.nyc_311_raw
--           city_pulse.bronze.weather_raw
-- Pipeline: Step 1, after the extract scripts have uploaded files.
--
-- Simple approach: we rebuild the Bronze tables from all files on every run
-- (CREATE OR REPLACE). Fine for our data size. A bigger project would use
-- Auto Loader to read only new files.
-- =============================================================================


-- read_files() reads every file matching the path pattern into a table.
--   * format 'json' + the .gz extension: Spark unzips and parses JSON Lines itself.
--   * the */ in the path means "every day folder".
--   * read_files adds a _rescued_data column automatically. Any value that does
--     not fit the inferred schema lands there instead of being lost.
-- _metadata.file_path is a hidden column with the full path of the source file.
-- We keep it as _source_file so every row can be traced back to its file
-- (and Silver uses it to pick the newest version of a request).
CREATE OR REPLACE TABLE city_pulse.bronze.nyc_311_raw AS
SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM read_files(
  '/Volumes/city_pulse/bronze/landing/nyc_311/*/*.json.gz',
  format => 'json'
);


-- Same for weather. Each file holds one line that looks like the API response
-- for one day: a "daily" object whose fields are arrays with one value each.
CREATE OR REPLACE TABLE city_pulse.bronze.weather_raw AS
SELECT
  *,
  _metadata.file_path AS _source_file,
  current_timestamp() AS _ingested_at
FROM read_files(
  '/Volumes/city_pulse/bronze/landing/weather/*/*.json.gz',
  format => 'json'
);
