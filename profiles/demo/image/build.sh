#!/bin/sh
set -eu

image_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
root=$(CDPATH= cd "$image_dir/../../.." && pwd)

docker build --build-arg "DEBIAN_MIRROR=${ATTEST_DEMO_DEBIAN_MIRROR:-https://deb.debian.org}" \
    --tag attest/demo-product:local "$image_dir"
docker build --file "$root/runtime/Dockerfile.layer" \
    --build-arg PRODUCT_IMAGE=attest/demo-product:local \
    --tag attest/demo-base:latest "$root/runtime"
