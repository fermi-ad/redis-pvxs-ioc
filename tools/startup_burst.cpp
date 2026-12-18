// Redis -> external IOC -> independent, concurrently starting PVA monitors.
#include "RedisAdapter.hpp"
#include "redis_pvxs_ioc/monitor_sample.h"
#include <pvxs/client.h>

#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;

void require(bool ok, const char* message) {
  if (!ok) throw std::runtime_error(message);
}

uint32_t number(const std::string& text, uint32_t maximum) {
  uint32_t n = 0;
  const auto parsed = std::from_chars(text.data(), text.data() + text.size(), n);
  require(parsed.ec == std::errc{} && parsed.ptr == text.data() + text.size() && n && n <= maximum,
          "invalid numeric argument");
  return n;
}

int64_t nanos(Clock::time_point time) {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(time.time_since_epoch()).count();
}

struct Sample {
  uint32_t value;
  Clock::time_point published{};
  std::vector<uint32_t> values;
  std::vector<Clock::time_point> arrivals;

  Sample(uint32_t value, size_t clients) : value(value), values(clients), arrivals(clients) {}

  void write(std::ostream& output, const std::string& name) const {
    output << ",\"" << name << "_value\":" << value
           << ",\"" << name << "_publish_ns\":" << nanos(published)
           << ",\"" << name << "_received_ns\":[";
    for (size_t i = 0; i < arrivals.size(); ++i) output << (i ? "," : "") << nanos(arrivals[i]);
    output << "],\"" << name << "_values\":[";
    for (size_t i = 0; i < values.size(); ++i) output << (i ? "," : "") << values[i];
    output << "]";
  }
};

void run(const std::string& redis, uint32_t port, const std::string& address, std::array<Sample, 2>& samples) {
  RA_Options options;
  options.cxn.host = redis;
  options.cxn.port = port;
  RedisAdapter producer("startup-burst", options);
  require(producer.connected(), "private Redis unavailable");
  const auto snapshot = producer.getStreamSnapshot("data");
  require(snapshot.connected && !snapshot.rejected, "cannot check startup stream");
  require(!snapshot.present(), "startup stream must be empty");
  RA_ArgsAdd args;
  args.trim = 16;
  args.approximateTrim = false;

  pvxs::client::Config config;
  config.autoAddrList = false;
  config.addressList = {address};
  std::vector<pvxs::client::Context> clients;
  const auto count = samples.front().arrivals.size();
  for (size_t i = 0; i < count; ++i) clients.push_back(config.build());

  std::mutex mutex;
  std::condition_variable changed;
  std::string failure;
  std::vector<std::shared_ptr<pvxs::client::Subscription>> monitors;
  struct CancelAll {
    decltype(monitors)& subscriptions;
    ~CancelAll() { for (auto& sub : subscriptions) sub->cancel(); }
  } cleanup{monitors}; // cancel joins callbacks before captured state goes out of scope

  // Queue all searches as one batch. Never wait for a connection inside this loop.
  for (size_t i = 0; i < count; ++i) {
    monitors.push_back(clients[i].monitor("BURST:value")
        .record("queueSize", uint32_t(16)).record("pipeline", true)
        .maskConnected(true).maskDisconnected(false).event([&, i](pvxs::client::Subscription& sub) {
      try {
        while (const auto value = sub.pop()) {
          const auto now = Clock::now();
          require(value.idStartsWith("epics:nt/NTScalar:1.0") && value["value"].type() == pvxs::TypeCode::UInt32,
                  "unexpected startup PV type");
          const auto id = value["value"].as<uint32_t>();
          std::lock_guard<std::mutex> lock(mutex);
          // A new scalar may initially expose its uninitialized zero. Both
          // published sequences are nonzero and specific to this trial.
          if (!id && !samples[0].values[i]) continue;
          if (value["alarm.severity"].as<int32_t>() != 0)
            throw std::runtime_error("alarm on startup sample " + std::to_string(id) + ": " +
                                     value["alarm.message"].as<std::string>());
          if (!redis_pvxs_ioc::monitorPublishesSample(value)) {
            const auto last = samples[1].values[i] ? samples[1].values[i] : samples[0].values[i];
            require(id == last, "metadata changed startup payload");
            continue;
          }
          auto& sample = samples[samples[0].values[i] ? 1 : 0];
          require(sample.published != Clock::time_point{} && sample.published <= now,
                  "startup value preceded publication");
          require(!sample.values[i] && id == sample.value, "wrong or duplicate startup sequence");
          sample.arrivals[i] = now;
          sample.values[i] = id;
          changed.notify_all();
        }
      } catch (const std::exception& error) {
        std::lock_guard<std::mutex> lock(mutex);
        failure = error.what();
        changed.notify_all();
      }
    }).exec());
  }
  for (auto& client : clients) client.hurryUp();

  for (auto& sample : samples) {
    // Include the Redis write in the interval. The deadline never moves when
    // individual clients connect or when the Redis reply arrives.
    std::unique_lock<std::mutex> lock(mutex);
    if (!failure.empty()) throw std::runtime_error(failure);
    sample.published = Clock::now();
    lock.unlock();
    require(producer.addSingleValue<uint32_t>("data", sample.value, args).ok(), "Redis publication failed");
    lock.lock();
    const auto deadline = sample.published + 5s;
    changed.wait_until(lock, deadline, [&] {
      return !failure.empty() || std::all_of(sample.values.begin(), sample.values.end(),
                                            [&](uint32_t id) { return id == sample.value; });
    });
    if (!failure.empty()) throw std::runtime_error(failure);
    for (const auto arrival : sample.arrivals)
      require(arrival >= sample.published && arrival <= deadline, "missing or late startup monitor sample");
  }
  for (auto& sub : monitors) {
    sub->cancel();
    pvxs::client::SubscriptionStat queue;
    sub->stats(queue);
    require(!queue.nSrvSquash && !queue.nCliSquash, "startup monitor queue lost data");
  }
  if (!failure.empty()) throw std::runtime_error(failure);
}
}  // namespace

int main(int argc, char** argv) {
  try {
    require(argc == 7, "usage: startup_burst REDIS_HOST REDIS_PORT PVA_ADDRESS CLIENTS TRIAL OUTPUT");
    const auto port = number(argv[2], 65535);
    const auto clients = number(argv[4], 64);
    const auto trial = number(argv[5], 20);
    require(clients == 16 || clients == 32 || clients == 64, "unsupported startup client count");
    require(!std::filesystem::exists(argv[6]), "startup evidence path already exists");
    const auto first = trial * 1000 + clients;
    std::array<Sample, 2> samples{Sample(first, clients), Sample(first + 1, clients)};
    const auto start = Clock::now();
    std::string failure;
    try {
      run(argv[1], port, argv[3], samples);
    } catch (const std::exception& error) {
      failure = error.what();
    }
    // Retain partial arrivals on failure. Zero time means no publication or arrival.
    std::ofstream output(argv[6]);
    output << "{\"clients\":" << clients << ",\"trial\":" << trial
           << ",\"start_mono_ns\":" << nanos(start) << ",\"end_mono_ns\":" << nanos(Clock::now());
    samples[0].write(output, "first");
    samples[1].write(output, "next");
    output << "}\n";
    output.close();
    require(output.good(), "cannot save startup evidence");
    if (!failure.empty()) throw std::runtime_error(failure);
  } catch (const std::exception& error) {
    std::cerr << "startup burst failed: " << error.what() << '\n';
    return 1;
  }
}
