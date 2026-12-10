#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# deploy.sh - Deploy the Recipe Sharing API to AWS.
#
# Builds the Go binary for AWS Lambda (Linux/ARM64), uploads it to Amazon S3,
# and deploys the infrastructure via AWS CloudFormation.
#
# Usage:
#   ./deploy.sh \
#     --account 123456789012 \
#     --region us-east-1 \
#     --allowed-ip 203.0.113.42 \
#     --dsql-cluster-id abc123xyz456
#
set -euo pipefail

# ---------------------------------------------------------------------------
# Color helpers
# ---------------------------------------------------------------------------
info()  { printf "\033[1;34m[INFO]\033[0m  %s\n" "$*"; }
ok()    { printf "\033[1;32m[OK]\033[0m    %s\n" "$*"; }
warn()  { printf "\033[1;33m[WARN]\033[0m  %s\n" "$*"; }
err()   { printf "\033[1;31m[ERROR]\033[0m %s\n" "$*" >&2; }

# ---------------------------------------------------------------------------
# Default values
# ---------------------------------------------------------------------------
ACCOUNT=""
REGION=""
ALLOWED_IP=""
DSQL_CLUSTER_ID=""
STACK_NAME="recipe-share-stack"

# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------
usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Required:
  --account          AWS account ID (12 digits)
  --region           AWS region (e.g., us-east-1)
  --dsql-cluster-id  Amazon Aurora DSQL cluster identifier

Optional:
  --allowed-ip       IP address or CIDR block allowed to access the API (e.g., 203.0.113.0/24)
  --stack-name       AWS CloudFormation stack name (default: recipe-share-stack)
  --help             Show this help message

Example:
  ./deploy.sh \\
    --account 123456789012 \\
    --region us-east-1 \\
    --allowed-ip \$(curl -s https://checkip.amazonaws.com) \\
    --dsql-cluster-id abc123xyz456

  # Deploy without IP restriction (API is publicly accessible):
  ./deploy.sh \\
    --account 123456789012 \\
    --region us-east-1 \\
    --dsql-cluster-id abc123xyz456
EOF
  exit 1
}

# ---------------------------------------------------------------------------
# Parse named arguments
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --account)        ACCOUNT="$2";         shift 2 ;;
    --region)         REGION="$2";          shift 2 ;;
    --allowed-ip)     ALLOWED_IP="$2";      shift 2 ;;
    --dsql-cluster-id) DSQL_CLUSTER_ID="$2"; shift 2 ;;
    --stack-name)     STACK_NAME="$2";      shift 2 ;;
    --help)           usage ;;
    *)                err "Unknown argument: $1"; usage ;;
  esac
done

# ---------------------------------------------------------------------------
# Validate required arguments
# ---------------------------------------------------------------------------
MISSING=0
if [[ -z "$ACCOUNT" ]];         then err "Missing --account";         MISSING=1; fi
if [[ -z "$REGION" ]];          then err "Missing --region";          MISSING=1; fi
if [[ -z "$DSQL_CLUSTER_ID" ]]; then err "Missing --dsql-cluster-id"; MISSING=1; fi
if [[ $MISSING -eq 1 ]]; then echo; usage; fi

# Append /32 CIDR suffix to a bare IP address (skip if already a CIDR block or empty).
if [[ -n "$ALLOWED_IP" ]] && [[ "$ALLOWED_IP" != *"/"* ]]; then
  ALLOWED_IP="${ALLOWED_IP}/32"
fi

# Construct the Amazon Aurora DSQL endpoint from the cluster ID and region.
DSQL_ENDPOINT="${DSQL_CLUSTER_ID}.dsql.${REGION}.on.aws"

# Derived names
S3_BUCKET="${STACK_NAME}-deploy-${ACCOUNT}-${REGION}"
S3_KEY="lambda/bootstrap.zip"
BINARY_NAME="bootstrap"
ZIP_NAME="bootstrap.zip"
TEMPLATE_FILE="infrastructure/cloudformation.yml"

info "============================================="
info "  Recipe Sharing API - Deployment"
info "============================================="
info "Account:           ${ACCOUNT}"
info "Region:            ${REGION}"
info "Allowed IP:        ${ALLOWED_IP:-<unrestricted>}"
info "DSQL Cluster ID:   ${DSQL_CLUSTER_ID}"
info "DSQL Endpoint:     ${DSQL_ENDPOINT}"
info "Stack Name:        ${STACK_NAME}"
info "S3 Bucket:         ${S3_BUCKET}"
echo

# ---------------------------------------------------------------------------
# Step 1: Check prerequisites
# ---------------------------------------------------------------------------
info "Checking prerequisites..."

