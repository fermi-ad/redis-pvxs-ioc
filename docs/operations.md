# Operations and Diagnostics

## Upgrade and rollback

Check the [support matrix](maintenance.md#support-matrix) and
[schema compatibility](configuration.md#schema-compatibility) first.
Use an isolated network and simulated devices for candidate testing.
Keep production PV names, command streams and hardware out of the test.

### Save the baseline

1. Identify the authoritative host, Compose project, files and service.
   Record the running image ID, version, revision and registry digest
   where available.
2. Save the exact YAML, ACF, macro values, gateway manifests and cache,
   sidecar settings, mounts, runtime identity and network settings.
   Preserve secret references and access to the matching secret versions.
   Store sensitive inputs separately from public evidence.
3. Verify that you can retrieve the previous image by digest. For a custom
   local image, verify its full image ID and revision. Preserve a local
   copy for recovery. Keep the original files unchanged.
4. Save the PV and alias inventory, types, dimensions, units, alarm rules,
   read/write/confirmation routes and access assignments. Record baseline
   backend and required-source health. Record any existing faults separately.

### Check compatibility

Set `OLD_IMAGE` and `NEW_IMAGE` to immutable image references. Copy the two
input sets to `before/` and `after/` with relative paths intact.
For absolute file paths, add matching read-only mounts. Use separate
snapshots for any shared mutable manifest or secret.

```sh
docker run --rm --network none -v "$PWD/before:/config:ro" \
  "$OLD_IMAGE" --check-config /config/config.yaml
docker run --rm --network none -v "$PWD/after:/config:ro" \
  "$NEW_IMAGE" --check-config /config/config.yaml --json
docker run --rm --network none -v "$PWD/before:/before:ro" \
  -v "$PWD/after:/after:ro" "$NEW_IMAGE" \
  --diff-config /before/config.yaml /after/config.yaml --json
```

Review all change lists and `restart_required`. A diff needs two valid
inputs for the new binary. If it rejects the old format, compare the old
runtime inventory with the migrated inventory. Document each change.
Check ACF contents, reflected services and live gateway mappings separately.
A missing manifest can select a stale cache or leave the gateway waiting.

Classify each installation as compatible, requiring migration, custom or
unverified. Record missing files and unsupported commands as gaps.
Do not infer compatibility from an image version or a PV count.
An unexplained change to a supported interface blocks qualification.

### Exercise both consumer profiles

Use the [simulated consumer tests](../tests/rc_consumers_tests.cpp) as a
starting point. Repeat each applicable check after rollback.

| Profile | Checks with simulated producers and clients |
| --- | --- |
| Allison scanner | Compare the float64 accepted target and the independent measured position in mm. Check the Boolean brake command, aliases, confirmation route and exact command bytes. Target acceptance does not prove motion. |
| Invasive BCM Pi | Verify float32 voltage, eight ADC values in V, the uint8 mask and reset pulse. Stop the required uint64 heartbeat. Verify INVALID and loss of readiness. Resume it and check a new value and timestamp. Leave the hardware bridge unchanged. |
| Both | Test allowed and denied reads, commands, RPCs where configured, and administration separately. Include aliases. Compare Redis keys, payloads, exact stream IDs and timestamp validity. Require a new matching observation on every repeated confirmed command. |

For control profiles, use [a restrictive ACF](access-control.md).
Before dispatch, revoke WRITE for a queued request. Verify zero backend
commands for that request. After dispatch, withhold a reply and check
for zero automatic retries. See [uncertain writes](#uncertain-writes).
Simulation does not establish complete site or hardware coverage.

### Change the image and verify recovery

After the isolated checks and site authorization, update only the named
service in the deployment-owned configuration. Use the approved image
version and digest. If the deployment uses a single Compose file, run
the following command with the recorded project, file and service.

```sh
docker compose -p "$PROJECT" -f "$COMPOSE_FILE" up -d --no-deps "$IOC_SERVICE"
```

1. Verify the actual image digest and mounts. Check version, revision,
   configuration generation, policy fingerprint and access state.
2. Compare names and rights with the baseline. Use a fresh PVA client to
   verify the source sequence and payload of a new sample.
3. Check `backend:health`, `ready` and `source:status` together.
   A connected backend can have missing, stale or invalid required sources.
   Inspect each failed row and its cursor. Verify continued progress on
   unaffected backends. Check the [source health guide](source-health.md).
4. For a gateway, check `gateway:status`, manifest revision and mappings.
   Verify the actual upstream path. For [XRM capture](xrm-capture.md),
   verify a complete new pulse and its time validity at the PVA client.
   Check drops and uncertain writes separately. Redis readiness alone
   cannot establish gateway or capture recovery.

In isolated [qualification](qualification.md), measure recovery from service
restoration at the same endpoint to the first correct sample produced after
restoration and received over PVA. Use a monotonic clock. The RC1 limits are
20 seconds for one Redis outage, 20 seconds for one XRM disconnect and
45 seconds for repeated XRM connection failures, including retry delay.
Test changed-address discovery separately.

### Restore the previous service

If startup fails, rights differ unexpectedly or new data fails verification,
stop the cutover. Preserve logs and counters. Resolve any uncertain commands
before enabling control clients.

1. Restore the previous immutable image reference and its matching inputs.
   In the isolated RC1 test, restore the published
   [v0.9.0 image](https://github.com/fermi-ad/redis-pvxs-ioc/releases/tag/v0.9.0)
   with the saved v0.9.0 YAML and ACF.
2. For a custom ICM gateway, restore its own image, YAML, ACF, mapping files
   and matching sidecar settings. Stock v0.9.0 lacks the native gateway.
   The [ICM rollback test](qualification.md#rollback-inputs) checks the
   local image ID and revision before testing 2,699 mappings and seven
   aliases in isolation. Keep the separate XRM waveform IOC outside that
   service change.
3. Recreate only the affected service with the recorded deployment command.
   Do not clear Redis or replay outstanding commands.
4. Repeat the identity, fresh-data and access checks. Save before and after
   results, including permitted and denied operations in isolation.
   If recovery fails, keep control clients disabled and report the failure
   to the deployment operator.

## Built-in PVs

The runtime always installs these PVs using `server.instance`. They are not
prefixed by `server.namespace`.

| PV | Type/access | Meaning |
| --- | --- | --- |
| `<instance>:version` | string/read | `redis-pvxs-ioc v<version>` |
| `<instance>:revision` | string/read | `redis-pvxs-ioc <git-revision>` |
| `SYS:<instance>:version` | string/read | Version alias |
| `SYS:<instance>:revision` | string/read | Revision alias |
| `SYS:<instance>:config:reload` | int64/write | Write any value to request reload |
| `SYS:<instance>:config:generation` | int64/read | Active generation, starting at `1` |
| `SYS:<instance>:config:lastStatus` | string/read | Active/rejected/failed status |
| `SYS:<instance>:config:lastError` | string/read | Last reload error, empty after success |
| `SYS:<instance>:config:lastDiff` | string/read | JSON differences for the current attempt, `{}` if parsing failed |
| `SYS:<instance>:config:reloadStatus` | structure/read | Attempt, phase, duration, change counts and per-backend outcomes |
| `SYS:<instance>:stats:pvCount` | int64/read | Canonical Redis PVs, gateway PVs and published RPCs, excluding aliases |
| `SYS:<instance>:stats:ndarrayInvalidFrames` | uint64/read | Invalid NTNDArray frames since startup |
| `SYS:<instance>:stats:ndarraySkippedFrames` | uint64/read | Skipped frame IDs within the configured gap limit |
| `SYS:<instance>:stats:ndarrayDiscontinuities` | uint64/read | Frame ID discontinuities since startup |
| `SYS:<instance>:stats:operations` | structure/read | Write queue counts, reservations, peaks and configured limits |
| `SYS:<instance>:rpc:status` | structure/read | RPC discovery/retry state, per-service call outcomes and RPC queue reservations |
| `SYS:<instance>:alarms:status` | structure/read | Alarm delivery state, outcomes, reconciliation and reservations |
| `SYS:<instance>:backend:health` | string/read | `<connected>/<total> connected`, with disconnected aliases when applicable |
| `SYS:<instance>:source:status` | structure/read | Required-source readiness and per-source validity, freshness, exact cursors, epochs and recovery counters |
| `SYS:<instance>:ready` | bool/read | Readiness of all required Redis data sources only |
| `SYS:<instance>:gateway:status` | structure/read | Manifest, cache, upstream connectivity and operation counters |
| `SYS:<instance>:discovery:status` | structure/read | RecCeiver session and catalog update state |
| `SYS:<instance>:access:reload` | int64/write | Request an ACF-only reload |
| `SYS:<instance>:access:enabled` | bool/read | Startup access-control state |
| `SYS:<instance>:access:generation` | int64/read | Active ACF generation, `0` disabled, `1` after enabled startup |
| `SYS:<instance>:access:lastStatus` | string/read | Last policy/watcher status |
| `SYS:<instance>:access:lastError` | string/read | Last policy/watcher error |
| `SYS:<instance>:access:policyFingerprint` | string/read | Fingerprint of expanded active policy bytes |
| `SYS:<instance>:access:watchStatus` | string/read | Watcher state and path |
| `SYS:<instance>:access:activeClients` | int64/read | Connected access-controlled channels |
| `SYS:<instance>:access:deniedReads` | int64/read | Process-lifetime denied-read count |
| `SYS:<instance>:access:deniedWrites` | int64/read | Process-lifetime denied-write count |
| `SYS:<instance>:access:rightsChanges` | int64/read | Process-lifetime changed-rights count |
| `SYS:<instance>:access:operations` | structure/read | Authorized PUT/RPC counts, completion outcomes and live denial-rate state |

## Reload

For a container, send SIGHUP to the identified IOC. For PVA, use the
configuration reload PV instead. Use one method per attempt.

```sh
docker kill --signal HUP "${IOC_CONTAINER:?set the IOC container}"
```

```sh
pvxput "SYS:${INSTANCE:?set the IOC instance}:config:reload" 1
```

The runtime parses and validates the entire replacement file, stages the next
generation, and only then applies it. A successful reload increments
`config:generation`, reports `generation <n> active`, and clears
`config:lastError`.

`config:reloadStatus` describes the latest startup, whole-file reload,
gateway manifest attempt (`kind=gateway-manifest`) or optional RPC recovery
publication (`kind=rpc-recovery`).
Its monotonically increasing `attempt` is separate from `activeGeneration` and
`candidateGeneration`. Rejected attempts do not advance the active generation.
It reports the schema version, elapsed `durationMs` at each published phase, and
`running`, `committed`, `committed-with-error`, `rejected` or `failed` state. The
terminal duration includes parsing, preparation, cutover and synchronous refresh.
An `unchanged` gateway manifest keeps the active generation.
Asynchronous alarm/discovery convergence is reported by their own diagnostics.
Startup failures before PVA is available remain visible in the configuration log.

The `added`, `removed`, `recreated` and `retained` counts cover canonical
Redis and gateway PVs. `metadataChanged` counts updates within retained
runtimes. `aliasesChanged` and `accessChanged` are independent difference counts
(access includes a policy/defaults/watcher entry). RPC changes remain in
`config:lastDiff` and the `rpc` preparation phase. Counts on a rejected attempt
describe proposed changes. The JSON in `config:lastDiff` uses the same
categories as [offline differences](configuration.md#offline-configuration-differences).
It omits credential values. If parsing fails, `diffKnown=false`. The IOC
clears the counts, backend rows and `config:lastDiff` for that attempt.

The aligned `backends.name/action/preconnect/cutover` arrays record Redis backend
preparation. Actions are `retained`, `created` or `removed`; preconnect is
`connected`, `disconnected`, `failed`, `not-tested` or `not-applicable` at the
time of preparation. A disconnected backend can still commit with fallback values;
this snapshot is not a continuing health or readiness claim. Cutover is `active`
or `removed` after commit, and `previous-preserved` or `not-activated` after
rejection. Only attempted backends are included if construction fails early.
No endpoints, credentials or values are embedded in these rows. A structured
configuration log records the same terminal result, duration and counts.

Parsing or schema errors report `reload failed`. A replacement that parses but
cannot be safely applied reports `reload rejected`. In both cases the generation
number remains unchanged. Preparation and final-gate rejection preserve the
active values, channels, pending confirmations, access policy and discovery
catalog. The complete endpoint set is prepared before policy activation, then
published as one snapshot. No endpoint-by-endpoint installation occurs after
policy activation. Metadata refresh uses the latest source sample, including
updates received during preparation.

Removing an alias disconnects that alias's channels while retaining canonical
and unchanged-alias monitors. Once the complete generation is published, a later
notification/refresh failure is reported as `generation active; refresh failed`,
with the committed generation retained; it is not reported as a rollback.

Unchanged Redis backend definitions retain their existing adapters. Only PVs
whose reader topology or referenced backend changes are replaced. An unrelated
backend edit or alarm-stream edit therefore preserves cached readback, owned
subscriptions and pending confirmations on unchanged runtimes. Staging a new
runtime does not globally defer the existing readers.

Unchanged RPC service definitions retain their reflected methods, bridge and PVs,
including when that backend is temporarily unavailable. Access assignments still
follow the new configuration. Changing endpoint, service, suffix or defaults
rebuilds that service; restarting the IOC refreshes all reflected schemas. Optional
service recovery publishes a new configuration/catalog generation using the
current policy, without rereading the ACF. RPC retry and call diagnostics are
documented in [RPC forwarding](rpc-forwarding.md).

Restart the process to change `server.instance`, `server.namespace`, interfaces,
ports, beacon configuration, discovery settings or operation limits.

When access control is enabled, whole-config reload also rereads and activates
the ACF. `SYS:<instance>:access:reload` reloads only that policy, and an optional
settled file watcher can do the same automatically. Access enablement cannot
change through reload. See [Access control](access-control.md).

## Write operations

Write operations run on a bounded worker pool. Canonical PVs and their aliases
share one serial queue. The default is one active write plus at most 16 queued
writes per canonical PV, a 64 MiB aggregate payload reservation and a 32 MiB
payload limit. Reservations include active operations and charge at least 256
bytes per operation. They measure payload/bookkeeping reservations, not total
process RSS. `stats:operations` reports accepted and finished executor tasks,
overloads, deadline expirations, cancellations, current queue/running counts and
reservation peaks; a finished task is not necessarily a successful backend write.

Cancellation before dispatch prevents the Redis write. Rights are checked again
at dispatch. A cancellation or deadline after dispatch cannot undo a command
Redis may have accepted. The IOC does not replay it, and the next write for that
PV waits for the underlying worker to finish. Readback confirmation still uses
the configured wait (250 ms by default); value matching establishes an observed
readback rather than command causality.

The total operation deadline includes queue time. If omitted, it is the larger
of five seconds and the configured confirmation wait plus two seconds. See
[`limits`](configuration.md#operation-limits) for overrides. PVA callbacks do not
wait for Redis or confirmation.

### Uncertain writes

If a timeout, cancellation or disconnect occurs after dispatch, the command
may already have reached the backend. Stop automatic client retries.
Save the request time, PV name, access audit ID if available, stream
cursor and backend evidence. Check the command consumer and independent
readback before deciding whether a new request is appropriate.
A matching readback alone cannot identify which command caused it.

On either a shared or a separate confirmation route, NaN, infinity and
transform overflow cannot confirm a finite command. Check each array
element as well as length. Investigate the input and transform before
issuing a new command.

## Alarm delivery

A dedicated worker delivers alarms. Runtime callbacks update fixed-size current
state and a bounded transition queue without waiting for Redis. Healthy delivery
preserves queued transitions in order. After overload, rejection or a transport
failure, pending history is coalesced and the worker reconciles each active PV's
current alarm state, including clears, without requiring another source update.
A one-second heartbeat detects a disconnected idle connection; retries wait one
second, with 500 ms socket connection and I/O timeouts.

This is current-state recovery, not durable delivery of every transition. An
interrupted reply may mean Redis accepted an earlier record; reconciliation can
therefore repeat a state. The stream keeps its existing fields and alarm/clear
representation. Healthy events retain their observation time; recovery snapshots
use the reconciliation time (Unix seconds). Messages are capped at 512 bytes,
with UTF-8 boundary truncation and a trailing `...` when necessary.

Preparation reserves state without publishing. Registrations become active only
at commit, and retired runtimes cannot enqueue new alarms. When the alarm backend
or stream changes, the old worker drains its in-flight call and stops before the
new publisher is enabled. Unchanged runtimes retain their readback and subscriptions.

`alarms:status` is updated once per second and on successful reload, under the
admin-read access assignment. It reports `staged`, `idle`, `disconnected`,
`recovering`, `ready` or `stopped`; accepted deliveries (`sent`), server rejections
and transport failures are counted separately. `reconciled` counts accepted
current-state snapshots. `coalescedUpdates`, `discardedTransitions` (queued
history discarded) and `messagesTruncated` expose lossy recovery or bounds.
`registrations` includes prepared/retained owners; `active` counts canonical
current owners and `pending` counts states needing delivery. Queue depth, reserved
bytes, peaks and configured limits are reported separately. Counters belong to
the publisher and reset when its backend or stream is replaced.

## Container verification

The image includes PVXS clients:

```sh
IOC=redis-pvxs-ioc-demo
PV_ENV='EPICS_PVA_AUTO_ADDR_LIST=NO EPICS_PVA_ADDR_LIST=127.0.0.1'
PVX=/opt/redis-pvxs-ioc/bin/pvxs

for pv in \
  demo:version \
  demo:revision \
  SYS:demo:config:generation \
  SYS:demo:config:lastStatus \
  SYS:demo:config:lastError \
  SYS:demo:stats:pvCount \
  SYS:demo:backend:health
do
  docker exec "$IOC" sh -lc "$PV_ENV $PVX/pvxget $pv"
done
```

Run `./scripts/smoke-test.sh` from the repository root for end-to-end value,
write, alarm, successful reload, rejected reload, and diagnostic PV validation.

## Network troubleshooting

The default Compose stack uses a private bridge, so validate it inside the
container. A real controls deployment needs a routable `ipvlan`, `macvlan`, or
host-network identity. See [`pva-networking.md`](pva-networking.md).
