# Third-Party Notices

Project-authored `redis-pvxs-ioc` code is distributed under the BSD 3-Clause
License in [`LICENSE`](LICENSE). Third-party components retain their own copyright
and license terms. The referenced license files are authoritative.
See the [source inventory](docs/submodule-remotes.md) for exact revisions.

## Git submodules

| Component | Source | License notice in this checkout |
| --- | --- | --- |
| EPICS Base R7.0.10 | <https://github.com/epics-base/epics-base> | `third_party/epics-base/LICENSE` |
| PVXS 1.5.4 with the project gateway patch | <https://github.com/epics-base/pvxs> | `third_party/pvxs/LICENSE` and `third_party/pvxs/COPYRIGHT` |
| redis-adapter and its bundled dependencies | <https://github.com/fermi-ad/redis-adapter> | `third_party/redis-adapter/LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md` in the same directory |
| yaml-cpp | <https://github.com/jbeder/yaml-cpp> | `third_party/yaml-cpp/LICENSE` |
| libevent (bundled by PVXS) | <https://github.com/libevent/libevent> | `third_party/pvxs/bundle/libevent/LICENSE` |
| hiredis (bundled by redis-adapter) | <https://github.com/redis/hiredis> | `third_party/redis-adapter/hiredis/COPYING` and the notice in `third_party/redis-adapter/hiredis/ffc.h` |
| redis-plus-plus (bundled by redis-adapter) | <https://github.com/sewenew/redis-plus-plus> | `third_party/redis-adapter/redis-plus-plus/LICENSE` |

The [PVXS patch](patches/pvxs/README.md) retains the PVXS license.
Its [manifest](patches/pvxs/manifest.json) records the official source
revision, patch checksum and source hashes before and after modification.
The image includes a copy at
`/usr/share/doc/redis-pvxs-ioc/pvxs-manifest.json`.

The runtime image carries source-tree license, copying, copyright, and notice
files under `/usr/share/doc/redis-pvxs-ioc/third-party/`, preserving their
repository-relative paths. This includes nested source dependencies and their
test and build dependencies. Only a subset of these components link into
the runtime executable.

The runtime container also includes packages supplied by Ubuntu, including
gRPC, Protocol Buffers, libcurl, readline, and their runtime dependencies.
Their notices remain under `/usr/share/doc/<package>/copyright`. The exact
builder and runtime package versions are recorded in `builder-packages.tsv`
and `runtime-packages.tsv` under `/usr/share/doc/redis-pvxs-ioc/`. The base image
digest is pinned in `Dockerfile`. The Ubuntu package archive snapshot is
pinned in `packaging/ubuntu.sources`.

Native discovery implements the RecCaster wire protocol and does not compile
RecCaster or conventional IOC support-module sources. The protocol references
are upstream `ChannelFinder/reccaster` and `ChannelFinder/recsync`.

The optional discovery acceptance tests download pinned RecCeiver and pyCFClient
sources. Their upstream license notices remain with those test dependencies.
The historical RecCaster notice remains in `licenses/RecCaster-LICENSE` for
historical source distributions.

## fast_float in hiredis

The bundled hiredis source includes the C port in `ffc.h` under the MIT option.

```text
MIT License

Copyright (c) 2021 The fast_float authors

Permission is hereby granted, free of charge, to any
person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the
Software without restriction, including without
limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software
is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice
shall be included in all copies or substantial portions
of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF
ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED
TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT
SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR
IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
```
