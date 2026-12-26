---
name: carlo-development
description: Prepare service containers, Makefile entry points, local startup and developer documentation for CARLO projects.
---

# Local build and integration

For runnable applications and services, include a root Makefile in the plan when
it is missing. Reuse existing targets and delegate to the project's build tools.
Expose `make help`, `make build`, `make test`, and a documented first-run target
(`make run` for an app or `make up` and `make down` for services). Use
`make package` for downloadable output. Document the shortest path from a fresh
checkout or Download to a first useful check, including prerequisites and any
configuration the user must supply. Existing equivalent targets can keep their
names if the README documents them. Include missing targets in the approved
work and exercise the documented entry points during final validation.

For each backend service, provide a production Dockerfile, a suitable
.dockerignore and a Makefile target that builds its own image. Inspect existing
files first. Use Compose for local development when the stack needs multiple
services or containerized dependencies. Keep a single-service startup simple
and native clients on their native toolchain. Document required configuration,
ports and persistent data. Include missing support in approved work.
