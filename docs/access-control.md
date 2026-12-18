# Access control

Native EPICS access security is optional and disabled by default.
For public controls, enable it at startup. Use
[the restrictive example](../demo/config.access.restrictive.yaml) and
[its access security file (ACF)](../demo/access.restrictive.acf).
Replace the placeholder identities. Its `DEFAULT` group grants no access.
The observer can read process data. The operator can also write the assigned
setpoint. Only the administrator can read diagnostics or request a reload.
The example assigns the `OPERATORS` group to RPCs but defines no RPC service.
If process and RPC rights differ, give the service a dedicated group.

Verify the identity and roles supplied by the PVA client on the deployment
network. ACF controls authorization. It does not enable TLS.
The following demo settings use a different policy with public reads.

```yaml
access:
  enabled: true
  file: access.acf
  macros:
    IOC: demo
  watch:
    enabled: false
    interval_ms: 1000
    settle_ms: 250
  defaults:
    pv: {asg: DEFAULT, asl: 0}
    rpc: {asg: DEFAULT, asl: 0}
    admin_read: {asg: DEFAULT, asl: 0}
    admin_write: {asg: ACCESS_ADMINS, asl: 0}
```

`access.enabled` is startup-immutable. A reload that changes it fails.
Restart the process to enable or disable access control. When disabled,
endpoint `access` assignments and an enabled watcher are rejected so a file
cannot accidentally imply protection which is not active. The disabled data
path uses the generation registry without an authorization wrapper.

When enabled without `file`, the built-in `ASG(DEFAULT) { RULE(0, READ) }`
policy makes every default-assigned endpoint read-only, including gateway
PUT/RPC and admin reload commands. The file watcher and macros require a file.
A missing or invalid configured file prevents startup. On reload, the last
valid policy stays active. Relative paths resolve against the main YAML file. Macros
are expanded before validation, fingerprinting, and activation.
`asl` is limited to `0` or `1`. Per-endpoint assignments override the defaults:

```yaml
pvs:
  - name: magnet:current
    # ...
    access: {asg: OPERATORS, asl: 0}

rpc_services:
  - endpoint: query-server:50051
    service: example.Query
    access: {asg: QUERY_USERS, asl: 0}
```

Gateway manifest entries cannot specify policy. Use main YAML
`pva_gateway.access_overrides: {"EXACT:EXPORTED:NAME": {asg: OPERATORS, asl: 0}}`
for explicit canonical-name or alias exceptions in a custom ACF. Gateway aliases
share their upstream source while authorization remains specific to each exported
name. The manifest watcher applies transactions internally and works with the
read-only default policy.

Use uppercase ACF keywords. Define every assigned access security group
(`ASG`). A `RULE` accepts access security level (ASL) 0 or 1, rights
`NONE`, `READ` or `WRITE`, and an optional `TRAPWRITE` or `NOTRAPWRITE`.
Only user access groups (`UAG`) and host access groups (`HAG`) can restrict
a rule. Define each UAG and HAG before a rule references it. When braces
are present, an ASG or RULE body must contain at least one entry.
The validator rejects unknown constructs, `CALC()` and `INPA`
through `INPU`. It reports the line and column of the error.
`--check-config` validates the expanded source policy without activating it
or checking DNS. Test the actual permissions after startup.

## Host access groups

The IOC retains the macro-expanded operator ACF and its fingerprint.
At startup and on policy reload, it resolves host access group (HAG)
names before activation. A numeric IPv4 entry needs no lookup. For each
distinct hostname, the IOC uses the first IPv4 address from the system
resolver. A port on a host entry does not restrict the client's port.
Duplicate addresses count once in a group. Use bare `HAG(name)` for an
empty host group. Empty braces are invalid. Invalid numeric addresses, IPv6 literals
and ports above 65535 fail validation.

For policies with hostnames, a worker repeats resolution 60 seconds after
the previous pass completes. This interval is independent of the file
watcher and DNS TTL. Resolver latency and caching can delay detection of a
change. Existing rights remain in force until the result takes effect.
The lookup runs outside the access lock. A result for an older policy
cannot replace a newer policy. The worker checks for cancellation between
lookups. Shutdown can wait for the current system resolver call.

If resolution fails, the next effective policy omits that hostname with
no grace period. Other valid members and independent grants still apply.
If a group has no remaining addresses, the IOC renders an empty group as
`HAG(name)` and keeps the rule condition. A later successful lookup can
restore that member only under the current policy.

