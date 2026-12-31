# Aurora DSQL Samples

[![Discord chat](https://img.shields.io/discord/1435027294837276802.svg?logo=discord)](https://discord.com/invite/nEF6ksFWru)

This repository contains code examples that demonstrate how to use the [Aurora DSQL](https://aws.amazon.com/rds/aurora/dsql/).

To get started with Aurora DSQL, create clusters and more information, please refer to [AWS Documentation](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/getting-started.html)

## How this repository is organized

The subdirectories contain code examples for connecting and using Aurora DSQL in each programming language and ORM framework, as well as end-to-end sample applications. The examples demonstrate the most common uses, such as installing clients, handling authentication, performing CRUD operations, and more. Please refer to the [documentation](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/known-issues.html) for a full list of differences and limitations.

|  Language   |                      Client / ORM                       |
|:-----------:|:-------------------------------------------------------:|
|     C++     |                   [libpq](cpp/libpq)                    |
| C# (dotnet) |     [EF Core](dotnet/ef-core/examples/InventoryApi)     |
| C# (dotnet) |                 [Npgsql](dotnet/npgsql)                 |
|     Go      |                     [pgx](go/pgx/)                      |
|    Java     |            [HikariCP + pgJDBC](java/pgjdbc)             |
|    Java     |               [Liquibase](java/liquibase)               |
|    Java     |             [Spring Boot](java/spring_boot)             |
| JavaScript  |          [AWS Lambda + node-postgres](lambda/)          |
| JavaScript  | [node-postgres (standalone)](javascript/node-postgres/) |
| JavaScript  |         [Postgres.js](javascript/postgres-js/)          |
| JavaScript  |          [Sequelize](javascript/sequelize/)             |
|   Python    |                [asyncpg](python/asyncpg)                |
|   Python    |                [Jupyter](python/jupyter)                |
|   Python    |               [psycopg](python/psycopg/)                |
|   Python    |              [psycopg2](python/psycopg2/)               |
|   Python    |             [SQLAlchemy](python/sqlalchemy)             |
|   Python    |           [Tortoise ORM](python/tortoise-orm)           |
|    Ruby     |                   [pg](ruby/ruby-pg)                    |
|    Ruby     |                   [Rails](ruby/rails)                   |
|    Rust     |                    [sqlx](rust/sqlx)                    |
| Typescript  |              [Drizzle](typescript/drizzle)              |
| Typescript  |       [Prisma](typescript/prisma-multi-region)          |
| Typescript  |            [Sequelize](typescript/sequelize)            |
| Typescript  |             [TypeORM](typescript/type-orm)              |
|    Deno     |        [postgres-js](deno/postgres-js/)              |

For new Flyway schema migrations, prefer a compatible released version of the official
[`org.flywaydb:flyway-database-dsql`](https://github.com/flyway/flyway-community-db-support/tree/main/flyway-database-dsql)
community module. Existing users of the AWS adapter can follow its
[migration guidance](https://github.com/awslabs/aurora-dsql-tools/tree/main/flyway).

|  Language   |                 Cluster Management                  |
|:-----------:|:---------------------------------------------------:|
|     C++     |    [cluster_management](cpp/cluster_management)     |
| C# (dotnet) |   [cluster_management](dotnet/cluster_management)   |
|     Go      |     [cluster_management](go/cluster_management)     |
|    Java     |    [cluster_management](java/cluster_management)    |
| JavaScript  | [cluster_management](javascript/cluster_management) |
|   Python    |   [cluster_management](python/cluster_management)   |
|    Ruby     |    [cluster_management](ruby/cluster_management)    |
|    Rust     |    [cluster_management](rust/cluster_management)    |


|  Language   |                    Token Generation                     |
|:-----------:|:-------------------------------------------------------:|
|     CLI     |          [generate_token](cli/authentication)           |
|     C++     |          [generate_token](cpp/authentication)           |
| C# (dotnet) |         [generate_token](dotnet/authentication)         |
|     Go      |           [generate_token](go/authentication)           |
|    Java     |          [generate_token](java/authentication)          |
| JavaScript  |       [generate_token](javascript/authentication)       |
|   Python    |         [generate_token](python/authentication)         |
|    Ruby     |          [generate_token](ruby/authentication)          |
|    Rust     |          [generate_token](rust/authentication)          |

|                          Sample Applications                          |
|:---------------------------------------------------------------------:|
| [Amazon Aurora DSQL Agent](sample-amazon-aurora-dsql-agent) — A sample application showing how to build an AI agent that queries Aurora DSQL using natural language, powered by Strands Agents, Bedrock AgentCore Gateway (MCP), and AgentCore Runtime (A2A) |
| [Application development with the Aurora DSQL Kiro power](sample-amazon-aurora-dsql-kiro-power-app-dev) — A four-prompt walkthrough showing how Kiro uses Aurora DSQL guidance and a read-only MCP connection to plan a data layer and generate a local application from synthetic manufacturing data |
| [Audit log with time-ordered keys (Python)](python/audit_log) — Inserts audit events into a table keyed by event time with psycopg and the Aurora DSQL connector, measures events per second, and reads the newest events back in time order |
| [Booking API (Deno)](deno/booking-api/postgres-js) — A sample REST API for room/resource bookings built with Deno.serve() and postgres.js via the Aurora DSQL connector. Includes OCC retry handling, unique-window enforcement via an async index, and pooled IAM token auth |
| [Employee Directory API (Rust Lambda)](rust/lambda-employee-lookup) — A serverless employee lookup API using AWS Lambda, API Gateway, and the Aurora DSQL SQLx connector |

Each example includes instructions for running the sample or following its walkthrough.

## Security

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This project is licensed under the MIT-0 License.
