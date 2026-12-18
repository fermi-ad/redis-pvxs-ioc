# Changelog

## v1.0.0-rc.1 - Unreleased

This candidate targets the standalone Linux amd64 IOC. Qualification and
independent review are required before tagging.

### Runtime

- Use official EPICS Base R7.0.10 and PVXS 1.5.4 sources. Keep the XRM
  extension as a reviewed patch with checksums for each file and the patch.
- Serve a configured native PVA gateway. The optional XRM sidecar discovers
  the channel map and supports capture and Redis processing for the
  sixteen-channel ES profile. Keep native gateway traffic separate from
  the Redis waveform path.
- Add explicit source time modes for read-only numeric arrays. Retain the
  existing Redis stream cursor for ordering.
- Allow per-backend keyspace readers. Blocking reads remain the default.
- Reject false command confirmations from nonfinite readbacks. Test shared
  and separate readback routes and numeric conversion boundaries.

### Upgrade and recovery

Use the [configuration guide](docs/configuration.md) to check schema version 1
and compatible legacy files. Verify access rights and the meaning of each
timestamp before cutover. Restore the previous image with its matching YAML
and access policy on rollback. The native gateway needs its own compatible
rollback image. See the [qualification procedure](docs/qualification.md).

## v0.9.0 - 2026-10-15

v0.9.0 makes the standalone Redis/PVXS service the supported runtime. The
release focuses on safe configuration changes, observable Redis continuity,
bounded operations, and production image PVs.

### Highlights

- Discover PVs through native RecCeiver integration and keep ChannelFinder
  catalog entries current after reloads and receiver restarts. The legacy
  conventional-IOC sidecar is no longer part of the main runtime.
- Validate configuration strictly and apply reloads transactionally. Invalid or
  rejected changes leave the running service alone, while unchanged Redis
  connections and subscriptions survive successful reloads. `--check-config`
  and reload diagnostics show what changed and where a reload failed.
- Add read-only Redis-backed `NTNDArray` image PVs. Malformed frames preserve
  the last good image, and separate gap/discontinuity diagnostics handle frame-ID
  rollover without turning ambiguous jumps into invented loss counts.
- Put finite bounds on writes, RPC calls, alarm publication, and ChannelFinder
  requests. Queued work is authorized when dispatched, and alarms reconcile
  after a backend recovers.
- Report whether each Redis source is connected, current, stale, reset, or
  missing history. Last-good values survive outages, while exact cursors and
  stream epochs prevent an old observation from confirming a newer command.
- Run the container as non-root UID `10001`, support mounted credentials, and
  keep gRPC and ChannelFinder integrations optional rather than startup
  dependencies.

### Upgrade notes

These changes belong to the v0.9.0 feature stack and are not part of the
preceding v0.8.2 correctness release.

