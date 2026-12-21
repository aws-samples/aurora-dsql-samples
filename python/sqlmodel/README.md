# Aurora DSQL with SQLModel

## Overview

This code example demonstrates how to use [SQLModel](https://sqlmodel.tiangolo.com/) with Amazon Aurora DSQL. It builds a small grocery inventory application (suppliers, products, customers, orders, and a stock ledger) that connects with the Aurora DSQL Python Connector, creates its tables from the SQLModel classes, and keeps stock correct when many orders arrive at once.

Aurora DSQL is a distributed SQL database service that provides high availability and scalability for PostgreSQL-compatible applications. SQLModel combines SQLAlchemy (database access) and Pydantic (validation) so that one set of classes can describe a table and validate the data that goes into it.

## About the code example

| Topic | Where |
|---|---|
| Validated base class, `table=True` class and Create/Update schemas | `src/models.py` |
| Foreign keys with `Field(foreign_key=...)` and `Relationship()` | `src/models.py` |
| IAM authentication through the Aurora DSQL Python Connector | `src/db.py` |
| Table and index DDL compiled from the models, one statement at a time, with `CREATE INDEX ASYNC` | `src/db.py` |
| Atomic stock deduction that cannot oversell | `src/services.py` |
| Retry on optimistic concurrency control (OCC) conflicts | `src/retry.py` |
| Expiry sweep in batches that fit the transaction limits | `src/services.py` |
| Least-privilege database role | `src/setup_app_user.sql` |

The example connects as an **admin user** (default schema `public`) or as a **non-admin user** (default schema `grocery`). Set `CLUSTER_SCHEMA` to use a different schema for either.

## ⚠️ Important

* Running this code might result in charges to your AWS account.
* We recommend that you grant your code least privilege. At most, grant only the minimum permissions required to perform the task. For more information, see [Grant least privilege](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html#grant-least-privilege).
* This code is not tested in every AWS Region. For more information, see [AWS Regional Services](https://aws.amazon.com/about-aws/global-infrastructure/regional-product-services).
* `python -m src.app` **deletes every row** in the sample tables before it seeds them. It refuses to run if those tables already hold rows, unless you set `GROCERY_ALLOW_RESET=1`. Use `CLUSTER_SCHEMA` to keep the sample in its own schema.

## Run the example

### Prerequisites

* An AWS account, with your default credentials and AWS Region configured as described in the [Globally configuring AWS SDKs and tools](https://docs.aws.amazon.com/credref/latest/refdocs/creds-config-files.html) guide.
* [Python 3.10](https://www.python.org/) or later.
* An Aurora DSQL cluster. For information about creating a cluster, see the [Getting started with Aurora DSQL](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/getting-started.html) guide.
* The IAM permission `dsql:DbConnectAdmin` on the cluster for the admin user, or `dsql:DbConnect` for a non-admin user.

### Set up the environment

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run the tests that need no cluster

```
pytest
```

The unit tests use in-memory SQLite, a fake connection, and compile the PostgreSQL DDL without connecting. They cover validation, table structure, configuration, table creation order, the retry helper, and the inventory logic. The live tests in `test/test_integration.py` are skipped when `CLUSTER_ENDPOINT` is not set, so a plain `pytest` stays green offline.

### Look at the cluster first (optional, read-only)

```
# e.g. "foo0bar1baz2quux3quuux4.dsql.us-east-1.on.aws"
export CLUSTER_ENDPOINT="<your endpoint>"
export CLUSTER_USER="admin"

python -m src.test_connection
```

It prints the connected user, the schemas and tables, and warns when demo tables already hold rows. It changes nothing.

### Run the example as admin

```
export CLUSTER_ENDPOINT="<your endpoint>"
export CLUSTER_USER="admin"
export CLUSTER_SCHEMA="grocery"     # optional; without it the sample uses the "public" schema

python -m src.app
```

The sample creates the schema, tables and indexes, seeds data, places orders, runs 30 concurrent shoppers against 8 units of one product, restocks the sold-out product and updates its price (a price below cost is refused), expires old stock, and prints a summary.

### Run the example as a least-privilege user

A non-admin role gets data access only. Admin creates the schema and the tables once, then the application connects as the role.

1. Edit `src/setup_app_user.sql` (or a copy of it) and replace `<AWS_ACCOUNT_ID>` and `<IAM_ROLE_NAME>` with the IAM identity that your application runs as. `aws sts get-caller-identity` shows the account and the name. If that identity is an IAM **user** and not a role, write `user/<name>` instead of `role/<name>` in the ARN. For an assumed role, `sts` prints `assumed-role/<name>/<session>`: use the role name with `role/`.
2. As admin, run it. The AWS CLI token command needs the Region explicitly:

   ```
   export CLUSTER_REGION="us-east-1"   # your cluster's Region

   export PGPASSWORD=$(aws dsql generate-db-connect-admin-auth-token \
     --hostname "$CLUSTER_ENDPOINT" --region "$CLUSTER_REGION" --expires-in 3600)

   psql "host=$CLUSTER_ENDPOINT port=5432 dbname=postgres user=admin sslmode=require" \
     -f src/setup_app_user.sql
   ```

3. As admin, create the tables in that schema:

   ```
   CLUSTER_USER=admin CLUSTER_SCHEMA=grocery python -m src.setup_tables
   ```

4. Run the example as the new role:

   ```
   export CLUSTER_USER="grocery_app"
   export CLUSTER_SCHEMA="grocery"

   python -m src.app
   ```

The role skips table creation when the tables already exist, because it does not own tables that admin created. `setup_app_user.sql` also grants `CREATE` on the schema, so a role that finds the tables missing creates them itself and then owns them, including the right to alter or drop them. For stricter least privilege, remove `CREATE` from that grant and create the tables as admin, as in step 3.

### Run the live tests

```
export CLUSTER_ENDPOINT="<your endpoint>"
export CLUSTER_USER="admin"

pytest test/test_integration.py     # only the live tests
pytest                              # everything
```

The live tests run `main()` end to end, check that foreign keys and async indexes behave as described, test relationships and concurrent writers, and record what SQLModel's own `create_all()` does on Aurora DSQL. As admin, the live tests work in scratch schemas named `grocery_it_<random>` and drop them afterwards, so existing data in the cluster is not touched.

### Clean up

```
python -m src.cleanup                 # delete every row, keep the tables
python -m src.cleanup --drop-tables   # also drop the tables
```

Dropping tables needs the table owner, so run it as admin if admin created them. Neither command touches the cluster itself. To remove an empty schema, connect as admin and run `DROP SCHEMA grocery;`.

## Usage notes

### A `table=True` class does not validate its constructor

`Product(stock_quantity=-3)` builds an object holding `-3`. Validation runs when you call `Product.model_validate(...)` or build a class without `table=True`. The sample therefore keeps the rules in a base class (`ProductBase`) and calls `model_validate()` on incoming data before it adds anything to a session.

### Connecting

The Aurora DSQL Python Connector generates a fresh IAM token for every new connection and takes the Region from the cluster endpoint. There is no password to store.

```python
engine = create_engine(
    "postgresql+psycopg://",
    creator=lambda: dsql.connect(host=endpoint, user=user, autocommit=True),
    isolation_level="AUTOCOMMIT",
    pool_recycle=3300,  # recycle before the 60-minute connection limit
)
```

`AUTOCOMMIT` stops SQLAlchemy's psycopg dialect from issuing a `SAVEPOINT` while it initializes, because Aurora DSQL does not support `SAVEPOINT`.

**An `AUTOCOMMIT` engine commits every statement on its own.** A `Session` opened on it has no multi-statement atomicity. For work that must commit or roll back as a unit, use `transaction_engine(engine)`, which runs real transactions on the same connection pool. The sample's DDL uses the first engine and its business operations use the second.

### Creating the tables

`SQLModel.metadata.create_all()` does not work as is on Aurora DSQL:

| Engine | Result |
|---|---|
| Transaction | `multiple ddl statements not supported in a transaction` |
| `AUTOCOMMIT`, models with `index=True` | `unsupported mode. please use CREATE INDEX ASYNC.` |
| `AUTOCOMMIT`, models without indexes | Works |

`src/db.py` compiles the DDL from the same SQLModel metadata instead. It orders the tables so parents come first, rewrites `CREATE INDEX` to `CREATE INDEX ASYNC`, runs each statement separately, and waits for each index build with `CALL sys.wait_for_job(job_id)`.

### Primary keys and foreign keys

Aurora DSQL recommends UUID primary keys, which need no coordination across the cluster. The sample generates them in Python and also sets `gen_random_uuid()` as the column default. Foreign keys declared with `Field(foreign_key="supplier.id")` are created and enforced by the database (SQLSTATE `23503` when violated).

### OCC retry

When two transactions change the same row, Aurora DSQL fails the later commit with SQLSTATE `40001` (error code `OC000` or `OC001`). `src/retry.py` runs the whole unit of work again in a fresh session, with exponential backoff and jitter. The sample has its own helper because the connector's built-in retry works through the connector's pool and `run_transaction()`, while a SQLAlchemy `Session` owns its own transaction. Every business write in `src/app.py` (seeding, orders, restock, update, the expiry sweep) goes through `run_in_transaction()`. Table creation, cleanup and the read-only queries do not use it.

Stock is never read, changed in Python and written back. `place_order` uses one conditional `UPDATE ... WHERE stock_quantity >= :quantity`, so the check and the deduction are a single atomic step.

### Transaction limits

A transaction can currently modify up to 3,000 rows and 10 MiB and run for 5 minutes. The expiry sweep works in batches of 500 products (two rows each) so that it stays inside the row limit.

For the full list of Aurora DSQL SQL compatibility details, see the [PostgreSQL compatibility reference](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/working-with-postgresql-compatibility.html).

## Additional resources

* [Amazon Aurora DSQL Documentation](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/what-is-aurora-dsql.html)
* [Aurora DSQL Python Connector](https://github.com/awslabs/aurora-dsql-connectors/tree/main/python/connector)
* [SQLModel Documentation](https://sqlmodel.tiangolo.com/)
* [SQLAlchemy Documentation](https://docs.sqlalchemy.org/)

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

SPDX-License-Identifier: MIT-0
