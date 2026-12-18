# Documentation

## Users and operators

- [Support and maintenance](maintenance.md) defines the 1.0 target, dependency
  versions, compatibility rules and artifact locations.
- [Schema compatibility](configuration.md#schema-compatibility) includes an
  unversioned example and its schema 1 equivalent.
- [Upgrade and rollback](operations.md#upgrade-and-rollback) covers saved inputs,
  consumer checks and recovery after an uncertain command.
- [Redis-only quick start](redis-only-quickstart.md): adopt the released image
  with a deployment-owned YAML file.
- [Configuration reference](configuration.md): supported YAML sections, fields,
  defaults, types, and validation rules.
- [Operations and diagnostics](operations.md): hot reload, built-in PVs, health,
  and troubleshooting.
- [Source health](source-health.md): Redis readiness, freshness, continuity
  inspection, failure behavior and overhead qualification.
- [Access control](access-control.md): opt-in native ACF policy, hot reload,
  watcher behavior, auditing, and diagnostics.
- [Container runtime and secret files](container-runtime.md): non-root identity,
  UID override, read-only mounts and credential rotation.
- [Live ACF validation](access-live-validation.md): controlled acceptance and
  rollback procedure for a representative deployed IOC.
- [PVAccess networking](pva-networking.md): container discovery and routable
  deployment patterns.
- [Demo guide](demo.md): full core demo and validation sequence.

## Integrators

- [Native PVA gateway](configuration.md#pva_gateway) covers explicit upstream
  addresses, mapping files, access overrides and stale inventories.
- [XRM proxy](xrm-proxy.md) describes native IOC discovery and mapping.
- [XRM demultiplexing](xrm-demux.md) covers Redis streams and timestamp validity.
- [Redis-backed NTNDArray](ntndarray.md): versioned image envelope, validation,
  acquisition-time provenance, and normative-value mapping.
- [ChannelFinder sync](channelfinder-sync.md): preview and publish configured PV
  catalog entries.
- [PVA RPC to gRPC forwarding](rpc-forwarding.md): expose reflected gRPC methods
  as RPC PVs.
- [Discovery](reccaster.md): native RecCeiver catalog registration and PVA search.
- [XRM TCP capture](xrm-capture.md): opt-in event-profile capture, Redis producer
  ownership, bounded buffering, reconnects, and delivery diagnostics.

## Contributors

- [Architecture](design.md): implemented runtime boundaries and data flow.
- [Building from source](building-from-source.md): prerequisites, pinned or
  existing EPICS/PVXS builds, tests, and local images.
- [Development guide](development.md): the contributor build/test loop.
- [Performance measurement](performance.md): repeatable ACF baseline, mixed,
  and reload-under-load benchmark report.
- [Feature state and roadmap](feature-state-roadmap.md): current capabilities and
  tracked future work.
- [Normative types roadmap](normative-types-roadmap.md): expansion beyond
  `NTScalar` and `NTScalarArray`.

## Maintainers

- [Maintainer handoff](maintenance.md#maintainer-handoff) lists required access,
  responsibilities and records.
- [PVXS patch maintenance](../patches/pvxs/README.md) covers patch verification,
  review and retirement.
- [Pinned dependency remotes](submodule-remotes.md): public submodule sources and
  pinned revision checks.
- [Release process](releasing.md): semver, image identity, publishing, and
  post-release digest synchronization.
- [Contributing](../CONTRIBUTING.md), [security policy](../SECURITY.md), and
  [third-party notices](../THIRD_PARTY_NOTICES.md).

## Historical design material

- [Sidecar retirement and migration](legacy-sidecar.md)
- [Original design proposal](history/original-design.md)
- [Initial MVP specification](history/mvp-spec.md)
- [Architecture decisions](adr/)

Historical documents explain how the project reached its current design. They
are not the current configuration or runtime contract.
