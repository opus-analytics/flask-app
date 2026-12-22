-- Enable schema. Idempotent: re-running is safe on MySQL / TiDB (no stored procedures, no triggers).
-- Times are written by the app in UTC (datetime.utcnow), never by DB defaults.
-- Never put a semicolon inside a comment.

-- Subscription owner must hold a full email address (contributor rows point at the admin's email).
-- Charset and collation are the column's existing ones (production: utf8 / utf8_general_ci, see schema dump).
ALTER TABLE subscription MODIFY owner VARCHAR(255) CHARACTER SET utf8 COLLATE utf8_general_ci NULL DEFAULT NULL;

-- One row per contributor, keyed by email across all owners (an email can belong to one admin only).
CREATE TABLE IF NOT EXISTS enable_members (
  user_email VARCHAR(255) NOT NULL PRIMARY KEY,
  owner_email VARCHAR(255) NOT NULL,
  department VARCHAR(255) NULL,
  manager_name VARCHAR(255) NULL,
  manager_email VARCHAR(255) NULL,
  invite_token_hash CHAR(64) NULL,
  invite_expires_at DATETIME NULL,
  activated_at DATETIME NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_enable_members_owner (owner_email),
  INDEX idx_enable_members_invite (invite_token_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ratings: JSON list of {id, isCore, rating, title}; score is server-computed only.
CREATE TABLE IF NOT EXISTS enable_assessments (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_email VARCHAR(255) NOT NULL,
  owner_email VARCHAR(255) NOT NULL,
  job_function_id INT NOT NULL,
  job_title_id INT NOT NULL,
  years_experience DECIMAL(4,1) NOT NULL,
  ratings JSON NOT NULL,
  score DECIMAL(5,2) NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  INDEX idx_enable_assessments_user (user_email),
  INDEX idx_enable_assessments_owner (owner_email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS enable_assessment_history (
  id INT AUTO_INCREMENT PRIMARY KEY,
  assessment_id INT NOT NULL,
  kind ENUM('self','reassess','endpoint') NOT NULL,
  ratings JSON NULL,
  score DECIMAL(5,2) NOT NULL,
  note TEXT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_enable_history_assessment (assessment_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- token_hash is SHA-256 hex of the emailed token; the raw token is never stored.
CREATE TABLE IF NOT EXISTS enable_reviews (
  id INT AUTO_INCREMENT PRIMARY KEY,
  assessment_id INT NOT NULL,
  kind ENUM('manager','360') NOT NULL,
  reviewer_email VARCHAR(255) NOT NULL,
  token_hash CHAR(64) NOT NULL UNIQUE,
  expires_at DATETIME NOT NULL,
  submitted_at DATETIME NULL,
  ratings JSON NULL,
  score DECIMAL(5,2) NULL,
  comment TEXT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_enable_reviews_assessment (assessment_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Outbound Enable mail, counted per recipient to cap repeats (no more than 3 per recipient per 24 hours).
-- cap_key: the recipient address for invite and notice mail; 'review:<contributor>:<recipient>' for review requests.
CREATE TABLE IF NOT EXISTS enable_mail_log (
  id INT AUTO_INCREMENT PRIMARY KEY,
  cap_key VARCHAR(512) NOT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_enable_mail_cap (cap_key, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
