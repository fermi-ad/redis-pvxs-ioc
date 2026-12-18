# Live ACF Acceptance and Rollback Runbook

Use this runbook when a representative Fermilab IOC host is reachable. Begin
with a non-production instance. Do not recreate a production-like service,
change a mounted policy, or perform root-level writes without explicit
approval.

## Local gate before handoff

Use a clean recursive checkout for the image tests. The smoke test requires
Docker Compose and `xxd` on the host.

```sh
docker build --platform linux/amd64 --progress=plain -t redis-pvxs-ioc:acf-local .
fixture=redis:7.4.2@sha256:fbdbaea47b9ae4ecc2082ecdb4e1cea81e32176ffb1dcf643d422ad07427e5d9
REDIS_IMAGE="$fixture" REDIS_PVXS_IOC_IMAGE=redis-pvxs-ioc:acf-local \
  REDIS_PVXS_IOC_PULL_POLICY=never ./scripts/smoke-test.sh
REDIS_IMAGE="$fixture" REDIS_PVXS_IOC_IMAGE=redis-pvxs-ioc:acf-local \
  ./scripts/access-e2e-test.sh
```

For the benchmark, complete the [native build](building-from-source.md)
in a separate checkout of the same revision. Use its `build` directory.

```sh
ITERATIONS=20000 REPETITIONS=3 sh scripts/benchmark-access.sh
```

The image build runs CTest. The smoke test protects the default access-disabled
path, while the end-to-end script covers enabled ACF behavior and preserves
monitor, IOC, Redis, and access-status-PV evidence under
`build/access-e2e-run.*`. The benchmark preserves environment metadata and
every raw sample under `build/access-benchmark-report` unless `REPORT_DIR` is
overridden.

The local image is a development artifact. For release validation, use the
Linux amd64 candidate from the reviewed commit. Record its immutable digest
and follow the [qualification procedure](qualification.md).

## Scope to record

- Target host and IOC container or service.
- Authoritative Compose project, files, and working directory.
- Candidate image tag and digest.
- Mounted YAML configuration and ACF paths.
- Writable Redis-backed test PV, test identities, and test RPC.
- Unrelated containers and services that are explicitly out of scope.

## Read-only preflight

Use a bounded SSH probe:

```sh
ssh -o BatchMode=yes -o ConnectTimeout=10 \
    -o ServerAliveInterval=5 -o ServerAliveCountMax=1 HOSTNAME \
    'hostname; docker ps --format "{{.Names}} {{.Image}} {{.Status}}"'
```

Identify the authoritative deployment before changing anything:

```sh
docker inspect -f '{{.Image}} {{.Config.Image}}' IOC_CONTAINER
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' IOC_CONTAINER
docker inspect -f '{{json .Mounts}} {{json .NetworkSettings.Networks}}' IOC_CONTAINER
docker image inspect -f '{{json .RepoDigests}}' CURRENT_IMAGE
sha256sum CONFIG_PATH ACF_PATH
```

Record the current container and image IDs or digests, Compose labels, mounts,
configuration hashes, network and IP, access/config generations, test value,
and latest Redis stream ID. If watcher testing requires a replacement file,
mount the parent directory read-only in the IOC. Replace the file from the
host in the approved test directory. Keep site data in restricted storage.

Set `CONFIG_DIRECTORY` to the absolute path of the isolated inputs.
Set `CANDIDATE_IMAGE` to the approved image reference with its digest.
Check the configuration without starting the IOC.

```sh
docker run --rm --network none -v "$CONFIG_DIRECTORY:/config:ro" "$CANDIDATE_IMAGE" \
    --check-config /config/config.yaml
```

## Approved cutover

After approval, preserve the YAML, ACF, and current image digest. Recreate only
the named IOC service:

```sh
docker compose -p COMPOSE_PROJECT -f COMPOSE_FILE up -d --no-deps IOC_SERVICE
```

Confirm the selected image, mounts, IP, PVA listener, and service health. An
enabled instance must start with access generation `1`.

## Acceptance matrix

1. **Discovery and initial rights** — List protected names and aliases.
   Exercise allowed and denied GET, GET_FIELD, monitor, PUT, RPC and admin
   operations. Include both gateway and Redis names where configured.
   Prove that denied operations send zero backend commands.
2. **Dedicated reload** — Reload unchanged policy and confirm generation advances
   with a stable fingerprint. Remove access while a monitor is connected,
   confirm it disconnects and reconnect remains denied, then restore access.
3. **Whole configuration and recovery** — Reload through the configuration PV
   and SIGHUP. Confirm both generations advance. Attempt to change
   `access.enabled` and confirm the reload fails with both generations intact.
4. **Watcher** — Cover in-place write, atomic replacement, invalid or partial
   content, deletion, identical restoration without duplicate activation, and
   watcher-disabled behavior.
5. **Credentials and audit** — Exercise account and `role/<group>` credentials.
   Verify TRAPWRITE fields, denial log limits and exact counters.
6. **DNS refresh** — In isolation, use a test hostname as the sole grant.
   Change its IPv4 address, remove it and restore it. Check the rights of
   persistent clients after each completed lookup. Keep a numeric grant
   on another client as a control. Require an unchanged policy generation
   and fingerprint. Repeat an identical answer and check for zero extra
   reconnects. See [host access groups](access-control.md#host-access-groups).
7. **Queued operations** — With a simulated backend, revoke WRITE after
   admission and before dispatch. Require denied completion and zero
   backend commands for the queued PUT and RPC. Restore rights and verify a
   newly submitted command. If a reply is lost after dispatch, verify that
   the IOC does not repeat the command.
8. **Status and performance** — Inspect every access administration PV. Run all
   four benchmark modes and archive the raw data, environment, and generated
   report without applying a hard regression threshold.

## Site-only closeout checks

Local tests cover policy parsing, macros, ASG/ASL assignments, account and role
decisions, aggregate credentials, deterministic HAG refresh callbacks, actual
PVA operations, Redis non-mutation, watchers, reload paths, counters, auditing,
and performance. The following checks require a representative controls host:

- Confirm the real PVA authentication method, operator account, and
  `role/<group>` mapping using both an authorized and unauthorized identity.
- Use an approved test DNS name and record when the system resolver returns
  the changed address. Compare log and rights transitions with the fixed
  60-second interval after each completed pass. Include resolver cache and
  lookup delays in the report.
- Deny a reflected RPC backed by the deployed gRPC service and prove from
  backend evidence that its handler was not invoked.
- Validate PV discovery and the normal operator-facing client across the real
  multicast/unicast network path.
- Measure representative host load and reconnect disruption.
  Rehearse rollback in isolation before broader rollout.

## Rollback

Rollback triggers include startup failure, incorrect identity mapping,
administrative lockout without SIGHUP recovery, a denied write reaching Redis,
monitor revocation failure, inconsistent generations, or unacceptable service
disruption.

Follow [upgrade and rollback](operations.md#upgrade-and-rollback). Restore
the saved YAML, ACF and matching image digest. Recreate only the approved
test service. Verify data and permissions. Retain failure evidence.

## Report

Record the outcome, scope, before state, actions, verification, whether rollback
was exercised, and any skipped checks. Live acceptance is not complete until an
operator client passes and Redis non-mutation is proven for a denied write.
