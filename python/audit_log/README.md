# Audit log keyed by time with Aurora DSQL and Psycopg

## Overview

This code example shows an audit log table on Amazon Aurora DSQL whose primary key starts with the event time. Every
new event carries the latest timestamp, so every insert goes to the end of the key range. The example writes audit
events from many connections for 30 seconds, prints the insert rate, then reads the newest events.

## About the code example

The table is stored in time order, so the newest events are the last rows of the table:

```sql
CREATE TABLE audit_log (
    occurred_at TIMESTAMPTZ NOT NULL,
    event_id    UUID        NOT NULL DEFAULT gen_random_uuid(),
    actor_id    TEXT        NOT NULL,
    action      TEXT        NOT NULL,
    resource    TEXT        NOT NULL,
    PRIMARY KEY (occurred_at, event_id)
);
```

The example uses the [Aurora DSQL Python Connector](https://github.com/awslabs/aurora-dsql-connectors/tree/main/python/connector)
connection pool, which generates IAM authentication tokens and retries optimistic concurrency control (OCC) conflicts.

## ⚠️ Important

* Running this code might result in charges to your AWS account.
* The example creates an `audit_log` table and leaves it in place. Drop it when you're done.
* We recommend that you grant your code least privilege. At most, grant only the
  minimum permissions required to perform the task. For more information, see
  [Grant least privilege](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html#grant-least-privilege).
* This code is not tested in every AWS Region. For more information, see
  [AWS Regional Services](https://aws.amazon.com/about-aws/global-infrastructure/regional-product-services).

## Run the example

### Prerequisites

* You must have an AWS account, and have your default credentials and AWS Region
  configured as described in the
  [Globally configuring AWS SDKs and tools](https://docs.aws.amazon.com/credref/latest/refdocs/creds-config-files.html)
  guide.
* [Python 3.8.0](https://www.python.org/) or later.
* You must have an Aurora DSQL cluster. For information about creating an Aurora DSQL cluster, see the
  [Getting started with Aurora DSQL](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/getting-started.html)
  guide.

### Set up environment for examples

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run the code

```bash
# e.g. "admin"
export CLUSTER_USER="<your user>"

# e.g. "foo0bar1baz2quux3quuux4.dsql.us-east-1.on.aws"
export CLUSTER_ENDPOINT="<your endpoint>"

python src/example.py
```

The output looks like this. Your numbers depend on your cluster, Region, and client:

```
Wrote <count> events in 30s: <rate> events/s
Newest 5 events (<latency> ms):
  21:01:52.595621  user-3853   share   doc/36107
  21:01:52.595613  user-70304  read    doc/398210
  21:01:52.595605  user-49599  delete  doc/188004
  21:01:52.595598  user-67400  delete  doc/942176
  21:01:52.595591  user-70172  update  doc/647880
```

Set `SECONDS` and `WORKERS` to change how long the example writes and how many connections it uses.

To clean up:

```sql
DROP TABLE audit_log;
```

## Additional resources

* [Primary keys in Aurora DSQL](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/working-with-primary-keys.html)
* [Amazon Aurora DSQL Documentation](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/what-is-aurora-dsql.html)
* [Aurora DSQL Python Connector](https://github.com/awslabs/aurora-dsql-connectors/tree/main/python/connector)
* [Psycopg Documentation](https://www.psycopg.org/psycopg3/docs/)

---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

SPDX-License-Identifier: MIT-0
