// Isolated Allison scanner and invasive BCM Pi contracts. Only the simulated
// producers use raw Redis commands. All client operations go through the IOC.
#include "redis_pvxs_ioc/app.h"

#include <alarm.h>
#include <pvxs/client.h>
#include <sw/redis++/redis++.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cassert>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <thread>
#include <utility>
#include <vector>

using namespace redis_pvxs_ioc;
using namespace std::chrono_literals;
using namespace std::string_literals;

namespace {

using Fields = std::vector<std::pair<std::string, std::string>>;

template<class F> void eventually(int line, F predicate) {
  const auto deadline = std::chrono::steady_clock::now() + 8s;
  while (!predicate()) {
    if (std::chrono::steady_clock::now() >= deadline) {
      std::cerr << "Consumer test timed out at line " << line << '\n';
      assert(false);
    }
    std::this_thread::sleep_for(10ms);
  }
}

unsigned loopbackPort() {
  const int fd = socket(AF_INET, SOCK_DGRAM, 0);
  assert(fd >= 0);
  sockaddr_in address{};
  address.sin_family = AF_INET;
  address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  socklen_t length = sizeof(address);
  assert(bind(fd, reinterpret_cast<sockaddr*>(&address), length) == 0);
  assert(getsockname(fd, reinterpret_cast<sockaddr*>(&address), &length) == 0);
  close(fd);
  return ntohs(address.sin_port);
}

void writePolicy(const std::filesystem::path& directory, const char* rights) {
  std::ofstream file(directory / "test.acf");
  file << "ASG(DEFAULT) { RULE(0, NONE) }\n"
       << "ASG(VIEW) { RULE(0, READ) }\n"
       << "ASG(CONTROL) { RULE(0, " << rights << ") }\n";
  assert(file.good());
}

void writeConfig(const std::filesystem::path& path, unsigned port, int redisPort) {
  std::ofstream file(path);
  file << "schema_version: 1\n"
       << "server: {instance: consumers, namespace: SIM, interfaces: [127.0.0.1], "
       << "tcp_port: 0, udp_port: " << port << ", auto_beacon: false}\n"
       << "redis: {base_key: consumers, host: 127.0.0.1, port: " << redisPort << "}\n"
       << R"(discovery: {enabled: false}
access:
  enabled: true
  file: test.acf
  defaults:
    admin_read: {asg: VIEW}
pvs:
  - name: scanner:target
    aliases: [ALIAS:target]
    access: {asg: CONTROL}
    type: float64
    shape: scalar
    metadata: {units: mm}
    read: {key: target:accepted}
    write: {key: target:command}
    confirm: {key: target:accepted, timeout_ms: 1500}
  - name: scanner:actual
    access: {asg: VIEW}
    type: float64
    shape: scalar
    metadata: {units: mm}
    read: {key: actual:status}
  - name: scanner:brake
    access: {asg: CONTROL}
    type: bool
    shape: scalar
    read: {key: brake:accepted}
    write: {key: brake:command}
    confirm: {key: brake:accepted, timeout_ms: 1500}
  - name: pi:target
    aliases: [ALIAS:voltage]
    access: {asg: CONTROL}
    type: float32
    shape: scalar
    metadata: {units: V}
    read: {key: voltage_R}
    write: {key: voltage_S}
    confirm: {key: voltage_R, timeout_ms: 1500}
  - name: pi:mask
    access: {asg: CONTROL}
    type: uint8
    shape: scalar
    read: {key: mask_R}
    write: {key: mask_S}
    confirm: {key: mask_R, timeout_ms: 1500}
  - name: pi:reset
    access: {asg: CONTROL}
    type: uint8
    shape: scalar
    read: {key: reset_R}
    write: {key: reset_S}
    confirm: {key: reset_R, timeout_ms: 1500}
  - name: pi:measurements
    access: {asg: VIEW}
    type: float32
    shape: array
    metadata: {units: V}
    read: {key: adc_R}
  - name: pi:heartbeat
    access: {asg: VIEW}
    type: uint64
    shape: scalar
    read: {key: pulse_R}
    source_health: {required: true, stale_after_ms: 2500}
)";
  assert(file.good());
}