- Configuration now rejects unknown keys and malformed mappings (#104). Remove
  ignored or misspelled settings and run `--check-config` before upgrading; see
  [configuration validation](docs/configuration.md).
- Configured RPC services are required by default (#117). An unavailable required
  backend rejects startup or a changed service on reload. Set `optional: true`
  only when the service may be absent; see [RPC forwarding](docs/rpc-forwarding.md).
- The container runs as UID `10001` (#118). Ensure mounted configuration,
  ACF policy, and secret files are readable by that identity, including traversal
  permissions on parent directories; see [container operations](docs/operations.md)
  and [access-policy files](docs/access-control.md).
- RecCeiver discovery is enabled by default and listens on UDP `5049` (#102).
  Allow the intended discovery traffic, choose a non-conflicting port, or set
  `discovery.enabled: false`; see [discovery networking](docs/reccaster.md).

### Release assurance

- Release images use pinned build inputs and retain their source inventory,
  SBOM, and provenance. Stable 0.9.0 promotion requires same-revision native,
  image, and candidate validation; measured 24-hour qualification; rollback to
  the published v0.8.2 image and configuration; and promotion of the qualified
  digest without rebuilding it.

## v0.8.2 - 2026-10-09

- fix native macOS PVA startup by avoiding a second libevent threading state
- use individually owned upstream redis-adapter subscriptions so replacing or
  rejecting a staged runtime cannot remove another runtime's reader
- resume live reads from the exact snapshot stream ID, preserving updates
  between snapshot acquisition and reader activation
- isolate displayed readback from confirmation observations and require a
  confirmation stream position newer than the pre-command snapshot; metadata
  changes no longer replay observations into pending writes
- evaluate major alarm thresholds before warning hysteresis retention
- decode scalars and arrays with validated lengths and safe copying; accept
  empty numeric arrays and preserve the last good value on malformed input
- mark initial-only fallback values invalid until valid source data arrives,
  without attributing a fabricated source timestamp to them
- fence retired callbacks and suppress commands and alarm publication from
  staged runtimes until activation
- run Redis/PVA regression tests with an isolated, automatically cleaned-up
  Redis fixture as part of the normal CTest and image build

## v0.8.1 - 2026-08-03

- serialize access-policy reconfiguration and watcher reloads
- clear recovered ACF watcher errors while retaining the last good policy

## v0.8.0 - 2026-08-03

- add explicitly enabled native EPICS ACF enforcement for PV, RPC, and admin
  endpoints, with inherited ASG/ASL assignments and strict supported-subset
  validation before activation
- hot-reload policy, macros, assignments, defaults, and watcher settings through
  whole-config reload, SIGHUP, the dedicated access reload PV, or optional
  stable-content file monitoring while retaining the last good policy on failure
- cache aggregate channel rights so allowed requests perform one atomic load,
  keep Redis updates and monitor fan-out authorization-free, and disconnect
  clients immediately when live rights change
- add access status PVs, process-lifetime counters, fingerprints, rate-limited
  denial logs, TRAPWRITE auditing, and HAG DNS refresh for connected clients
- consolidate dependencies on official PVXS 1.5.2 and EPICS Base R7.0.10 with
  one narrow HAG-refresh API extension
- add enabled-policy examples, end-to-end Redis/PVA reload coverage, an
  access-disabled smoke gate, and a repeatable no-threshold performance report

## v0.7.0 - 2026-07-31

- add fully-qualified PVA aliases that share one configured PV runtime, Redis
  subscription, write route, and confirmation path
- support alias add/remove/rename during hot reload and publish aliases to
  ChannelFinder with an `aliasOf` property
- migrate the legacy-sidecar RecCaster dependency from the removed
  `ChannelFinder/recsync/client` tree to the standalone
  `ChannelFinder/reccaster` repository

## v0.6.1 - 2026-07-14

- publish the project under the BSD 3-Clause License and package the license and third-party notices in the runtime image
- remove the vendored `tcast` and `acnetPV` sources and their legacy-sidecar build integration from the public release tree
- pin the redis-adapter HTTPS-submodule transport fix so recursive public clones do not require GitHub SSH credentials
- reorganize the public documentation around current features, configuration, operations, architecture, and contribution paths
- add a complete native source-build guide and Docker patterns for forwarding an existing `EPICS_*` environment
- make public pull-request validation independent of Fermilab credentials and self-hosted infrastructure
- refresh the default runtime image examples to the validated v0.6.0 release while preserving the independently versioned legacy sidecar
- document and smoke-test the full built-in diagnostic PV surface and rejected hot-reload behavior
- separate the optional gRPC reflection example from the default demo so core startup and reload validation do not wait on an absent backend

## v0.6.0 - 2026-06-30

- add generic reflection-based PVA `pvxcall` to gRPC forwarding with top-level `rpc_services` config
- discover backend gRPC services at startup through server reflection and expose one RPC PV per reflected method
- map gRPC request defaults and `pvxcall` arguments into dynamic protobuf requests, then return replies as generic PVA structs
- add gRPC/protobuf build and runtime dependencies to the container image and document the RPC forwarding model
- bump `third_party/redis-adapter` to include the data-mover crash fix from redis-adapter #96

## v0.5.2 - 2026-06-26

- publish read-only main-runtime metadata aliases for the release version and git revision:
  `<server.instance>:revision`, `SYS:<server.instance>:version`, and `SYS:<server.instance>:revision`

## v0.5.1 - 2026-06-26

- publish an always-on read-only `<server.instance>:version` PVA string with the running `redis-pvxs-ioc` release version

## v0.5.0 - 2026-05-13

- keep the legacy sidecar IOC alive in non-interactive Docker/Compose mode while preserving an interactive IOC shell for TTY-attached runs
- make Redis alarm stream events schema-compatible with `fermi-ad/epics-alarm-push` commit `cfbee1e110cf8b08c79c5faf604e0a859bcffbfe`
- add `linStat` to the prelinked legacy sidecar support-module bundle as an opt-in Linux statistics capability

## v0.4.0 - 2026-05-12

- major legacy sidecar compatibility release for controls EPICS ecosystem adoption
- add a prelinked support-module bundle to the conventional IOC sidecar: `seq`, `sscan`, `calc`, `asyn`, `std`, `pcre`, `StreamDevice`, `lua`, `iocStats`, `alive`, `autosave`, `busy`, and `caPutLog`
- include Fermilab `tcast` and `acnetPV` in the sidecar image as opt-in capabilities while keeping them inactive by default
- keep support-module behavior isolated in the sidecar lane so the Redis/PVXS runtime remains PVA-first and hot-reload focused
- document the support-module adoption path, pinned public remotes, and vendored FNAL compatibility sources

## v0.3.0 - 2026-05-06

- add direct ChannelFinder sync for Redis-sourced PV definitions with dry-run JSON and HTTP publish modes
- add optional `channelfinder` config metadata for owner, tags, and properties
- include upstream RecSync/RecCaster in the legacy sidecar image for conventional IOC record cataloging
- expose RecCaster status records under `LEGACY:RecCaster:` and publish UDP `5049` in the legacy compose overlay
- document the split catalog model: RecCaster for sidecar records, direct ChannelFinder sync for Redis-backed PVs

## v0.2.0 - 2026-04-28

- add an optional conventional IOC sidecar image/demo for base-record `.db` workflows with PVA exposure through `pvxsIoc`
- keep the main `redis-pvxs-ioc` runtime PVA-first with no `.dbd`, `.db`, or `iocInit()` behavior
- make the legacy sidecar compose path registry-first while preserving an optional maintainer build overlay
- disable CA server behavior in the sidecar by default and require `LEGACY_IOC_ENABLE_CA=YES` for opt-in CA compatibility

## v0.1.2 - 2026-04-22

- make the default PVA multicast configuration host-agnostic instead of assuming a specific interface name
- keep `EPICS_HOST_INTERFACE` as an explicit opt-in override when interface pinning is required
- harden version metadata generation and smoke-test cleanup based on packaging review follow-up
- make the default demo/smoke image reference track the published `v0.1.2` release tag

## v0.1.1 - 2026-04-22

- switch the container build/runtime base image to Ubuntu 24.04
- add a container entrypoint that exports the standard EPICS CA/PVA multicast network defaults before launching the IOC
- install `iproute2` and `iputils-ping` in the runtime image for basic network diagnostics
- make the default demo/smoke image reference track the published `v0.1.1` release tag

## v0.1.0 - 2026-04-22

- first formal `redis-pvxs-ioc` release
- standalone PVA-only Redis-backed IOC runtime with hot config reload
- registry-only compose demo and smoke validation path
- semver-aware CMake project version and binary `--version` output
