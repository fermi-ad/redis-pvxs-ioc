# Native XRM gateway extensions for PVXS

The IOC uses [official PVXS 1.5.4](https://github.com/epics-base/pvxs/tree/1.5.4).
The project maintains the extension in this directory.
[The manifest](manifest.json) records the upstream commit, patch SHA-256
and input and output hashes for 26 files. A null input hash identifies
one of the six new files.

## Apply and verify

From the IOC root, run these commands before building PVXS.

```sh
python3 scripts/apply-pvxs-patches.py third_party/pvxs
python3 scripts/apply-pvxs-patches.py --check third_party/pvxs
python3 tests/pvxs_patch_tests.py --source third_party/pvxs
```

The script checks the checkout revision when Git metadata is available.
Docker copies the sources without Git metadata. In both environments, the
script checks each target against the manifest. It can restore a Docker
overlay that contains both original and patched files. It leaves build
products in place. The `--check` option requires all patched files and
reconstructs the original files in a temporary directory.

Build the headers and library together. The public header defines
`PVXS_XRM_PROXY_API == 1`. The linked library must also return `1` from
`pvxs::xrmProxyApiVersion()`. The extension changes C++ class layouts.
Rebuild dependent programs whenever you change the patch or the PVXS pin.

## Gateway behavior

The extension adds manual native PROCESS, PUT_GET and ARRAY operations through
`ProxyBuilder` and `ProxySetupOp`. It supports GET_FIELD subfields, manual RPC
execution, execution admission callbacks and native status. Existing APIs
remain available.

`beforeSend` runs on the client connection worker after payload preparation and
before execution serialization. It must not block or perform logging. Throwing
rejects that execution before PVXS queues the request. After the callback
succeeds, a cancellation, timeout, disconnection or policy change cannot
establish whether a device acted. PVXS does not replay guarded executions.
The protocol supplies no durable identity for a separate client retry.

Cross-loop handlers use `Subscription::pauseAsync()` and
`ChannelControl::closeAsync()`. Explicit client cancellation remains synchronous.
If cancellation must not wait for the client loop, create handles with
`syncCancel(false)` and release them. Queue channel closure after the reply
or error to preserve their order on the server loop.

PVXS 1.5.4 dispatches GET, PUT and GET_FIELD setup replies asynchronously.
The extension also queues PROCESS, PUT_GET and ARRAY setup replies.
It keeps the prototype and status alive until the server handles the reply.
Each execution has its own cancellation handler. A late reply from a canceled
execution cannot complete a later request with the same operation ID.

Ordinary monitor value messages contain no PVA Status field. Setup status is
available through initialization callbacks. `Finished` or `RemoteError` carries
the final status. Value events preserve overrun field indexes and can retain
a local reservation lease while queued. PVXS never serializes that lease.

## Run the loopback tests

The bundled regressions `testproxyclient` and `testproxyserver` exercise these
interfaces over isolated loopback connections. They are added to the normal
PVXS test targets by the patch.

The isolated tests need only libCom from EPICS Base. After building the PVXS
`configure.install`, `setup.install` and `src.install` targets, run the tests.

```sh
make -C third_party/pvxs/test/proxy -j4
make -C third_party/pvxs/test/proxy PROVE_FAILURE=false runtests
```

Use `PROVE_FAILURE=false` to return an error if a test fails. The default
EPICS Base rules record failures for a summary at the top level. A test
run in this subdirectory skips that summary.

This directory uses the same test sources as the normal test targets and links
the configured libevent dependencies through PVXS's existing build rules. It
does not build IOC support or require `dbCore` or `dbRecStd`. The commands apply
unchanged on native hosts and in Linux containers.

## Maintain or retire the patch

The IOC maintainers own this patch. Send changes to the
[Instrumentation code owners](../../.github/CODEOWNERS) for independent review.

1. Compare the new upstream tag with the current pin in a separate checkout.
   Review callback lifetime, cancellation, monitor delivery and setup ordering.
   Retain upstream fixes, including the Linux listener backlog of 32 in 1.5.4.
2. Port only the changes that upstream still lacks. Keep the regression tests.
3. Generate a unified diff in sorted path order with three context lines.
   For each target, hash the original and final bytes with SHA-256.
   Record these hashes and the patch hash in the manifest.
4. Update the submodule pin and the revision check in
   `scripts/apply-pvxs-patches.py` in the same change.
5. Verify a clean checkout and a Docker overlay. Run the loopback tests,
   the native reference peer tests and the IOC gateway access tests.
6. If upstream provides all required behavior, verify it with the same tests.
   Retire the patch, API checks and build steps together. Update the release
   inventory and third-party notices.
