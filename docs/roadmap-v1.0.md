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
3. Record the effect of outstanding investigations on the candidate in
   [#144](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144).
   For [#4](https://github.com/fermi-ad/redis-pvxs-ioc/issues/4), retain alias
   reads through repeated reloads. For
   [#24](https://github.com/fermi-ad/redis-pvxs-ioc/issues/24), inspect sanitizer
   results under repeated writes, reconnects and timestamp changes. Report
   reproduction limits. Passing unrelated tests cannot close either report.
4. Obtain independent Instrumentation code-owner approval of the combined
   [integration PR](https://github.com/fermi-ad/redis-pvxs-ioc/pull/147).
   Require Linux minimal, sanitizer and image checks. Merge to main with a
   merge commit. Confirm the exact revision before starting release workflows.
5. Follow [candidate preparation](releasing.md) and
   [qualification](qualification.md). Retain the same image digest throughout.
   Verify rollback, artifact availability and
   [maintainer handoff](maintenance.md).

## Readiness decision

The release lead and independent reviewer must identify the same merge commit,
dependency revisions, XRM patch, image digest, workflow runs and evidence.
A missed deadline, incomplete evidence or unresolved blocker prevents tagging.
If the candidate changes, repeat qualification. Keep the previous release and
production installations unchanged.
