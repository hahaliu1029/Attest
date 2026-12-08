# Security

## Run boundary

Run Attest locally with trusted product images, profiles and source changes. Profiles can
execute shell commands in the product container to deploy and verify a change. Attest uses
the local Docker daemon, and the container can reach services available to it over the network.
Keep Docker privileges off for normal profiles. Use synthetic fixtures and a disposable
environment for the demo. Review the execution environment before considering any automation
that runs changes from external contributors.

Attest binds the web UI and published tool ports to loopback by default. The UI and container
tool services are intended for local use and have no user login.

## Model input and output

The selected model endpoint receives change excerpts, acceptance criteria, and the tool
results used during verification. Tool results can contain source, UI text, API responses,
database rows, and logs. Choose an endpoint and input data that your organization allows.

Keep provider credentials in the environment. Review run reports, artifacts, and operating
notes before sharing them. Use `--no-notes` to disable reading and writing cross-run notes.

## Report a vulnerability

Use the repository's private vulnerability reporting form or contact a maintainer privately.
Share a description and the affected version. Remove credentials and private product data
from supporting material.
