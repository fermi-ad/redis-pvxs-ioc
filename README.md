# redis-pvxs-ioc

[![Validate image](https://github.com/fermi-ad/redis-pvxs-ioc/actions/workflows/ci-image.yml/badge.svg)](https://github.com/fermi-ad/redis-pvxs-ioc/actions/workflows/ci-image.yml)
[![Latest release](https://img.shields.io/github/v/release/fermi-ad/redis-pvxs-ioc)](https://github.com/fermi-ad/redis-pvxs-ioc/releases/latest)
[![License](https://img.shields.io/badge/license-BSD--3--Clause-blue.svg)](LICENSE)

`redis-pvxs-ioc` is a standalone PVAccess service for hot-reloadable,
Redis-backed process variables and selected upstream PVA channels defined by YAML.

This checkout targets 1.0 on Linux amd64. The Compose demo uses the published
stable image. Features in development, including the native gateway, require
a [source build](docs/building-from-source.md). See the
[support matrix](docs/maintenance.md#support-matrix) before upgrading.

## Key features

- **Automatic discovery:** PVA search stays native, and the service registers
  its PVs, aliases, diagnostics, and reflected RPCs with RecCeiver automatically.
  Catalog updates follow successful reloads and recover after receiver restarts.
  See [Discovery](docs/reccaster.md).
- **Generation-based hot reload:** reload through `SIGHUP` or a PVA command;
  compatible Redis subscriptions stay live, changed PVs are staged, and invalid
  replacements are rejected while the active generation keeps serving.
- **EPICS access security** protects Redis PVs, gateway names, RPCs and
  administration endpoints when enabled. Reload the ACF alone, with the
  full configuration or through the optional file watcher.
- **Collision-aware preflight:** `--check-config` resolves final PV names and
  routes without starting Redis or PVA, rejecting duplicate PV names, reserved
  version/revision aliases, unknown backends, and conflicting read/confirm
  subscriptions within a backend.
- **Shared-runtime aliases:** each Redis-backed PV may expose additional,
  fully-qualified PVA names without adding Redis subscriptions or duplicating
  confirmed writes.
- **Built-in diagnostics:** always-on PVA endpoints report version, source
  revision, config generation/status/error, configured PV count, and Redis
  backend health.
- **Snapshot-plus-stream reads:** each PV opens from the latest Redis value, or
  its YAML `initial` fallback, before live subscription updates take over; Redis
  source timestamps are carried into PVA.
- **Redis-backed NTNDArray:** read-only image PVs validate a versioned
  RedisAdapter stream envelope, use the Stream ID as acquisition time, and
  preserve the last good frame across malformed input.
- **Confirmed Redis writes:** scalar and array routes may use independent read,
  write, and confirmation keys across multiple backends; readback matching has a
  bounded timeout, and stale-generation operations are fenced during reload.
- **Operator-ready PVA values:** `NTScalar` and `NTScalarArray` values include
  alarm, timestamp, display, control, units, precision, and limit metadata.
- **Alarm de-chattering and engineering units:** numeric thresholds support
  hysteresis, Redis alarm events are emitted only on state/severity transitions,
  and linear transforms map reads forward and writes back through the inverse.
- **Dynamic integrations:** one-shot ChannelFinder publishing and
  reflection-based PVA RPC to gRPC forwarding without service-specific generated
  code in the IOC.
- **Selected PVA gateway:** forward native operations for explicitly mapped
  upstream channels at configured TCP addresses, with optional local access
  policy, transactional reload, and discovery.
  See [gateway configuration](docs/configuration.md#pva_gateway) for its
  operation and security limits.
- **XRM sidecar:** discover both native IOCs, publish source-qualified mappings
  with an optional project prefix, and optionally demultiplex configured raw
  Redis streams. See [XRM proxy](docs/xrm-proxy.md) and
  [Redis demultiplexing](docs/xrm-demux.md).
- **Container tooling:** released images include `pvxget`, `pvxput`, and other
  PVXS tools for validation and troubleshooting.

The core runtime is PVA-only. It does not load EPICS databases, call `iocInit()`,
or serve Channel Access.

## Quick start

The registry images allow anonymous pulls:

```sh
git clone https://github.com/fermi-ad/redis-pvxs-ioc.git
cd redis-pvxs-ioc
docker compose pull
docker compose up -d
```

Validate the demo from inside the IOC container:

```sh
PV_ENV='EPICS_PVA_AUTO_ADDR_LIST=NO EPICS_PVA_ADDR_LIST=127.0.0.1'
PVX=/opt/redis-pvxs-ioc/bin/pvxs

docker exec redis-pvxs-ioc-demo sh -lc \
  "$PV_ENV $PVX/pvxget SYS:demo:backend:health"
docker exec redis-pvxs-ioc-demo sh -lc \
  "$PV_ENV $PVX/pvxget DEMO:source:temperature"
docker exec redis-pvxs-ioc-demo sh -lc \
  "$PV_ENV $PVX/pvxput DEMO:magnet:current 9.0"
```

Stop the demo with `docker compose down`.

The default stack uses a private Docker bridge and is intended for local
validation. See [PVAccess networking](docs/pva-networking.md) before deploying
on a controls network.

## Built-in operational PVs

These PVs are always created from `server.instance`; they do not use
`server.namespace`.

| PV | Access | Purpose |
| --- | --- | --- |
| `<instance>:version` | read | Release version |
| `<instance>:revision` | read | Embedded Git revision |
| `SYS:<instance>:version` | read | Version alias |
| `SYS:<instance>:revision` | read | Revision alias |
| `SYS:<instance>:config:reload` | write | Request a config reload |
| `SYS:<instance>:config:generation` | read | Active config generation |
| `SYS:<instance>:config:lastStatus` | read | Last config/app status |
| `SYS:<instance>:config:lastError` | read | Last config/app error |
| `SYS:<instance>:stats:pvCount` | read | Canonical Redis PVs, gateway PVs and published RPCs |
| `SYS:<instance>:backend:health` | read | Connected Redis backend summary |
| `SYS:<instance>:ready` | read | Readiness of required Redis sources |
| `SYS:<instance>:source:status` | read | Per-source freshness, validity and continuity |
| `SYS:<instance>:gateway:status` | read | Gateway inventory, cache and upstream state |
| `SYS:<instance>:access:*` | read/write | ACF reload, status, generation, fingerprint, and counters |

See [Operations and diagnostics](docs/operations.md) for reload guarantees and
verification commands.

## Configure and deploy

The released image reads `/etc/redis-pvxs-ioc/config.yaml`. Start with
[`demo/config.yaml`](demo/config.yaml), validate it before serving, and mount the
deployment-owned file read-only:

```sh
REDIS_PVXS_IOC_CONFIG=/absolute/path/to/config.yaml \
  docker compose run --rm --no-deps ioc \
  --check-config /etc/redis-pvxs-ioc/config.yaml

REDIS_PVXS_IOC_CONFIG=/absolute/path/to/config.yaml docker compose up -d
```

Production deployments should consume the published image by semver tag and
immutable digest. `:latest` is only a development convenience. See the
[Redis-only adoption guide](docs/redis-only-quickstart.md) and complete
[configuration reference](docs/configuration.md).

Access control is off by default. For control applications, use a
[restrictive policy](docs/access-control.md). Verify permissions on aliases,
commands, RPCs and administration endpoints before use.

## Documentation

- [Documentation index](docs/README.md)
- [Support and maintenance](docs/maintenance.md)
- [Schema compatibility and migration](docs/configuration.md#schema-compatibility)
- [Upgrade and rollback](docs/operations.md#upgrade-and-rollback)
- [Configuration reference](docs/configuration.md)
- [Redis-backed NTNDArray](docs/ntndarray.md)
- [Operations and diagnostics](docs/operations.md)
- [Access control](docs/access-control.md)
- [Performance measurement](docs/performance.md)
- [Architecture](docs/design.md)
- [Current feature state and roadmap](docs/feature-state-roadmap.md)
- [Building from source](docs/building-from-source.md)
- [Contributor development guide](docs/development.md)
- [Release process](docs/releasing.md)

## License

Project-authored code is available under the [BSD 3-Clause License](LICENSE).
The contract and government-rights terms are retained in [NOTICE](NOTICE). See
[Third-Party Notices](THIRD_PARTY_NOTICES.md) for bundled dependencies and their
license locations.
