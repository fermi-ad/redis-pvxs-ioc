# Qualifying 1.0.0-rc.1

Only a successful run on the reviewed merge commit and its immutable Linux
amd64 image can establish readiness. See the [RC1 checklist](roadmap-v1.0.md)
and the [machine-readable policy](qualification-policy.json). Existing
0.9.0 evidence remains tied to its original source and platform matrix.

## Mandatory isolated tests

Use continuously changing synthetic input in the private qualification
network. Measure intervals with a monotonic clock. For recovery tests, start
when the service returns at the same endpoint. Require a sample produced after
restoration and received by the PVA client. Reject a retained sample, a partial
pulse or a connection event as proof of recovery.

| Test | Maximum interval | Required evidence |
| --- | ---: | --- |
| Startup | 5 s | All monitors receive the first published sample. Verify the next sample and no new listener overflows or drops. |
| Redis outage | 20 s | Correct new content delivered after the service returns. |
| Single XRM capture disconnect | 20 s | A complete new pulse reaches the PVA client. |
| Repeated XRM connection failures | 45 s | A complete new pulse arrives within the limit, including the retry delay. |

Run 20 separate startup trials at each of 16, 32 and 64 independent client
contexts. Use new containers before the endurance run. Test Redis and XRM
faults in the first and last hours. Preserve the original records and timing
reports. Every trial must pass. Do not average results across trials.

## Rollback inputs

