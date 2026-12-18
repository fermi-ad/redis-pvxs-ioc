# Building from Source

Use the published stable image for deployment. Build from source for
development and debugging. Linux amd64 is the required release platform.
Linux arm64 CI is informational. The macOS notes below are for developers.
See the [support matrix](maintenance.md#support-matrix).

## Clone the complete source tree

The project pins its build dependencies as Git submodules. Use a recursive
clone from the public HTTPS remotes.

```sh
git clone --recurse-submodules \
  https://github.com/fermi-ad/redis-pvxs-ioc.git
cd redis-pvxs-ioc
```

For an existing checkout, save any local submodule edits first.

```sh
git submodule sync --recursive
git submodule update --init --recursive
git submodule status --recursive
```

Check the [dependency revisions](submodule-remotes.md) before building.
Use a clean, separate checkout for release inventory. Applying the patch
for native development modifies the PVXS working tree.

## Prerequisites

Install the following tools and libraries for the full build.

- CMake 3.20 or newer and a C++17 compiler
- GNU Make, Perl, Python 3, Git and pkg-config
- libcurl and readline development files
- gRPC C++ and Protocol Buffers development libraries
- `protoc` and the gRPC C++ code-generation plugin

The default test build also requires `redis-server`. CTest starts
an isolated loopback Redis fixture and removes it when the runtime test exits.
Use `-DREDIS_PVXS_IOC_BUILD_TESTS=OFF` only for builds that will be tested separately.

On Ubuntu 24.04, install the development packages.

```sh
sudo apt-get update
sudo apt-get install \
  build-essential ca-certificates cmake git libcurl4-openssl-dev \
  libreadline-dev libgrpc++-dev libprotobuf-dev perl pkg-config \
  protobuf-compiler protobuf-compiler-grpc python3 redis-server
```

For macOS development, use Homebrew.

```sh
brew install cmake curl grpc protobuf readline pkg-config python redis
```

## Build the pinned EPICS dependencies

Use official EPICS Base R7.0.10 and PVXS 1.5.4. The IOC resolves
[host access groups](access-control.md#host-access-groups) and loads
the effective policy through the public Base `asInitMem()` API.
The Linux listener backlog correction is part of upstream PVXS.
The project patch supplies the native XRM gateway extensions.

Choose a parallel job count for the machine.

```sh
JOBS=${JOBS:-4}

python3 scripts/apply-pvxs-patches.py third_party/pvxs
python3 scripts/apply-pvxs-patches.py --check third_party/pvxs
python3 tests/pvxs_patch_tests.py --source third_party/pvxs
make -C third_party/epics-base configure.install src.install -j"$JOBS"
make -C third_party/epics-base/modules libcom.install -j"$JOBS"

printf 'EPICS_BASE=%s/third_party/epics-base\n' "$(pwd)" \
  > third_party/pvxs/configure/RELEASE.local
make -C third_party/pvxs/bundle libevent
make -C third_party/pvxs configure.install setup.install src.install \
  tools.install -j"$JOBS"
make -C third_party/pvxs/test/proxy -j"$JOBS"
make -C third_party/pvxs/test/proxy PROVE_FAILURE=false runtests
```

The main service links EPICS `libCom` and standalone PVXS. It does not require
an EPICS database, `pvxsIoc`, or `iocInit()`.

The [patch manifest](../patches/pvxs/manifest.json) binds the official
revision, patch checksum and input and output hashes. The preparation
script checks the checkout revision when Git metadata is present. It
checks each target file even after a Docker source overlay. The `--check`
step requires the complete patch. Rebuild PVXS and its consumers together
after each patch change. CMake checks the installed header and library
symbol. The `PROVE_FAILURE=false` setting makes a failed proxy test fail
the subdirectory build. See [patch maintenance](../patches/pvxs/README.md).

Let PVXS select its libevent libraries. Linking the monolithic `libevent` in
addition to PVXS's `event_core` and `event_pthreads` dependencies creates
duplicate event-threading state on macOS and can block PVA server startup.
Run the native client and server tests after changing the link libraries.

## Build and test the service

The full build enables both integrations.

```sh
JOBS=${JOBS:-4}
cmake -S . -B build
cmake --build build -j"$JOBS"
ctest --test-dir build --output-on-failure

./build/redis-pvxs-ioc --version
./build/redis-pvxs-ioc --check-config demo/config.yaml
```

For a minimal Redis/PVA build, omit the gRPC, Protobuf and curl packages.
Use a separate build directory.

```sh
cmake -S . -B build/minimal \
  -DREDIS_PVXS_IOC_ENABLE_GRPC=OFF \
  -DREDIS_PVXS_IOC_ENABLE_CHANNELFINDER=OFF
cmake --build build/minimal -j"${JOBS:-4}"
ctest --test-dir build/minimal --output-on-failure
```

The options are independent and default to `ON`. A build without gRPC
rejects `rpc_services` in `--check-config` and at startup. Disabling
ChannelFinder omits its publication tool and tests. Stored catalog
metadata remains compatible.

On Linux, CTest includes [shared and static Base access checks](../tests/base_access_link.sh).
The checks require both `libCom.so` and `libCom.a`. The IOC itself uses
shared Base and PVXS libraries.

For an independent protocol check, build the stock reference peer from
the modules pinned in Base. Use a fresh directory for each dependency set.

```sh
reference_dir="$(mktemp -d)"
python3 tests/build_pva_native_reference.py \
  --source-base third_party/epics-base --built-base third_party/epics-base \
  --build-dir "$reference_dir" --jobs 4
cmake -S . -B build \
  -DPVA_NATIVE_REFERENCE_EXECUTABLE="$reference_dir/pva_native_reference"
cmake --build build -j"$JOBS"
ctest --test-dir build -R pva_native_reference_e2e --output-on-failure
```

The reference peer is test-only. The container builder runs these checks before
assembling the runtime image and does not install the peer in that image.

On Homebrew installations where CMake cannot locate gRPC or Protobuf, provide
their package prefixes explicitly:

```sh
cmake -S . -B build \
  -DCMAKE_PREFIX_PATH="$(brew --prefix grpc);$(brew --prefix protobuf)"
```

After changing `VERSION`, rerun CMake to regenerate the embedded version header.

## Use existing EPICS Base and PVXS builds

The in-tree revisions are the reproducible default, but CMake can link an
already-built EPICS Base and PVXS tree. The two installations must use a
compatible compiler, target architecture, and shared-library ABI.
Use the selected Base revision and the same PVXS revision and patch.
An unpatched external `PVXS_ROOT` fails configuration. A successful link
alone does not verify the exact dependency revisions.

```sh
export EPICS_BASE=/opt/epics/base
export PVXS_ROOT=/opt/epics/pvxs

cmake -S . -B build \
  -DEPICS_BASE="$EPICS_BASE" \
  -DPVXS_ROOT="$PVXS_ROOT"
cmake --build build -j"$JOBS"
ctest --test-dir build --output-on-failure
```

`PVXS_ROOT` is the PVXS source/install tree layout used by its EPICS Make
build: it must contain `include/`, `lib/<EPICS_HOST_ARCH>/`, and, on Linux,
`bundle/usr/<EPICS_HOST_ARCH>/lib/libevent`. The redis-adapter and yaml-cpp
submodules are still built from this repository.

If the loader cannot find the native shared libraries, add the corresponding
architecture directories before running the binaries:

```sh
EPICS_HOST_ARCH="$(perl "$EPICS_BASE/lib/perl/EpicsHostArch.pl")"
export LD_LIBRARY_PATH="$EPICS_BASE/lib/$EPICS_HOST_ARCH:$PVXS_ROOT/lib/$EPICS_HOST_ARCH:$PVXS_ROOT/bundle/usr/$EPICS_HOST_ARCH/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

On macOS, set `DYLD_LIBRARY_PATH` to the same colon-separated directories
instead.

## Build the container locally

The multi-stage build compiles the pinned dependencies, service, tools
and tests in the Ubuntu environment used by image CI. For the smoke test,
install Docker Compose and `xxd` on the host.

```sh
docker build --platform linux/amd64 -t redis-pvxs-ioc:local .
docker run --rm redis-pvxs-ioc:local --version
docker run --rm redis-pvxs-ioc:local \
  --check-config /etc/redis-pvxs-ioc/config.yaml
REDIS_PVXS_IOC_IMAGE=redis-pvxs-ioc:local REDIS_PVXS_IOC_PULL_POLICY=never ./scripts/smoke-test.sh
```

`Dockerfile` fixes the Ubuntu base by digest, and
`packaging/ubuntu.sources` fixes the signed Ubuntu package archive for
both build and runtime stages. All source dependencies use the committed Git
submodule revisions. Rebuilds therefore do not silently pick newer system
packages. Compiler output can still differ between builds.

The minimal base has no CA bundle, so a checksum-pinned Ubuntu certificate
package supplies the initial HTTPS trust roots. APT then installs that package
normally. Only the fixed archive is configured, and index download errors fail
the build. The historical archive's freshness expiry is disabled. Signature,
package hash, and HTTPS certificate verification remain enabled.

Refresh the base digest and snapshot together in a reviewed change, then run
the full image and native validation before qualifying a replacement image.
Security updates require that explicit refresh and validation. Do not run
package upgrades inside a deployed IOC container.

The image retains exact build/runtime package inventories and source dependency
notices under `/usr/share/doc/redis-pvxs-ioc/`. The snapshot is selected using
Ubuntu's [APT snapshot configuration](https://ubuntu.com/server/docs/how-to/software/snapshot-service/).

Native RecCeiver discovery is part of the service and requires no additional
support-module checkout or build. See [Discovery](reccaster.md).