The IOC serializes activation with policy reload. It supplies the numeric
policy through the public EPICS Base `asInitMem()` API only when the effective
bytes change. A DNS refresh preserves `access:generation` and
`access:policyFingerprint`. Unchanged membership causes no reconnect.
Check the IOC log for `HAG host unresolved`, `HAG membership updated` or
`HAG refresh failed`. Verify `access:rightsChanges` and test the affected
operations. The fingerprint alone cannot prove current rights.

## Authorization behavior

The IOC closes a channel if its account or role contains an embedded NUL.
An audit-only change to `TRAPWRITE` takes effect during policy activation,
even if the underlying write permission stays the same.

PVA GET, GET_FIELD, ARRAY reads and monitor setup require EPICS `READ`.
PUT, PUT_GET, PROCESS, ARRAY writes and RPC require `WRITE`. A GET requesting
processing also requires `WRITE`. PV names remain discoverable.
A denied operation returns `access denied`. The IOC evaluates the client
account and each `role/<role>` credential independently. Any granting
identity allows the operation. The first matching WRITE rule for each
identity selects its audit option.

The IOC caches rights per connected channel. Redis updates and monitor
delivery do not evaluate policy. When EPICS reports a rights change, the
IOC clears cached rights immediately. If the combined rights change after
recomputation, the channel closes. This stops active monitors. Long-lived
clients must reconnect under the current policy.

Permitted `TRAPWRITE` operations emit an authorization record and a separate
completion record with the same process-local `id`. `phase=authorization` and
`result=allowed` record the policy decision. `phase=completion` reports
`success`, `error`, `cancelled`, `abandoned` (handler released the operation
without a reply) or `denied`, exactly once. Completion describes the PVA
operation. A backend may already have acted before cancellation, timeout
or error. Do not use these events to trigger command replay.

A queued PUT/RPC rechecks its rights immediately before dispatch. If a policy
reload or HAG refresh removed WRITE after admission, the operation is refused
before reaching the backend. A `TRAPWRITE` operation then records
`phase=authorization result=denied` and `phase=completion result=denied` under
its admitted `id`, so the refusal is not mistaken for a backend error. If the
client cancelled the operation first, it completes as `cancelled` and the late
denial is recorded with `id=0`, so a completion is always that id's last record.

Writes denied at admission retain an authorization audit with `id=0` and no completion
record. Records include operation kind, PV, account, peer, authentication method
and policy assignment. Text fields are bounded to 256 bytes plus a truncation
marker and control characters are replaced. PUT previews remain bounded. RPC
payloads and backend error strings are omitted. Ordinary permitted writes do not
format payloads. The separate denial diagnostic is limited to once per five
seconds per operation kind and live channel, while denial counters remain exact.
Its two timestamps expire with the channel. No historical peer/PV map is retained.
Expired weak client references are pruned when a new client joins an access member,
so repeated short-lived connections do not accumulate until the next policy reload.

`SYS:<instance>:access:operations` counts all access-controlled authorized PUT/RPC
operations and their in-flight, success, error, cancelled, abandoned and denied states,
independently of `TRAPWRITE`. It also reports suppressed denial diagnostics and
the live channels holding rate-limit state. These process-lifetime counters
survive policy reloads. Authorization denials remain in `access:deniedReads` and
`access:deniedWrites`. Queue and backend-specific observations remain in the
operation/RPC diagnostics.

## Reload and file watching

A whole YAML reload rereads the ACF. To reload only the policy, set
`INSTANCE` to the configured instance and write the reload PV.

```sh
pvxput "SYS:${INSTANCE:?set the IOC instance}:access:reload" 1
```

SIGHUP remains the recovery mechanism if policy denies the reload command.
Invalid, missing, or partially written policies retain the last good policy and
do not increment the access generation.

The optional watcher polls the configured path. For atomic replacement,
mount the parent directory in the container. A single-file bind mount can
still point to the original file after a host rename. The watcher waits for
stable content for `settle_ms`. It skips repeated attempts with unchanged
invalid content. Fingerprints identify the policy for diagnostics.

After building the local `redis-pvxs-ioc:acf-local` image, pull the same
Redis fixture used by image CI. The isolated test requires both images
to be present locally.

```sh
fixture=redis:7.4.2@sha256:fbdbaea47b9ae4ecc2082ecdb4e1cea81e32176ffb1dcf643d422ad07427e5d9
docker pull "$fixture"
REDIS_IMAGE="$fixture" REDIS_PVXS_IOC_IMAGE=redis-pvxs-ioc:acf-local \
  ./scripts/access-e2e-test.sh
```

The script uses uniquely named temporary containers and a network, removes
them on exit, and leaves its logs and status-PV evidence under
`build/access-e2e-run.*`.

See [`../demo/config.access.yaml`](../demo/config.access.yaml) and
[`../demo/access.acf`](../demo/access.acf) for a complete opt-in example.