if ! command -v aws &>/dev/null; then
  err "AWS CLI is not installed. See https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
  exit 1
fi

if ! command -v go &>/dev/null; then
  err "Go is not installed. See https://go.dev/doc/install"
  exit 1
fi

if ! command -v zip &>/dev/null; then
  err "zip is not installed. Install it with your package manager (e.g., yum install zip, apt install zip, brew install zip)."
  exit 1
fi

if ! command -v jq &>/dev/null; then
  err "jq is not installed. Install it with your package manager (e.g., yum install jq, apt install jq, brew install jq)."
  exit 1
fi

GO_VERSION=$(go version | sed 's/.*go\([0-9][0-9.]*\).*/\1/')

# The minimum Go version is declared by the `go` directive in go.mod. The Go
# toolchain enforces it (including the patch version) when it runs, but with
# GOTOOLCHAIN=local it will not download a newer toolchain, so an older local
# Go fails the build later. Validate it here so a too-old toolchain fails fast
# with a clear message instead of surfacing downstream as a proxy error.
# `go list -m` reads go.mod and triggers the toolchain-version check without
# needing the network. Let Go do the version comparison rather than parsing
# versions ourselves.
GO_MOD_REQUIRED=$(sed -n 's/^go \([0-9][0-9.]*\)$/\1/p' go.mod)
if ! GO_LIST_ERR=$(go list -m 2>&1 >/dev/null); then
  # Go reports the version-directive failure as "go.mod requires go >= X"
  # (GOTOOLCHAIN=local) or, when an automatic toolchain switch is attempted and
  # fails, "switching to go >= X". Match either and report it clearly.
  if printf '%s' "$GO_LIST_ERR" | grep -Eq "go\.mod requires go|switching to go >="; then
    err "This module requires Go ${GO_MOD_REQUIRED:-(see go.mod)} or later, but the active toolchain is go${GO_VERSION}."
    err "Upgrade Go (https://go.dev/doc/install), or unset GOTOOLCHAIN to let Go fetch the required toolchain automatically."
    exit 1
  fi
  # A non-version failure here (e.g. malformed go.mod) is still worth surfacing.
  err "Failed to validate the Go module:"
  printf '%s\n' "$GO_LIST_ERR" >&2
  exit 1
fi

# Verify AWS credentials are valid.
if ! aws sts get-caller-identity --region "$REGION" &>/dev/null; then
  err "AWS credentials are not configured or are invalid."
  err "Run 'aws configure' or set AWS_PROFILE."
  exit 1
fi
ok "Prerequisites verified (AWS CLI, Go ${GO_VERSION}, valid credentials)"

# ---------------------------------------------------------------------------
# Step 2: Resolve Go module dependencies
# ---------------------------------------------------------------------------
info "Resolving Go module dependencies..."
if ! go mod tidy 2>/dev/null; then
  warn "go mod tidy failed with default proxy, retrying with GOPROXY=direct..."
  GOPROXY=direct go mod tidy
fi
ok "Dependencies resolved"

# ---------------------------------------------------------------------------
# Step 3: Build the Go binary for Lambda (Linux/ARM64)
# ---------------------------------------------------------------------------
info "Building Go binary for Linux/ARM64..."

# Try the default Go module proxy first. If it is unreachable (corporate
# firewalls, air-gapped environments, etc.), fall back to direct connections.
if ! GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -tags lambda.norpc \
  -ldflags="-s -w" \
  -o "${BINARY_NAME}" \
  ./cmd/lambda/ 2>/dev/null; then
  warn "Build failed with default proxy, retrying with GOPROXY=direct..."
  GOPROXY=direct GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -tags lambda.norpc \
    -ldflags="-s -w" \
    -o "${BINARY_NAME}" \
    ./cmd/lambda/
fi
ok "Binary built: ${BINARY_NAME}"

# ---------------------------------------------------------------------------
# Step 4: Package the binary into a ZIP file
# ---------------------------------------------------------------------------
info "Packaging deployment ZIP..."
zip -j "${ZIP_NAME}" "${BINARY_NAME}" >/dev/null
rm -f "${BINARY_NAME}"
ok "Package created: ${ZIP_NAME}"

