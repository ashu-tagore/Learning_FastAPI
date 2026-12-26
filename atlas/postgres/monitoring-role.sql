-- The account Grafana and the metrics exporter use (lesson 7.8). Whoever can open Grafana
-- can send any SQL through it, so it can read statistics and two tables, and write nothing.
-- No table here holds what a user typed. Safe to run again.
SELECT 'CREATE ROLE atlas_monitor LOGIN PASSWORD ''atlas-monitor-dev-password'''
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'atlas_monitor') \gexec

GRANT pg_monitor TO atlas_monitor;
GRANT SELECT ON llm_calls, jobs TO atlas_monitor;
