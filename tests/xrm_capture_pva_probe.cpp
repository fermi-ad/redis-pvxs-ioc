// Read-only peer for the isolated TCP capture -> Redis -> IOC qualification.
#include "redis_pvxs_ioc/monitor_sample.h"
#include <pvxs/client.h>
#include <pvxs/data.h>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {
void require(bool value, const char* message) {
  if (!value) throw std::runtime_error(message);
}

// Keep one subscription across the fault. The simulator checks every byte of
// the two baseline pulses and two subsequent pulses against its Redis history.
void monitorRaw(const char* endpoint, const char* pv) {
  using namespace std::chrono_literals;
  using Clock = std::chrono::steady_clock;
  pvxs::client::Config config;
  config.autoAddrList = false;
  config.addressList = {endpoint};
  config.nameServers.clear();
  auto client = config.build();
  auto monitor = client.monitor(pv).record("queueSize", uint32_t(8)).record("pipeline", true)
      .maskConnected(true).maskDisconnected(false)
      .event([](pvxs::client::Subscription&) {}).exec();
  client.hurryUp();
  auto deadline = Clock::now() + 120s;
  unsigned count = 0;
  while (Clock::now() < deadline) {
    const auto value = monitor->pop();
    if (!value) {
      std::this_thread::sleep_for(1ms);
      continue;
    }
    timespec now{};
    require(clock_gettime(CLOCK_MONOTONIC, &now) == 0, "monotonic clock unavailable");
    if (!redis_pvxs_ioc::monitorPublishesSample(value)) continue;
    require(value.id() == "epics:nt/NTScalarArray:1.0" &&
            value["value"].type() == pvxs::TypeCode::UInt8A, "raw pulse type differs");
    const auto bytes = value["value"].as<pvxs::shared_array<const uint8_t>>();
    if (!count && !bytes.size()) continue; // Missing source at startup.
    require(bytes.size() == 524288 && ++count <= 4, "partial or extra raw pulse");
    require(value["alarm.severity"].as<int32_t>() == 3 &&
            value["timeStamp.secondsPastEpoch"].as<int64_t>() == 0 &&
            value["timeStamp.nanoseconds"].as<int32_t>() == 0, "unknown acquisition time changed");
    const uint64_t arrival = uint64_t(now.tv_sec) * 1000000000u + now.tv_nsec;
    // Native uint64 and raw bytes. The Python reader runs on the same host.
    std::cout.write(reinterpret_cast<const char*>(&arrival), sizeof(arrival));
    std::cout.write(reinterpret_cast<const char*>(bytes.data()), bytes.size()).flush();
    require(std::cout.good(), "failed to forward raw pulse");
    if (count == 4) deadline = Clock::now() + 250ms;
  }
  require(count == 4, "missing raw pulse");
  monitor->cancel();
  client.close();
}
}

int main(int argc, char** argv) {
  try {
    if (argc == 4 && std::string(argv[1]) == "--monitor-raw") {
      monitorRaw(argv[2], argv[3]);
      return 0;
    }
    require(argc == 5, "usage: probe ENDPOINT PV EXPECTED_FLOAT32_LE_FILE UNITS");
    std::ifstream input(argv[3], std::ios::binary);
    require(input.good(), "cannot read expected waveform");
    const std::vector<unsigned char> expected{std::istreambuf_iterator<char>(input), {}};
    require(expected.size() == 16383u * 4u, "unexpected reference waveform size");
    pvxs::client::Config config;
    config.autoAddrList = false;
    config.addressList = {argv[1]};
    config.nameServers.clear();
    auto client = config.build();
    auto value = client.get(argv[2]).exec()->wait(2.0);
    require(value.id() == "epics:nt/NTScalarArray:1.0", "waveform normative type differs");
    require(value["value"].type() == pvxs::TypeCode::Float32A, "waveform numeric type differs");
    auto samples = value["value"].as<pvxs::shared_array<const float>>();
    require(samples.size() == 16383u, "waveform sample count differs");
    for (size_t i = 0; i < samples.size(); ++i) {
      const auto offset = i * 4u;
      const uint32_t wanted = uint32_t(expected[offset]) | (uint32_t(expected[offset + 1]) << 8u) |
          (uint32_t(expected[offset + 2]) << 16u) | (uint32_t(expected[offset + 3]) << 24u);
      uint32_t actual = 0;
      const float sample = samples[i];
      std::memcpy(&actual, &sample, sizeof(actual));
      require(actual == wanted, "waveform payload differs from independent float32 reference");
    }
    require(value["display.units"].as<std::string>() == argv[4], "waveform units differ");
    require(value["alarm.severity"].as<int32_t>() == 3, "unknown acquisition time is not INVALID");
    require(value["timeStamp.secondsPastEpoch"].as<int64_t>() == 0 &&
            value["timeStamp.nanoseconds"].as<int32_t>() == 0, "acquisition timestamp was fabricated");
    client.close();
    std::cout << "capture waveform type, value, units and unavailable time passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
