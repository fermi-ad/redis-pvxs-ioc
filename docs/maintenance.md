# Support and maintenance

This is the proposed 1.0 contract for
[release scope #144](https://github.com/fermi-ad/redis-pvxs-ioc/issues/144)
and [maintenance #155](https://github.com/fermi-ad/redis-pvxs-ioc/issues/155).
Record the independent review in #144 before qualification.
Use the [latest stable release](https://github.com/fermi-ad/redis-pvxs-ioc/releases/latest)
for deployment. A source checkout or candidate image does not establish
release qualification.

## Support matrix

| Component | 1.0 target and limits |
| --- | --- |
| IOC image | Linux amd64. The [Dockerfile](../Dockerfile) pins Ubuntu 26.04 by digest. The [package archive](../packaging/ubuntu.sources) uses the 2026-09-28 snapshot. |
| Native builds | Linux amd64 with C++17 and CMake 3.20 or later. The [native workflow](../.github/workflows/native.yml) uses Ubuntu 24.04. Linux arm64 results are informational. Darwin has no forward qualification commitment. |
| EPICS Base | Official R7.0.10 is the minimum and the only selected pin. The IOC uses public `libCom` access security APIs. |
| PVXS | Official 1.5.4 plus the [project gateway patch](../patches/pvxs/README.md) and its pinned libevent. All IOC builds require matching patched headers and library. |
| RedisAdapter and yaml-cpp | Use the [exact source revisions](submodule-remotes.md), including hiredis and redis-plus-plus. No compatibility range is implied for replacement libraries. |
| Redis server | Standalone Redis over TCP. The [image checks](../.github/workflows/ci-image.yml) select Redis 7.4.2. Redis Cluster is unsupported. Check [inspection permissions](source-health.md) and retention on each backend. |
| Integrations | The full image includes gRPC reflection and the ChannelFinder tool. [Minimal builds](building-from-source.md) can disable either integration. Exact library versions are in the image package inventories. |
| Applications | The Allison scanner and invasive BCM Pi profiles cover selected Redis and PVA interfaces in simulation. The Pi hardware bridge, device control logic and site policy remain application responsibilities. |

The [pinned source inventory](submodule-remotes.md) and
[third-party notices](../THIRD_PARTY_NOTICES.md) identify the build inputs.
Qualification applies only to the tested commit and digest. Treat a custom
image, a different dependency build or another architecture as unverified.

## Compatibility and upgrades

- Keep the [schema 1 compatibility window](configuration.md#schema-compatibility)
  separate from product SemVer. Within 1.x, preserve documented interfaces
  in patch releases. Introduce compatible features in minor releases.
  Announce deprecations, replacements and migration tests before removal in
  a future major release. Record changes in the [changelog](../CHANGELOG.md).
- Preserve the RedisAdapter v1.0 key form `{base_key}:key`, including braces,
  the binary `_` field, element width, byte order and exact stream ID.
  The legacy explicit ID encodes Unix milliseconds and nanoseconds within
  that millisecond. A Redis-generated sequence number cannot establish
  sub-millisecond acquisition time.
- Keep blocking reads as the default. The optional
  [keyspace reader](configuration.md#redis-backends) uses the same data.
  Check fallback after loss of notifications. Entries trimmed before
  recovery cannot be reconstructed.
- Keep stream order separate from [acquisition time](configuration.md#source-time-policy).
  Read-only numeric arrays can opt into explicit Unix nanoseconds or
  unavailable time. Preserve invalid time indications. Use the separate
  [image envelope](ntndarray.md) for NTNDArray. Native gateway channels
  forward upstream timestamps.
- Access control is opt-in. For public control profiles, start with a
  [deny-by-default ACF](access-control.md) and check each exported name.
  ACF authorization gives no transport encryption guarantee.

Use the [upgrade and rollback procedure](operations.md#upgrade-and-rollback)
for each profile. Apply the [security policy](../SECURITY.md) to the latest
stable version. No routine backport service applies to earlier releases.
For a dependency fix, review the new pin or package snapshot, regenerate
the inventories and repeat validation and qualification. Preserve the
previous release and its evidence.

## Artifacts and recovery

Use a published version and immutable digest from
[GitHub Releases](https://github.com/fermi-ad/redis-pvxs-ioc/releases).
The registry path is `adregistry.fnal.gov/instrumentation/redis-pvxs-ioc`.
The release tag identifies source. Clone recursively for the pinned
submodules. The registry holds the runtime image and attestations.
The release evidence archive carries the candidate and qualification
records. Do not deploy an intermediate `candidate-*` tag.

The release lead owns evidence retention. The candidate and qualification
workflows request 90 days of artifact retention. Before expiry, verify
the release assets against the retained run artifacts. Preserve the original
logs and failure evidence for a deferred release in project-controlled storage.
Keep credentials and unsanitized site inputs out of release assets.

The operator keeps the previous image, configuration, ACF, manifest and
secret references available for recovery. Confirm access to the exact
digest before cutover. Upstream source, registry and package availability
can change. A checksum alone cannot restore missing bytes.
Track build input retention in
[#141](https://github.com/fermi-ad/redis-pvxs-ioc/issues/141).
If required inputs or evidence are unavailable, hold the release and
record the gap. Never substitute a new build under an existing tag.

## Maintainer handoff

Record primary and backup assignments, coverage dates and open decisions
in #144. The following roles describe responsibilities. They do not assign
individuals or grant site access.

| Role | Required access and handoff |
| --- | --- |
| IOC maintainers | Source, issues, pull requests and CI results. Maintain the Base access adapter and [PVXS patch](../patches/pvxs/README.md#maintain-or-retire-the-patch). Review upstream changes and retest before porting or retiring either change. |
| Release lead and release engineer | Trusted workflow dispatch, run artifacts, release/tag permissions and an available `adlinux3` runner. Verify registry access through workflow credentials. Follow [release preparation and promotion](releasing.md). |
| Qualification lead | Isolated runner, immutable candidate and rollback images, sanitized profiles and evidence storage. Retain [qualification](qualification.md) results including failures and rollback observations. |
| Independent [Instrumentation code owner](../.github/CODEOWNERS) | Protected-branch review and read access to all evidence. Check the combined change, source identity, patch, measurements and rollback before approval. |
| Security maintainer | Private advisory access. Coordinate assessment, fixes and disclosure through [private reporting](../SECURITY.md). |
| Deployment operator | Approved deployment access, saved inputs, secret references and recovery controls. Verify permitted and denied operations with the application owner. |

At handoff, transfer the issue and review links, source commit, image digest,
run IDs and attempts, inventory, SBOM, provenance, evidence location and
rollback record. Include unresolved risks and the next decision.
Have the incoming maintainer retrieve the evidence and rehearse recovery
in isolation. Transfer access through the responsible service. Never copy
credentials into the handoff record.
