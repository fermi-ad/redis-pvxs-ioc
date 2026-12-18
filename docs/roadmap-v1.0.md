# Readiness for 1.0.0-rc.1

The [scope decision](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144) sets
the target for the first release candidate. The gate ends at **ready to tag**.
Preparing this source tree does not establish that the image passed qualification.
Creating a release tag, publishing the release and deploying it are separate steps.

## Required scope

- Qualify Linux amd64. Treat Linux arm64 results as informational. The Pi
  hardware bridge stays in its application repository.
- Use official EPICS Base and PVXS source revisions. Keep the [XRM extension](../patches/pvxs/README.md)
  in a reviewed patch with verifiable input and output hashes. The exception
  applies only to the PVXS gateway API.
- Preserve [schema compatibility](configuration.md#schema-compatibility), Redis
  payloads, timestamp semantics, readback confirmation, alarms, access security
  and the public PV names of supported configurations.
- Qualify the current sixteen-channel ES profile, gateway operations and aliases,
  both Redis reader modes, scalar and array traffic, imaging and discovery.
  Exercise the Allison and Pi interfaces with simulated devices.
- Require the [24-hour test and four deadlines](qualification.md), tested
  recovery to both baselines and independent review of retained evidence.

Additional XRM layouts, waveform statistics, large waveform defaults, Redis
definitions, transport changes, new command IDs and general normative-type
expansion require separate scope decisions. The
[0.9 roadmap](roadmap-v0.9.md) records earlier proposals.

## Review and integration

1. Synchronize main into `dev/v1.0.0` through a reviewed pull request. Preserve
   commit ancestry. Do not force-push the shared branch.
2. Review focused changes and resolve conflicts on the integration branch.
   Demonstrate an allowed gateway read and a denied write using the official
   dependency pins. Verify clean builds with both default and optional features.
3. Review the [open fault reports](#open-fault-reports) and the
   [profile evidence](qualification.md#consumer-and-installation-checks).
   Record each release decision in
   [#144](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144).
4. Obtain independent Instrumentation code-owner approval of the combined
   [integration PR](https://github.com/fermi-ad/redis-pvxs-ioc/pull/147).
   Require Linux minimal, sanitizer and image checks. Merge to main with a
   merge commit. Confirm the exact revision before starting release workflows.
5. Follow [candidate preparation](releasing.md) and
   [qualification](qualification.md). Retain the same image digest throughout.
   Verify rollback, artifact availability and
   [maintainer handoff](maintenance.md).

## Open fault reports

Two Linux amd64 development runs provide partial evidence. The runtime
Docker build at `a29dcec` passed 60 of 60 CTests. The earlier ASan/UBSan
build at `2c5f013` passed 59 of 59. The sanitizer result covers only that
earlier revision. Neither run qualifies the final candidate.

| Report | Development coverage | Remaining risk |
| --- | --- | --- |
| [#4, transient alias reads](https://github.com/fermi-ad/redis-pvxs-ioc/issues/4) | [Resource reloads](../tests/reload_resources_e2e.py) check a retained alias and a pending PUT across three changes. The original Linux test passed 30 additional repetitions on `a29dcec`. [Transaction tests](../tests/transaction_tests.cpp) check failed policy activation and a canonical monitor across alias replacement. | A follow-up test read the retained alias without retries during five unrelated alias changes per run. All ten runs passed against the same Linux binary. Sampling can miss a shorter interruption. |
| [#24, allocator failure](https://github.com/fermi-ad/redis-pvxs-ioc/issues/24) | Separate tests exercise [repeated commands](../tests/rc_consumers_tests.cpp), [reconnection](../tests/source_health_pva_tests.cpp) and [timestamp changes](../tests/runtime_tests.cpp). | These tests do not reproduce the reported allocator failure or establish its cause. Review the combined workload and sanitizer output on the final source. |

Keep both reports open. Hold the readiness decision until the release
lead and independent reviewer record a disposition for each in
[#144](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144).
Include the revision, workload, results, reproduction limits and reason
for blocking or proceeding. A reproducible failure on a supported path
blocks RC1. Passing the listed tests does not establish a fix.

## Readiness decision

The release lead and independent reviewer must identify the same merge commit,
dependency revisions, XRM patch, image digest, workflow runs and evidence.
A missed deadline, incomplete evidence or unresolved blocker prevents tagging.
If the candidate changes, repeat qualification. Keep the previous release and
production installations unchanged.
