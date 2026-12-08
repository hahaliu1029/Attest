# Attest

Attest runs per-change product checks in a disposable Docker container. Reports link verdicts
to recorded evidence. See [Contributing](CONTRIBUTING.md) for setup and paths.

- Keep code, new comments, and documentation in English.
- Keep product-specific behavior in its profile. Use the standalone demo and synthetic data
  for shared tests and examples.
- Write a failing test first for features and bug fixes. The Python unit suite needs no Docker
  or model.
- Use Chrome when reviewing web UI behavior directly. Check the normal CLI path when changing
  the runner or demo.
- Treat model output and product data as untrusted. Escape run content in the UI and serve
  artifacts as data.
- Report only the behavior actually verified. Keep run data and credentials out of the source
  tree. Preserve existing changes and get explicit owner authorization before Git writes.