- **Stock service.** Verify the published
  [0.9.0 release](https://github.com/fermi-ad/redis-pvxs-ioc/releases/tag/v0.9.0)
  and retained asset digests. Require source
  `869c076f9851a2eb58e63a9d16c8db3cec4e0524` and registry digest
  `sha256:79ecf695a4096523d6396988c669dbef0c35eed8c178b348c4ce518da1209a43`.
- **Gateway.** Verify the separately retained ICM image by its local Docker
  image ID `sha256:ac266324b1ba187fc10d788594b2684418a7afe1c483b620abbd4ea55b55ed82`
  and revision `298404f261d5f7edff93ec8ad8e802d221b6b9cc`. Use only the
  isolated reference peer, recorded test configuration and access policy.
  Check the affected and surviving routes, the 2,699 mappings and seven
  aliases, a permitted read and a denied write. The published 0.9.0
  service lacks the native gateway.

If either input is unavailable, stop before the endurance run. Never use an
installed IOC, its credential files or an operator network for fault injection.

## Run and retain evidence

1. Merge the complete reviewed runtime/dependency/release source into `main`,
   with `VERSION=1.0.0-rc.1` and its changelog. Review the representative workload,
   pacing and resource choices below in the same PR; dispatch has no approval
   checkbox, check assertions, duration override, image override, or existing
   container/project input. Subsequent runtime or policy changes require a new
   same-source candidate and CI runs.
2. Verify the rollback inputs above. Check the official dependency revisions,
   [XRM patch manifest](../patches/pvxs/manifest.json), image inventory and
   SBOM against the reviewed source.
3. Obtain successful **Native Redis/PVA validation**, **Validate redis-pvxs-ioc
   image** (on adlinux3), and **Publish redis-pvxs-ioc candidate image** runs on the
   exact final main revision. The verifier rejects PR merge refs, forks,
   failed required jobs, omitted required tests, stale attempts and other
   revisions. Linux arm64 remains informational.
4. Dispatch **Qualify redis-pvxs-ioc candidate image** from that same main revision
   with those three numeric run IDs. The read-only workflow runs on adlinux3 and
   is bounded to 28 hours, including setup and the measured 24-hour soak. It
   builds a local helper image using the exact candidate source, a digest-pinned
   isolated BuildKit builder limited to four CPUs/4 GiB, and a narrow patch that
   adds steady-clock send timing to the existing exact-pixel frame client.
   The qualified immutable IOC image is pulled and never rebuilt or retagged.
5. Retain `release-qualification-<run>-<attempt>`. `qualification.json` is written
   only after actual collection, rollback, private runtime cleanup and complete
   proof verification. Failure evidence may be uploaded without this record.
   Promotion also requires the entire qualification workflow to finish
   successfully, including artifact upload. A record from a later-failed run
   cannot authorize release.
6. Have the release lead and independent Instrumentation reviewer check
   the logs, rollback, exceptions and evidence. Record a decision. Stop
   before tagging. Follow [release instructions](releasing.md) only after a
   separate publication decision.

GitHub evidence acquisition is read-only. The collector does not publish,
dispatch another workflow, target production containers, mount a Docker socket
into the helper, expose host ports, or modify stable registry tags. It creates
private IDs, an internal network and fixture-only config/ACF files under a new
mode-0700 evidence directory. Every Docker mutation rechecks its owned ID/label.
Container/network/helper-image cleanup verifies literal scope owner labels.
Buildx supports an environment owner marker rather than a driver label: its
private instance, exact node name/driver/options and daemon marker are checked
before removing its own builder and state volume without `--keep-state`.
Planned exact identities are journaled before create/build calls, and fsynced
atomic journal replacement preserves the prior readable plan if a post-create
update is interrupted. Lost CLI returns are reconciled only against these
planned names and validated owner identities; collisions remain untouched.
Collector stop errors still attempt private-scope cleanup and retain diagnostics
without masking the original error on host Python 3.9. The workflow's always
cleanup step provides another bounded attempt. A successfully closed scope is
left byte-identical so its already-hashed evidence remains valid.

The IOC is limited to one CPU/512 MiB, Redis to half a CPU/128 MiB with a 64 MiB
no-eviction data limit, and the helper to two CPUs/2 GiB. Runtime roots are read
only, capabilities are dropped, and processes use the runner's non-root UID.

## Coverage and proof boundary

Each required native matrix job uploads a log for its run, attempt and
matrix entry. Qualification verifies the workflow run, source SHA and
archive digest. It retains the extracted log in the evidence bundle.
The workflow token cannot download the job log directly.

| Gate | Evidence to retain | Acceptance and limits |
| --- | --- | --- |
| Final merged source | Commit, version, main ancestry, recursive source inventory, patch manifest, SBOM, provenance and registry manifest hashes | The independent code owner reviews the combined changes and dependency pins. |
| Native Linux amd64 | Same-commit build and CTest log with integrations OFF, shared and static Base checks, and the independent PVA reference peer | Linux arm64 remains informational. The macOS requirement applies only to historical evidence. |
| Full build and sanitizers | Linux amd64 ASan/UBSan log with integrations ON and passing RPC, recovery, ChannelFinder HTTP, source health, imaging and discovery tests | The [verifier](../scripts/qualification_contract.py) checks required test names against CMake and the native logs. Omitted required tests fail. |
| Redis, PVA and discovery | Candidate smoke and access logs, native Redis/PVA tests and actual RecCeiver with its ChannelFinder processor | The processor uses an in-memory test client. Production ChannelFinder remains outside this check. |
| Startup | [Per-client results](../scripts/rc_burst.py) for 60 trials with fresh IOC, Redis and helper containers | Measure each arrival from publication. The verifier checks both samples, listener backlog 32 and zero new drops or overflows. |
| Imaging | 600 Mono8 frames at 1920 × 1080, all 1,244,160,000 pixels, ordered unique IDs, acquisition timestamps and every send time | Require nominal 10 Hz, zero gaps or duplicates and a 90-second total bound. |
| Capacity | Scalar at 1 and 10 kHz, 4,096-element arrays at 100 and 2,500 Hz, 16 clients at 100, 1,000 and 5,000 Hz, imaging, reload and 250 ms backend delay | Retain actual rates, latency, loss, coalescing, queue and RSS data for all six axes. Report any loss at exploratory rates. |
| Continuous 24-hour run | Monotonic interval, 30-second CPU, RSS, readiness and data observations, 100 Hz scalar and 4,096-element array, hourly imaging and 16-client 1 kHz traffic, reload, delay and Redis outages | Reject observation gaps over 45 seconds, unexplained errors, stalled data, missing hourly work, unexpected restarts, out-of-memory events or changes to resource limits. |
| XRM capture recovery | [Pulse observations and capture logs](../scripts/rc_xrm_recovery.py) for both disconnect cases in the first and last hours | Use separate candidate IOC and capture containers. Verify the complete new pulse, unchanged endpoint, sequence and actual retry delays. |
| Stock rollback | Published v0.9.0 provenance, saved configuration and ACF, both configuration checks, image and binary identities, PVA data and denied administration PUT | Compare the baseline, candidate and restored service. Restore the saved bytes and recreate only the fixture IOC. |
| ICM gateway rollback | [Gateway evidence](../scripts/rc_gateway_rollback.py) from the custom image, candidate and restored image | Compare the catalog, aliases, permitted reads and denied PUT. While BASE is down, require new APP data. After restart, require new BASE data. |

### Consumer and installation checks

Keep native simulation results separate from the timed image tests.
The [consumer tests](../tests/rc_consumers_tests.cpp) exercise selected
Allison scanner and invasive BCM Pi routes. Check command bytes, repeated
requests, lost confirmation, alias rights and heartbeat loss and recovery.
For [queued commands](../tests/dispatch_denial_audit_tests.cpp), verify
revocation before dispatch and zero backend commands for the denied request.
Review the [operator checks](operations.md#exercise-both-consumer-profiles)
for independent read, write, RPC and administration permissions.

The [scale tests](../tests/rc_scale_profiles.py) use synthetic data.
`rc_scale_profiles` checks full catalogs offline. `rc_scale_e2e` checks
two updates per sampled route in each reader mode on one private Redis
server. These tests do not establish simultaneous full-load capacity.

| Profile | Offline catalog | Loopback traffic |
| --- | --- | --- |
| NAT MCH | 9,234 PVs on four logical backends | First and last PV per backend, eight total |
| Linac BPM | 3,452 synthetic PVs on 52 logical backends | 104 PVs in four groups of 13 backends |
| ICM gateway | 37 local PVs, 2,699 mappings and seven aliases | Verify the full discovery catalog. Read all local PVs, seven forwarded names and their aliases. |
| XRM waveform IOC | 229 independent waveforms | Check 16,383 int16 values per waveform with valid and invalid acquisition time. |

Run [`keyspace_notification_recovery`](../tests/keyspace_notification_recovery.cpp)
with a private Redis server. Interrupt notifications while data changes. Require fallback to
blocking reads, continued delivery from retained stream IDs and recovery
when notifications resume. Initial subscription counts alone cannot prove
fallback.

For the installation review, run the [offline checker](../scripts/rc_fleet.py)
with a private manifest of sanitized original and proposed files.
Use `matched` for verified inputs, `template` for substitutes and
`unavailable` for missing files. Mark custom builds separately.

```sh
python3 scripts/rc_fleet.py --ioc ./build/redis-pvxs-ioc fleet.json
```

Classify each installation as compatible, requiring migration, custom or
unverified. A nonzero exit requires review. A passing static comparison
covers only the supplied files.
Verify aliases, reflected methods, data and permissions separately.
Keep site inputs and results in restricted storage. Record coverage gaps
and the effect on support in
[#144](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144).
An unexplained change to a supported interface blocks RC1.

### Workload and timing limits

The checked-in [qualification policy](qualification-policy.json) sets the
RC1 workload and limits. It allows
0.1% average cadence variation (9.99–10.01 Hz) measured across all 599 producer
steady-clock intervals, with the existing 90-second total bound. It records
every send time, interval and maximum scheduling lateness; there is no invented
100 ms maximum-lateness acceptance requirement. The roadmap's nominal 10 fps
requirement did not specify this tolerance. Approval of this release PR accepts
the choice explicitly. The 64 MiB final RSS-growth limit is likewise a release
acceptance choice; the full trace/peaks remain available for review.

Active sources retain the IOC's default 1000 ms inspection policy. The collector
does not disable inspection or change payload semantics to ease qualification.
Completed image/capacity routes are removed by real observed config reloads,
and only their owned Redis keys are deleted, so idle multi-megabyte snapshots do
not accumulate for 24 hours. Imaging and independent multi-consumer traffic recur
in every hourly interval alongside the continuous scalar/array workload. Review
this duty cycle and fixture against the intended production portfolio before
main merge; passing it would not prove a continuous 24-hour 1080p deployment.

Fault exemptions cover only the precisely timed owned Redis delay/outage
windows. Producer failures are cumulative and must not increase in healthy
intervals; PVA content must continue progressing. Each failed or ambiguous
producer request retains its start/end monotonic times, attempt number and
success/failure counters. A failed request is attributable only if its bounded
interval (at most four seconds, with one-second socket timeouts) intersects the
actual recorded pause operation. This permits a request already in flight when
the fault begins, but never excuses a later failure elsewhere in the same
30-second observation interval. Scheduling gaps above the fixture's two-second
source-freshness window and requests exceeding their bound fail independently;
catch-up traffic cannot hide those gaps. Event-boundary producer snapshots must
match the precise failure ledger. The verifier checks observed PVA progression
and source counters in the healthy subsegments before and after each fault.
The collector records actual
invalid readiness/retained last-good data during the outage and fresh valid
content after recovery. A reload must publish the observed next generation and
different config bytes while continuous sources stay valid. No percentage of
unexplained failures or stalls is accepted.

The continuous producer keeps its atomic progress snapshot and bounded failure
ledger in the helper's existing 16 MiB `/tmp` tmpfs. Host evidence-disk latency
therefore cannot block the 100 Hz source loop. Observations and fault boundaries
read the original producer timestamps through the owned helper; after stopping
the producer, both files are retained in the evidence bundle before helper
cleanup, on success and failure. The two-second scheduling, three-second
progress freshness, four-second request and 45-second observation bounds are
unchanged. Real producer stalls stop collection immediately, and the initial
capacity sweep is verified before collecting the rest of the day.

Capacity monitors distinguish sample publications from metadata-only PVA
notifications using the payload and acquisition-timestamp delta marks. A
description-only reload retains the current sample and reports its notification
as `metadata_only_updates`. A repeated update with sample marks still counts as
a duplicate and fails the lossless acceptance requirement.

The hourly fan-out gate checks measured `produced_hz`, not only the requested
1000 Hz label. The release acceptance interval is 999–1002 Hz. Its small
asymmetry includes the existing capacity client's sample-count/span convention
(10000 samples span 9999 scheduled intervals). Slower exploratory capacity
points remain in the curve but cannot replace this representative hourly load.
The 30-second PVA observations establish progress at that observation resolution;
they are not a claim that every scalar/array monitor update was delivered or
that sub-observation transients cannot occur. Exact delivery is separately
checked by the imaging and hourly fan-out clients.

No manual boolean attestation closes any gate. This procedure automates the bounded
private actions needed for this fixture. Existing manual production cutover and
rollback procedures remain separate operational tasks. Operator judgment still
matters when reviewing the retained traces and whether this profile represents
the planned deployment, but operator-typed checks cannot manufacture the
qualification record.

## Bundle and promotion validation

`qualification.json` binds every regular file by SHA-256, including `proof.json`,
the exact source policy, candidate attestations, authenticated run/job metadata,
raw CI logs, workload commands/reports/timings, observation journal, controlled
events, saved/restored config/ACF and rollback runtime evidence. The verifier
derives all required checks from these files. Missing, extra, changed, stale,
partial or mismatched evidence fails before writing or using a successful record.
It cross-checks measured UTC/monotonic duration with the eventual successful
GitHub run's authenticated elapsed interval. The same-run collector is trusted
reviewed code; file hashes are integrity checks, not independent attestations.

Before collection starts, the workflow authenticates and seals the exact GitHub
responses needed to validate its source, candidate, CI and published v0.9.0
rollback evidence. `proof.json` binds that closed endpoint set, its SHA-256,
source revision, run attempt and capture time. Post-soak verification has no
network fallback: a missing, extra, changed or stale response fails. This keeps
the mandatory 24-hour soak independent of the self-hosted job's 24-hour
[`GITHUB_TOKEN` refresh limit](https://docs.github.com/en/actions/concepts/security/github_token).
Release promotion separately reauthenticates the completed qualification run and
all external evidence live with a fresh token. Final artifact upload remains a
required fail-closed workflow step; an upload failure cannot authorize promotion.

Downloads are size-limited and extracted only after preflighting all member
names, duplicate paths, link/type collisions and expanded sizes. Absolute paths,
traversal, backslashes, symlinks, non-regular entries, duplicate JSON keys and
non-finite metrics are rejected. Bounds are 1024 files, 32 MiB per evidence file
and 128 MiB total. The runner retains compact reports, not image pixel payloads
or continuous console output. Registry credentials are in a separate private
Docker-config directory and are excluded from evidence.

Preparation validation consists of the deterministic positive/negative proof
fixtures (`python3 -m unittest discover -s tests -p '*_tools_test.py'`), the short
independent `qualification_probe_e2e` CTest, and the short private Redis-helper
check (`python3 tests/qualification_traffic_e2e.py --redis-server PATH`). The latter
owns a new ephemeral loopback Redis process, briefly pauses that process to
check actual bounded request attribution, and restores/stops it. These helper
checks do not start candidate qualification or create a passing release record.

The 0.9.0 record retains its original 0.8.2 rollback and historical macOS
checks. A later stable release requires a new approved policy and fresh
evidence for its own exact version and digest.
