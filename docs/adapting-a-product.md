# Connect a product

Use the [demo profile](../profiles/demo/profile.yaml) and its
[verification task](../profiles/demo/tasks/priority-order.yaml) as a starting point. Keep
product-specific files under `profiles/<product>/`.

## Build the base image

Use a Debian or Ubuntu product image that contains a test build, synthetic fixtures, and the
corresponding source. Put the service definitions under `/etc/attest/services.d/`. Add an
executable readiness script at `/etc/attest/healthcheck.sh` and fixture settings at
`/etc/attest/product.env`. For a product with no fixture settings, that file may be empty.

Build the Attest layer on the product image. Use the exact commit from which the product image
was built if you plan to verify commits. Attest needs the base commit to compute the diff.

```sh
docker build -f runtime/Dockerfile.layer \
  --build-arg PRODUCT_IMAGE=my-product:test \
  --build-arg SOURCE_COMMIT="$PRODUCT_BASE_COMMIT" \
  -t attest/my-product-base:latest runtime/
```

## Write the profile and task

Set `container.image` to the image tag and `health.command` to the readiness script. Keep the
product's verification UI and API accessible from inside the container. In `update.source_dir`,
name the source directory into which Attest applies the patch. Define `update.rules` that match
affected paths and rebuild or deploy their changes. If necessary, use `update.after` to restart
services after the matching rules finish.

Use `update.tests` for changed tests Attest can read when the author did not give acceptance
criteria. Use `update.intent` for documents that describe the intended behavior and
`update.ignore` for deployed paths that cannot change the behavior under test.

Write acceptance criteria as observable behavior. A task YAML can carry those criteria
directly. A Markdown merge request description can carry them as list items below an
`Acceptance Criteria`, `Verification`, or `Test Plan` heading. Attest can propose criteria
when none are supplied, which means the best verdict is `unconfirmed`.

```sh
uv run attest check-profile profiles/my-product/profile.yaml \
  --task profiles/my-product/tasks/change.yaml

uv run attest run --profile profiles/my-product/profile.yaml \
  --repo /path/to/product-checkout --head "$PRODUCT_HEAD_COMMIT" \
  --mr-description change.md
```

Use either `--task` or `--mr-description`. For a patch against the source already in the image,
use `--patch change.patch` in place of `--repo` and `--head`. The fixture, credentials, and
Docker host stay within the trust boundary described in [Security](../SECURITY.md).
