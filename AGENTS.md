# redis-pvxs-ioc

`redis-pvxs-ioc` is a standalone EPICS PVAccess (PVA) server. Its YAML maps Redis
Streams to process variables (PVs). The IOC serves the latest producer value,
subscribes to subsequent updates, and supports hot reload for PV mappings.

## Use an existing Redis

You need Docker with Compose, access to the published image, and a standalone
Redis server the IOC container can reach.

### Prepare the IOC YAML

Use the producer's `redis-pvxs-ioc` YAML when it matches the selected image
release. Save it as `config/ioc.yaml` in your deployment directory. Check the
host, port, and `base_key` under `redis` or `redis_backends` and the keys in the
PV routes. `server.instance` names the `SYS:<instance>:*` diagnostics, and
`server.namespace` prefixes configured PV names.

If you have a stream and need to write the mapping, start with one read-only PV.
Replace the example host, key, type, and shape with the producer's settings. See
the [configuration reference](docs/configuration.md) for named backends,
metadata, and write routes.

```yaml
schema_version: 1
server:
  instance: beam-readback
  namespace: BEAM
redis:
  host: redis.example.org
  port: 6379
  base_key: beam
pvs:
  - name: device:readback
    type: float64
    shape: scalar
    read:
      key: device:readback
```

This serves `BEAM:device:readback` from the Redis key `{beam}:device:readback`.
The key uses literal braces around `base_key` followed by `:` and `read.key`.
From a host or container that can reach Redis, check the exact key with your
usual Redis authentication options if required.

```sh
redis-cli -h redis.example.org -p 6379 TYPE '{beam}:device:readback'
redis-cli -h redis.example.org -p 6379 XLEN '{beam}:device:readback'
```

Expect `stream` and a positive length after the producer has published. The
stream must use RedisAdapter's payload format. This example expects a binary
`float64` scalar in the `_` field. Match the configured type and shape to the
producer's encoding.

### Start the IOC

Copy the full image reference, including the version tag and digest, from the
[published release](https://github.com/fermi-ad/redis-pvxs-ioc/releases/latest)
that matches your YAML. Set it in your deployment directory's `.env` file as
`REDIS_PVXS_IOC_IMAGE=<published-image-reference>`.

Save this as `compose.yaml` in the same directory.

```yaml
services:
  ioc:
    image: ${REDIS_PVXS_IOC_IMAGE:?Set a published image reference}
    volumes:
      - ./config:/config:ro
    command: ["--config", "/config/ioc.yaml"]
```

Use a Redis address that resolves and is reachable from inside the IOC
container. For Redis on a separate Docker stack, attach the IOC to a shared
network and use the Redis service name there. Mount any referenced access
policy and credential files at the paths expected by the YAML. Make the files
readable and their parent directories traversable by the runtime user
(`10001:10001` in v0.9.0). See [container runtime and secret files](docs/container-runtime.md).

From the deployment directory, pull the image and run the offline configuration
check. Start the service after the check succeeds.

```sh
docker compose pull ioc &&
  docker compose run --rm --no-deps ioc --check-config /config/ioc.yaml &&
  docker compose up -d ioc
```

### Verify producer data over PVA

Query the IOC from inside its container. Substitute your instance name and
PV name when using the producer's YAML. Use the search address and port that
match your server settings if you customize them.

```sh
docker compose exec -T \
  -e EPICS_PVA_AUTO_ADDR_LIST=NO -e EPICS_PVA_ADDR_LIST=127.0.0.1 \
  ioc pvxget SYS:beam-readback:backend:health SYS:beam-readback:ready BEAM:device:readback
```

Expect `1/1 connected` for the single backend and `ready` to be true when all
required sources have valid data. Compare the served `value` and `timeStamp` to a
known producer sample. A PV can return its configured initial value while its
source is unready. Check `SYS:beam-readback:source:status` for missing or invalid
samples and `docker compose logs ioc` for startup errors. See the
[source health guide](docs/source-health.md) for the readiness criteria.

Follow the [PVAccess networking guide](docs/pva-networking.md) for a routable
deployment, then repeat the PVA checks from the intended client host.

## Run the local demo

From a checkout of this repository, run the bundled Redis and IOC together.
Follow the [demo guide](docs/demo.md) for additional checks.

```sh
docker compose pull
docker compose up -d
docker compose exec -T \
  -e EPICS_PVA_AUTO_ADDR_LIST=NO -e EPICS_PVA_ADDR_LIST=127.0.0.1 \
  ioc pvxget SYS:demo:backend:health DEMO:source:temperature
docker compose down
```

## Contribute

Clone with the pinned dependencies. In an existing checkout, run
`git submodule update --init --recursive` from the repository root.

```sh
git clone --recurse-submodules https://github.com/fermi-ad/redis-pvxs-ioc.git
cd redis-pvxs-ioc
```

Build the local image and test it with the repository's smoke test. The smoke
test also requires `xxd` on the Docker host.

```sh
docker build --platform linux/amd64 -t redis-pvxs-ioc:local .
REDIS_PVXS_IOC_IMAGE=redis-pvxs-ioc:local \
  REDIS_PVXS_IOC_PULL_POLICY=never ./scripts/smoke-test.sh
```

For native development, follow the [source build guide](docs/building-from-source.md)
to bootstrap the pinned dependencies, configure CMake, and run CTest. See the
[development guide](docs/development.md) for the normal edit and test loop.

- [`src/`](src/) and [`include/redis_pvxs_ioc/`](include/redis_pvxs_ioc/) contain
  the C++ service and its headers.
- [`demo/`](demo/) contains example YAML and policies. [`tests/`](tests/)
  contains unit and integration tests with isolated fixtures.

Start each feature with a GitHub issue. Link that issue from a focused pull
request and cover behavior changes with the relevant tests.
Preserve the generation-based reload behavior, including continued service
when a replacement configuration is rejected. Document changes to public YAML,
PVA, or Redis contracts and record the exact checks and results in the pull
request. Keep credentials, deployment configuration, and production data out
of commits and test fixtures. See [CONTRIBUTING.md](CONTRIBUTING.md).