std::string key(const std::string& leaf) { return "{consumers}:" + leaf; }

void publish(sw::redis::Redis& redis, const std::string& leaf, const std::string& wire,
             const std::string& id = "1700000000123-456789") {
  const Fields fields{{"_", wire}};
  assert(redis.xadd(key(leaf), id, fields.begin(), fields.end(), 1, false) == id);
}

void checkTime(const pvxs::Value& sample, int64_t seconds, int32_t nanos) {
  assert(sample["timeStamp.secondsPastEpoch"].as<int64_t>() == seconds);
  assert(sample["timeStamp.nanoseconds"].as<int32_t>() == nanos);
  assert(sample["timeStamp.userTag"].as<int32_t>() == 0);
}

void checkHeartbeatStatus(const pvxs::Value& report, bool validTime, bool stale) {
  const auto names = report["sources.pv"].as<pvxs::shared_array<const std::string>>();
  const auto it = std::find(names.begin(), names.end(), "SIM:pi:heartbeat");
  assert(it != names.end());
  const auto row = std::distance(names.begin(), it);
  assert(report["sources.sourceTimeMode"].as<pvxs::shared_array<const std::string>>()[row] == "legacy-redis-id");
  assert(report["sources.sourceTimePresent"].as<pvxs::shared_array<const bool>>()[row] == validTime);
  assert(report["sources.sourceTimeValid"].as<pvxs::shared_array<const bool>>()[row] == validTime);
  assert(report["sources.stale"].as<pvxs::shared_array<const bool>>()[row] == stale);
  assert(report["unreadyRequired"].as<uint64_t>() == (validTime && !stale ? 0u : 1u));
}

template<class T>
void denied(pvxs::client::Context& client, const char* name, T attempted) {
  try {
    client.put(name).set("value", attempted).exec()->wait(4.);
    assert(false);
  } catch (const pvxs::client::RemoteError& error) {
    assert(std::string(error.what()).find("access denied") != std::string::npos);
  }
}

// Validate the actual stream field list against fixed little-endian bytes,
// independently of RedisAdapter's encoding and decoding helpers.
template<class T>
auto command(pvxs::client::Context& client, sw::redis::Redis& redis, const char* name,
             T value, const char* leaf, const std::string& wire, size_t expectedCount = 1) {
  auto put = client.put(name).set("value", value).exec();
  const auto stream = key(leaf);
  eventually(__LINE__, [&] { return size_t(redis.xlen(stream)) >= expectedCount; });
  std::vector<std::pair<std::string, Fields>> entries;
  redis.xrange(stream, "-", "+", std::back_inserter(entries));
  assert(entries.size() == expectedCount);
  const Fields expected{{"_", wire}};
  for (const auto& entry : entries) assert(entry.second == expected);
  // An earlier identical acknowledgement must never complete a new put.
  try { put->wait(.05); assert(false); }
  catch (const pvxs::client::Timeout&) {}
  return put;
}

}  // namespace

