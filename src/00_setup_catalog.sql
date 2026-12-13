-- =============================================================================
-- 00_setup_catalog.sql
--
-- Purpose : Create the Unity Catalog objects the whole pipeline lives in:
--           one catalog, four schemas (bronze, silver, gold, audit) and the
--           landing Volume where raw JSON files are dropped.
-- Inputs  : None. Run once by hand in the Databricks SQL editor.
-- Outputs : catalog city_pulse
--           schemas city_pulse.bronze / silver / gold / audit
--           volume  city_pulse.bronze.landing  (/Volumes/city_pulse/bronze/landing)
-- Pipeline: Step 0. Everything else (extract upload, Bronze, Silver, Gold,
--           data quality) writes into the objects created here.
--
-- Every statement uses IF NOT EXISTS, so the script is safe to run again.
-- Running it twice changes nothing and does not throw errors.
--
-- Note for Free Edition: if CREATE CATALOG is refused, create the catalog
-- "city_pulse" in Catalog Explorer (Catalog > + > Create catalog, default
-- storage), then run the rest of this script from the CREATE SCHEMA lines.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 1. Catalog
-- Unity Catalog uses a three-level namespace: catalog.schema.object.
-- We give the project its own catalog so all its tables, volumes and
-- permissions are grouped in one place and never mix with other work.
-- -----------------------------------------------------------------------------
CREATE CATALOG IF NOT EXISTS city_pulse
COMMENT 'NYC City Pulse: 311 service requests and weather, medallion architecture';

-- From here on we always write the full name (city_pulse.bronze, not just
-- bronze). We could set a default with USE CATALOG, but full names keep every
-- statement self-contained: each one can run on its own, e.g. through the
-- SQL Statement API, which executes one statement per call and forgets any
-- USE CATALOG from the previous call.


-- -----------------------------------------------------------------------------
-- 2. Schemas (one per medallion layer, plus audit)
-- A schema is a folder of tables inside a catalog. We split the layers into
-- separate schemas so it is always obvious how "trusted" a table is, and so
-- we could grant access per layer later (e.g. analysts only read gold).
-- -----------------------------------------------------------------------------

-- Bronze: raw data exactly as the APIs returned it, plus load metadata
-- (_source_file, _ingested_at). We never fix data here, so we can always
-- replay the pipeline from the original records.
CREATE SCHEMA IF NOT EXISTS city_pulse.bronze
COMMENT 'Raw ingested data, append-only, no cleaning';

-- Silver: cleaned, typed and de-duplicated records. Bad rows go to a
-- quarantine table with a reject_reason instead of being silently dropped.
CREATE SCHEMA IF NOT EXISTS city_pulse.silver
COMMENT 'Cleaned, validated and de-duplicated data';

-- Gold: star schema (dimensions + fact) and aggregates shaped for the
-- dashboard and the business questions.
CREATE SCHEMA IF NOT EXISTS city_pulse.gold
COMMENT 'Business-ready star schema and aggregates for reporting';

-- Audit: results of the data quality checks, kept apart from business data
-- so the dashboard tables stay clean.
CREATE SCHEMA IF NOT EXISTS city_pulse.audit
COMMENT 'Data quality results and pipeline run metadata';


-- -----------------------------------------------------------------------------
-- 3. Landing Volume
-- A Volume is governed file storage inside Unity Catalog. Tables hold rows;
-- Volumes hold files (our raw JSON). The extract scripts upload one JSON file
-- per day here, and Auto Loader in the Bronze step picks them up.
--
-- We use a MANAGED volume (no LOCATION clause): Databricks decides where the
-- files are physically stored. That is the only simple option on Free Edition
-- and means we do not need to manage any cloud storage credentials ourselves.
-- -----------------------------------------------------------------------------
CREATE VOLUME IF NOT EXISTS city_pulse.bronze.landing
COMMENT 'Raw JSON files from the 311 and Open-Meteo APIs, one file per day';


-- -----------------------------------------------------------------------------
-- 4. Quick checks
-- We should see bronze, silver, gold and audit (plus the built-in
-- information_schema and default), and the landing volume.
-- -----------------------------------------------------------------------------
SHOW SCHEMAS IN city_pulse;

SHOW VOLUMES IN city_pulse.bronze;
