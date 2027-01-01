-- Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
-- SPDX-License-Identifier: MIT-0

-- Least-privilege runtime user for the grocery sample.
-- Run as admin. Replace <AWS_ACCOUNT_ID> and <IAM_ROLE_NAME> first.

-- Aurora DSQL has no plpgsql DO blocks, so there is no IF NOT EXISTS guard here.
-- Re-running errors harmlessly with "role already exists".
CREATE ROLE grocery_app WITH LOGIN;

-- Map the database role 1:1 to the IAM identity that your application runs as.
--   IAM role:  arn:aws:iam::<AWS_ACCOUNT_ID>:role/<IAM_ROLE_NAME>
--   IAM user:  arn:aws:iam::<AWS_ACCOUNT_ID>:user/<IAM_USER_NAME>  (write user/ instead of role/)
-- `aws sts get-caller-identity` shows the account and the name. For an assumed role it prints
-- assumed-role/<IAM_ROLE_NAME>/<session>: use the role name with the role/ form above.
AWS IAM GRANT grocery_app TO 'arn:aws:iam::<AWS_ACCOUNT_ID>:role/<IAM_ROLE_NAME>';

-- Dedicated schema, owned by admin.
CREATE SCHEMA IF NOT EXISTS grocery;
-- CREATE lets the role create its own tables, which it would then own (including the right to
-- alter or drop them). That is a convenience. For stricter least privilege, grant USAGE only and
-- create the tables as admin with python -m src.setup_tables.
GRANT USAGE, CREATE ON SCHEMA grocery TO grocery_app;

-- Runtime privileges: data access only. The role cannot alter or drop tables that admin creates.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA grocery TO grocery_app;
-- GRANT ... ON ALL TABLES only covers tables that exist right now. This default covers the
-- tables admin creates in this schema later (python -m src.setup_tables). Tables the role
-- creates itself it already owns, so they need no grant.
ALTER DEFAULT PRIVILEGES IN SCHEMA grocery
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO grocery_app;