int main() {
  // Application reads beacon destinations from the environment even when
  // automatic beacons are off. Keep developer machine settings out of this test.
  assert(unsetenv("EPICS_PVAS_BEACON_ADDR_LIST") == 0);
  assert(unsetenv("EPICS_PVA_ADDR_LIST") == 0);
  const auto* port = std::getenv("REDIS_PVXS_TEST_REDIS_PORT");
  assert(port);
  sw::redis::ConnectionOptions connection;
  connection.host = "127.0.0.1";
  connection.port = std::stoi(port);
  sw::redis::Redis redis(connection);
  const auto zero = "\x00"s, one = "\x01"s;
  const auto position = "\x00\x00\x00\x00\x00\x00\x29\x40"s; // 12.5 mm
  const auto voltage = "\x00\x00\x41\x42"s; // 48.25 V
  publish(redis, "target:accepted", std::string(8, '\0'));
  publish(redis, "actual:status", "\x00\x00\x00\x00\x00\x80\x28\x40"s); // 12.25 mm
  publish(redis, "brake:accepted", zero);
  publish(redis, "voltage_R", std::string(4, '\0'));
  publish(redis, "mask_R", zero);
  publish(redis, "reset_R", zero);
  publish(redis, "adc_R", "\x00\x00\x00\x00\x00\x00\xa0\x3f\x00\x00\x78\x41\x00\x00\xc8\x41"
                          "\x00\x00\x96\x42\x00\x00\xc8\x42\x00\x00\xdc\x42\x00\x00\xfa\x42"s);

  auto temporary = (std::filesystem::temp_directory_path() / "rc-consumers-XXXXXX").string();
  assert(mkdtemp(temporary.data()));
  const std::filesystem::path directory(temporary);
  const auto path = directory / "test.yaml";
  const auto udpPort = loopbackPort();
  writeConfig(path, udpPort, connection.port);
  writePolicy(directory, "READ");
  Application app(path.string());
  std::string error;
  if (!app.start(error)) { std::cerr << error << '\n'; return 1; }
  pvxs::client::Config config;
  config.autoAddrList = false;
  config.interfaces = {"127.0.0.1"};
  config.addressList = {"127.0.0.1:" + std::to_string(udpPort)};
  auto client = config.build();
  const auto get = [&](const char* name) { return client.get(name).exec()->wait(4.); };

  for (const auto name : {"SIM:scanner:target", "ALIAS:target"}) {
    const auto sample = get(name);
    assert(sample["value"].type() == pvxs::TypeCode::Float64 && sample["value"].as<double>() == 0.);
    assert(sample["display.units"].as<std::string>() == "mm");
    checkTime(sample, 1700000000, 123456789);
    denied(client, name, 12.5);
  }
  for (const auto name : {"SIM:pi:target", "ALIAS:voltage"}) {
    const auto sample = get(name);
    assert(sample["value"].type() == pvxs::TypeCode::Float32 && sample["value"].as<float>() == 0.f);
    denied(client, name, 48.25f);
  }
  assert(redis.xlen(key("target:command")) == 0 && redis.xlen(key("voltage_S")) == 0);
  writePolicy(directory, "WRITE");
  app.requestReload();
  app.pump();
  assert(get("SYS:consumers:config:generation")["value"].as<int64_t>() == 2);
  denied(client, "SYS:consumers:config:reload", 1);

  auto move = command(client, redis, "ALIAS:target", 12.5, "target:command", position);
  publish(redis, "target:accepted", position, "1700000000123-456790");
  move->wait(4.);
  const auto accepted = get("SIM:scanner:target");
  assert(accepted["value"].as<double>() == 12.5);
  checkTime(accepted, 1700000000, 123456790);
  assert(get("SIM:scanner:actual")["value"].as<double>() == 12.25);
  auto brake = command(client, redis, "SIM:scanner:brake", true, "brake:command", one);
  publish(redis, "brake:accepted", one, "1700000000123-456790");
  brake->wait(4.);
  assert(get("SIM:scanner:brake")["value"].as<bool>());
  std::cout << "Allison scanner read, denied writes, alias, accepted position and brake passed\n";

  auto mask = command(client, redis, "SIM:pi:mask", uint8_t(0xa5), "mask_S", "\xa5"s);
  publish(redis, "mask_R", "\xa5"s, "1700000000123-456790");
  mask->wait(4.);
  assert(get("SIM:pi:mask")["value"].as<uint8_t>() == 0xa5);
  auto bias = command(client, redis, "SIM:pi:target", 48.25f, "voltage_S", voltage);
  publish(redis, "voltage_R", voltage, "1700000000123-456790");
  bias->wait(4.);
  // Withhold the bridge reply for a repeated request. No automatic replay.
  auto lost = command(client, redis, "ALIAS:voltage", 48.25f, "voltage_S", voltage, 2);
  try { lost->wait(4.); assert(false); }
  catch (const pvxs::client::RemoteError& ex) {
    assert(std::string(ex.what()).find("confirmation timeout") != std::string::npos);
  }
  assert(redis.xlen(key("voltage_S")) == 2);
  auto repeat = command(client, redis, "ALIAS:voltage", 48.25f, "voltage_S", voltage, 3);
  publish(redis, "voltage_R", voltage, "1700000000123-456791");
  repeat->wait(4.);
  const auto readback = get("SIM:pi:target");
  assert(readback["value"].as<float>() == 48.25f);
  checkTime(readback, 1700000000, 123456791);
  const auto adc = get("SIM:pi:measurements");
  assert(adc["value"].type() == pvxs::TypeCode::Float32A);
  const auto samples = adc["value"].as<pvxs::shared_array<const float>>();
  const std::vector<float> expected{0, 1.25f, 15.5f, 25, 75, 100, 110, 125};
  assert(std::equal(samples.begin(), samples.end(), expected.begin(), expected.end()));
  assert(adc["display.units"].as<std::string>() == "V");
  checkTime(adc, 1700000000, 123456789);
  auto reset = command(client, redis, "SIM:pi:reset", uint8_t(1), "reset_S", one);
  publish(redis, "reset_R", one, "1700000000123-456790");
  reset->wait(4.);
  publish(redis, "reset_R", zero, "1700000000123-456791");
  eventually(__LINE__, [&] { return get("SIM:pi:reset")["value"].as<uint8_t>() == 0; });

  const auto ready = [&] { app.pump(); return get("SYS:consumers:ready")["value"].as<bool>(); };
  const auto heartbeat = [&] { return get("SIM:pi:heartbeat"); };
  const auto report = [&] { return get("SYS:consumers:source:status"); };
  assert(!ready() && heartbeat()["alarm.severity"].as<int>() == epicsSevInvalid);
  checkTime(heartbeat(), 0, 0);
  checkHeartbeatStatus(report(), false, false);
  publish(redis, "pulse_R", "\x00\xf1\x53\x65\x00\x00\x00\x00"s);
  eventually(__LINE__, ready);
  checkHeartbeatStatus(report(), true, false);
  assert(heartbeat()["value"].as<uint64_t>() == 1700000000);
  assert(heartbeat()["alarm.severity"].as<int>() == epicsSevNone);
  eventually(__LINE__, [&] { return !ready(); });
  checkHeartbeatStatus(report(), true, true);
  const auto stale = heartbeat();
  assert(stale["alarm.severity"].as<int>() == epicsSevInvalid);
  assert(stale["value"].as<uint64_t>() == 1700000000);
  checkTime(stale, 1700000000, 123456789);
  assert(get("SIM:scanner:actual")["alarm.severity"].as<int>() == epicsSevNone);
  publish(redis, "pulse_R", "\x03\xf1\x53\x65\x00\x00\x00\x00"s, "1700000003123-456790");
  eventually(__LINE__, ready);
  checkHeartbeatStatus(report(), true, false);
  const auto recovered = heartbeat();
  assert(recovered["value"].as<uint64_t>() == 1700000003);
  assert(recovered["alarm.severity"].as<int>() == epicsSevNone);
  checkTime(recovered, 1700000003, 123456790);
  assert(redis.xlen(key("voltage_S")) == 3 && redis.xlen(key("reset_S")) == 1);

  client.close();
  app.stop();
  std::filesystem::remove_all(directory);
  std::cout << "Invasive BCM Pi command bytes, repeated writes, independent ADC data and heartbeat recovery passed\n";
}