# ---------------------------------------------------------------------------
# Step 5: Create the S3 bucket if it does not exist
# ---------------------------------------------------------------------------
# SECURITY: The bucket name is predictable (it is derived from the account ID,
# region, and stack name). S3 bucket names live in a single global namespace, so
# another AWS account could pre-create this exact name ("bucket sniping" /
# shadow resource) and grant us access. If we blindly uploaded the Lambda
# package to it, that account would control the code our Lambda runs with the
# API's access to the Aurora DSQL cluster. We therefore never touch this bucket
# without first proving it is owned by THIS account. --expected-bucket-owner
# makes S3 return 403 unless the bucket is owned by $ACCOUNT.
info "Checking S3 deployment bucket..."
if aws s3api head-bucket --bucket "$S3_BUCKET" --region "$REGION" \
    --expected-bucket-owner "$ACCOUNT" 2>/dev/null; then
  ok "S3 bucket already exists and is owned by this account"
else
  # The owner-constrained check failed. Before creating, distinguish "exists but
  # owned by someone else" from "does not exist": if a plain head-bucket (no
  # owner constraint) succeeds, the bucket exists under a different account and
  # we must refuse rather than upload into a bucket we do not control.
  if aws s3api head-bucket --bucket "$S3_BUCKET" --region "$REGION" 2>/dev/null; then
    err "S3 bucket '${S3_BUCKET}' exists but is NOT owned by account ${ACCOUNT}."
    err "Another AWS account controls this bucket name. Refusing to upload the"
    err "deployment package to a bucket this account does not own. Re-run with a"
    err "different --stack-name to change the derived bucket name."
    exit 1
  fi
  info "Creating S3 bucket: ${S3_BUCKET}"
  if [[ "$REGION" == "us-east-1" ]]; then
    aws s3api create-bucket \
      --bucket "$S3_BUCKET" \
      --region "$REGION" >/dev/null
  else
    aws s3api create-bucket \
      --bucket "$S3_BUCKET" \
      --region "$REGION" \
      --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
  fi
  ok "S3 bucket created"
fi

# ---------------------------------------------------------------------------
# Step 6: Upload the deployment ZIP to S3
# ---------------------------------------------------------------------------
# SECURITY: Re-assert ownership at upload time to close the time-of-check /
# time-of-use gap between the bucket check above and this upload. The high-level
# `aws s3 cp` does not support --expected-bucket-owner, so use the low-level
# s3api put-object, which fails with 403 if the bucket is not owned by $ACCOUNT.
info "Uploading deployment package to S3..."
aws s3api put-object \
  --bucket "$S3_BUCKET" \
  --key "$S3_KEY" \
  --body "${ZIP_NAME}" \
  --region "$REGION" \
  --expected-bucket-owner "$ACCOUNT" >/dev/null
rm -f "${ZIP_NAME}"
ok "Package uploaded to s3://${S3_BUCKET}/${S3_KEY}"

# ---------------------------------------------------------------------------
# Step 7: Deploy the AWS CloudFormation stack
# ---------------------------------------------------------------------------
info "Deploying AWS CloudFormation stack: ${STACK_NAME}..."
aws cloudformation deploy \
  --template-file "$TEMPLATE_FILE" \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    AccountId="$ACCOUNT" \
    DSQLClusterId="$DSQL_CLUSTER_ID" \
    DSQLClusterEndpoint="$DSQL_ENDPOINT" \
    AllowedIP="$ALLOWED_IP" \
    LambdaS3Bucket="$S3_BUCKET" \
    LambdaS3Key="$S3_KEY" \
  --no-fail-on-empty-changeset
ok "CloudFormation stack deployed"

# ---------------------------------------------------------------------------
# Step 8: Retrieve and display stack outputs
# ---------------------------------------------------------------------------
info "Retrieving stack outputs..."
OUTPUTS=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --query 'Stacks[0].Outputs' \
  --output json)

API_ENDPOINT=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="ApiEndpoint") | .OutputValue')
FUNCTION_NAME=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="LambdaFunctionName") | .OutputValue')
LOG_GROUP=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="LogGroupName") | .OutputValue')

echo
info "============================================="
info "  Deployment Complete"
info "============================================="
ok "API Endpoint:      ${API_ENDPOINT}"
ok "Lambda Function:   ${FUNCTION_NAME}"
ok "Log Group:         ${LOG_GROUP}"
echo
info "Test the API:"
info "  curl ${API_ENDPOINT}/health"
info "  curl ${API_ENDPOINT}/api/v1/chefs"
echo
info "View logs:"
info "  aws logs tail ${LOG_GROUP} --region ${REGION} --follow"
echo
info "Tear down:"
info "  aws cloudformation delete-stack --stack-name ${STACK_NAME} --region ${REGION}"
info "  aws s3 rb s3://${S3_BUCKET} --force --region ${REGION}"
info "  aws dsql delete-cluster --identifier ${DSQL_CLUSTER_ID} --region ${REGION}"
