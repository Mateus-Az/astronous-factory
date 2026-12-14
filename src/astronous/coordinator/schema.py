"""The tables. Times are seconds since the epoch by the coordinator's clock; structured values are JSON text.

A script in Python rather than a `.sql` file, so that it is installed with the package like any other module.
"""

VERSION = "1"

ADDITIONS = """
CREATE TABLE IF NOT EXISTS quota_readings (
  account TEXT NOT NULL, window_name TEXT NOT NULL, read_at REAL NOT NULL, used_percent REAL NOT NULL,
  resets_at REAL, PRIMARY KEY (account, window_name, read_at)) WITHOUT ROWID;

-- Machines named by the pool of a gate, only once one did not take its work.
CREATE TABLE IF NOT EXISTS pool_machines (
  id TEXT PRIMARY KEY, away_until REAL NOT NULL, reason TEXT NOT NULL) WITHOUT ROWID;
"""
"""Tables that came after version 1. Each opening adds the missing ones, and an older release ignores them."""

SCRIPT = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

CREATE TABLE subjects (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, project TEXT NOT NULL, profile TEXT NOT NULL,
  stage TEXT NOT NULL, entry INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
  priority INTEGER NOT NULL DEFAULT 0, returned INTEGER NOT NULL DEFAULT 0, since REAL NOT NULL,
  ended INTEGER NOT NULL DEFAULT 0, moves INTEGER NOT NULL DEFAULT 0,
  commit_id TEXT NOT NULL DEFAULT '', batch TEXT NOT NULL DEFAULT '', record TEXT NOT NULL);
CREATE INDEX subjects_open ON subjects (project, kind, stage, since) WHERE ended = 0;
CREATE INDEX subjects_batch ON subjects (batch) WHERE batch <> '';

CREATE TABLE facts (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, status TEXT NOT NULL, basis TEXT NOT NULL,
  observed_at REAL NOT NULL, evidence TEXT NOT NULL, reason TEXT NOT NULL) WITHOUT ROWID;

-- Every action that was ordered, under the engine's key. Only those with a `spec` are work for a machine.
CREATE TABLE jobs (
  key TEXT PRIMARY KEY, subject TEXT NOT NULL, kind TEXT NOT NULL, slot TEXT NOT NULL,
  entry INTEGER NOT NULL, basis TEXT NOT NULL, number INTEGER NOT NULL,
  project TEXT NOT NULL DEFAULT '', machine TEXT NOT NULL DEFAULT '', account TEXT NOT NULL DEFAULT '',
  offer TEXT NOT NULL DEFAULT '', uses TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL,
  rank INTEGER NOT NULL DEFAULT 0, spec TEXT NOT NULL DEFAULT '', token TEXT, session TEXT NOT NULL DEFAULT '',
  cause TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
  not_before REAL NOT NULL DEFAULT 0, stop_reason TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, started_at REAL NOT NULL DEFAULT 0, ended_at REAL NOT NULL DEFAULT 0);
CREATE INDEX jobs_queued ON jobs (machine, rank) WHERE status = 'queued';
CREATE INDEX jobs_leased ON jobs (machine) WHERE status = 'leased';
CREATE UNIQUE INDEX jobs_token ON jobs (token) WHERE token IS NOT NULL;
CREATE INDEX jobs_subject ON jobs (subject);
CREATE INDEX jobs_recent ON jobs (created_at, account, project, slot) WHERE account <> '';
-- Partial, or SQLite prefers it to `jobs_queued` and `jobs_leased` and reads all that a machine ever did.
CREATE INDEX jobs_ended ON jobs (machine, ended_at) WHERE ended_at > 0;

CREATE TABLE machines (
  id TEXT PRIMARY KEY, boot_id TEXT NOT NULL DEFAULT '', worker_session TEXT NOT NULL DEFAULT '',
  lease_until REAL NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active',
  measured TEXT NOT NULL DEFAULT '{}', seen_at REAL NOT NULL DEFAULT 0);

CREATE TABLE accounts (
  id TEXT PRIMARY KEY, paused_until REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
  used_percent REAL, observed_at REAL NOT NULL DEFAULT 0);

CREATE TABLE questions (
  id TEXT PRIMARY KEY, purpose TEXT NOT NULL, subject TEXT NOT NULL, fact TEXT NOT NULL,
  entry INTEGER NOT NULL, basis TEXT NOT NULL, text TEXT NOT NULL, options TEXT NOT NULL,
  evidence TEXT NOT NULL, asked_at REAL NOT NULL, answer TEXT, answered_by TEXT, answered_at REAL);
CREATE INDEX questions_open ON questions (asked_at) WHERE answer IS NULL;

CREATE TABLE evidence (
  job_key TEXT NOT NULL, name TEXT NOT NULL, variant TEXT NOT NULL, sha256 TEXT NOT NULL,
  size INTEGER NOT NULL, media_type TEXT NOT NULL, PRIMARY KEY (job_key, name, variant)) WITHOUT ROWID;
CREATE INDEX evidence_content ON evidence (sha256);

CREATE TABLE messages (
  id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, text TEXT NOT NULL, priority TEXT NOT NULL,
  sent_at REAL NOT NULL, overdue_at REAL NOT NULL DEFAULT 0, read_at REAL);
CREATE INDEX messages_unread ON messages (job_key) WHERE read_at IS NULL;

CREATE TABLE journal (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, mode TEXT NOT NULL, record BLOB);
CREATE INDEX journal_time ON journal (at);

CREATE TABLE decisions (
  subject TEXT NOT NULL, journal_id INTEGER NOT NULL, action_key TEXT NOT NULL, rule TEXT NOT NULL,
  reason TEXT NOT NULL, outcome TEXT NOT NULL, facts TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (subject, journal_id, action_key)) WITHOUT ROWID;
CREATE INDEX decisions_cycle ON decisions (journal_id);
"""
