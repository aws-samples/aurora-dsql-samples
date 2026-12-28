# Atlas project configuration for Amazon Aurora DSQL.
#
# Required environment variables:
#   CLUSTER_ENDPOINT  e.g. "foo0bar1baz2quux3quuux4.dsql.us-east-1.on.aws"
#   AWS_REGION        e.g. "us-east-1"
#
# AWS credentials are read from the default credential chain.

locals {
  endpoint = getenv("CLUSTER_ENDPOINT")
}

# Generates a short-lived IAM auth token for the built-in "admin" role at runtime.
data "aws_dsql_token" "admin" {
  endpoint = local.endpoint
  region   = getenv("AWS_REGION")
  admin    = true
}

env "dsql" {
  # The desired state of the schema.
  src = "file://schema.sql"

  # The target Aurora DSQL cluster. The token must be URL-escaped.
  url = "dsql://admin:${urlescape(data.aws_dsql_token.admin)}@${local.endpoint}:5432/postgres?sslmode=require&search_path=public"

  # A local PostgreSQL container that Atlas uses to plan DSQL-compatible changes.
  dev = "docker://dsql/16/dev?search_path=public"

  migration {
    dir = "file://migrations"
  }
}

# Offline environment for generating and linting migrations without a cluster.
env "local" {
  src = "file://schema.sql"
  dev = "docker://dsql/16/dev?search_path=public"

  migration {
    dir = "file://migrations"
  }
}
