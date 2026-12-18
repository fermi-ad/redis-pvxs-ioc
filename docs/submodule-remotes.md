# Published submodule remotes

The [top-level remotes](../.gitmodules) use public HTTPS. The parent Git
tree pins each source revision. Check the exact commits before applying any
local patch. A tag name or a branch tip alone cannot identify the build.

## Required sources

| Path under `third_party/` | Official repository | Pinned commit |
| --- | --- | --- |
| `epics-base` | [EPICS Base R7.0.10](https://github.com/epics-base/epics-base.git) | `bf11a0c31c919ba85ba2e23b72bcf0b5f9f62e77` |
| `pvxs` | [PVXS 1.5.4](https://github.com/epics-base/pvxs.git) | `0512b148cd3537308eb83f87cdd2e8408eb48004` |
| `redis-adapter` | [RedisAdapter](https://github.com/fermi-ad/redis-adapter.git) | `a6cb863c34831092ea0dd880f099a60e0df79de1` |
| `yaml-cpp` | [yaml-cpp](https://github.com/jbeder/yaml-cpp.git) | `4861d049534ed6f2c51c45b01d7c2926022e5f3f` |

The following nested inputs supply linked libraries or the independent PVA
reference peer. Keep the complete recursive inventory, including CI and test
dependencies, with the [release evidence](releasing.md).

| Nested path under `third_party/` | Repository | Pinned commit |
| --- | --- | --- |
| `pvxs/bundle/libevent` | [libevent](https://github.com/libevent/libevent) | `df3ecad3a040fd6d4fad4287defe113395de6fd7` |
| `redis-adapter/hiredis` | [hiredis](https://github.com/redis/hiredis) | `616f2286ba5503f74ae96e720623fa11dbc690af` |
| `redis-adapter/redis-plus-plus` | [redis-plus-plus](https://github.com/sewenew/redis-plus-plus) | `a63ac43bf192772910b52e27cd2b42a6098a0071` |
| `epics-base/modules/pvData` | [pvDataCPP](https://github.com/epics-base/pvDataCPP) | `e069c699e9658f0764b3bbdd404ba9ae00aa56c5` |
| `epics-base/modules/pvAccess` | [pvAccessCPP](https://github.com/epics-base/pvAccessCPP) | `b14e327ac8e06c3560975a4c3a3ca9571143f89d` |
| `epics-base/modules/pvDatabase` | [pvDatabaseCPP](https://github.com/epics-base/pvDatabaseCPP) | `8cf550ff57ab8b573a95af2e9602643b8af98110` |

## Project changes and acceptance

EPICS Base is unmodified. The IOC maintains the
[host access group resolver](access-control.md#host-access-groups) outside
Base. Use the public access API on R7.0.10. If upstream supplies a supported
refresh interface, prefer it after feature detection and equivalent tests
for DNS failure, rights changes, policy reload and shutdown.
Keep the adapter for supported pins without that interface.

PVXS 1.5.4 includes the Linux listener backlog change. The separate
[project patch](../patches/pvxs/README.md) supplies the native XRM gateway.
The [manifest](../patches/pvxs/manifest.json) binds its SHA-256 and all
target hashes to the upstream revision. The IOC maintainers review, port
and retire this patch with independent Instrumentation review.

For [dependency acceptance](https://github.com/fermi-ad/redis-pvxs-ioc/issues/138),
require [startup evidence](https://github.com/fermi-ad/redis-pvxs-ioc/issues/122)
from the exact Linux amd64 candidate. At 16, 32 and 64 independent client
contexts, every monitor must get its initial value within 5 seconds after
the first publication. Run 20 fresh trials per count. Check the next value
and zero new listener drops or overflows.

## Update checklist

1. In a fresh, anonymous [recursive clone](building-from-source.md#clone-the-complete-source-tree),
   compare `git submodule status --recursive` with the pinned revisions.
   Investigate missing, changed or conflicted entries before building.
2. Inspect each submodule origin. Check official Base and PVXS URLs in
   `.gitmodules`, the clean checkout and the source inventory.
3. Update the pins, patch and verification checks together. Check
   [third-party notices](../THIRD_PARTY_NOTICES.md) against the new tree.
4. Follow the [native and image build steps](building-from-source.md).
   Verify shared and static Base access consumers and the independent
   PVA reference peer. Run sanitizer, access and gateway tests.
5. Review the recursive inventory, patch manifest, package inventories,
   SBOM and provenance for the immutable image. Repeat [qualification](qualification.md)
   after a dependency change. Keep historical release records intact.
