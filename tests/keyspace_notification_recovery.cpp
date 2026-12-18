// Exercise loss of keyspace notifications without disconnecting Redis or
// replacing either IOC runtime. Both readers follow the same private stream.
#include "redis_pvxs_ioc/runtime.h"

#include <alarm.h>
#include <pvxs/client.h>
#include <pvxs/server.h>
#include <sys/socket.h>

#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>

using namespace redis_pvxs_ioc;
using namespace std::chrono_literals;

namespace {
void require(bool ok, const std::string& error) {
  if (!ok) throw std::runtime_error(error);
}

template<class Predicate>
void eventually(const std::string& phase, Predicate ready) {
  const auto deadline = std::chrono::steady_clock::now() + 6s;
  while (!ready()) {
    require(std::chrono::steady_clock::now() < deadline, "Timed out waiting for " + phase);
    std::this_thread::sleep_for(20ms);
  }
}

void exercise() {
  const auto* port = std::getenv("REDIS_PVXS_TEST_REDIS_PORT");
  require(port != nullptr, "Run through scripts/run-with-redis.py");
  sw::redis::ConnectionOptions connection;
  connection.host = "127.0.0.1";
  connection.port = std::stoi(port);
  connection.socket_timeout = 2s;
  sw::redis::Redis control(connection);
  const auto setting = [&](const std::string& key) {
    return control.command<std::unordered_map<std::string, std::string>>("CONFIG", "GET", key).at(key);
  };
  // Only change the ephemeral server started by the test runner.
  const auto directory = std::filesystem::path(setting("dir")).filename().string();
  require(directory.rfind("redis-pvxs-test-", 0) == 0, "Expected a private Redis test directory");
  const auto flags = setting("notify-keyspace-events");
  require(flags.find('K') != std::string::npos && flags.find('t') != std::string::npos,
          "Expected stream keyspace notifications at startup");

  RA_Options options;
  options.cxn.port = connection.port;
  auto blocking = std::make_shared<RedisAdapter>("notification-test", options);
  options.readerMode = RA_ReaderMode::Keyspace;
  auto keyspace = std::make_shared<RedisAdapter>("notification-test", options);
  RedisBackendRegistry backends{{"blocking", blocking}, {"keyspace", keyspace}};
  auto server = pvxs::server::Config::isolated(AF_INET).build();
  ServerConfig names;
  names.instance = "notification-test";
  names.nameSpace = "SIM";
  const auto add = [&](const std::string& backend) {
    PVConfig pv;
    pv.name = backend;
    pv.read = {backend, "sample"};
    auto runtime = makeRuntime(names, pv, backends, {}, 1);
    runtime->activate();
    server.addPV(runtime->fullName(), runtime->sharedPV());
    return runtime;
  };
  auto reference = add("blocking");
  auto candidate = add("keyspace");
  server.start();
  auto client = server.clientConfig().build();

  using Mode = RA_ReaderMode;
  using Reason = RA_ReaderFallbackReason;
  const auto selected = [&](Mode effective, Reason reason) {
    const auto status = keyspace->readerBackendStatus();
    return status.requested == Mode::Keyspace && status.effective == effective && status.fallbackReason == reason;
  };
  const auto active = [&] { return selected(Mode::Keyspace, Reason::None); };
  const auto fallback = [&] { return selected(Mode::Blocking, Reason::MissedNotifications); };

  int sequence = 0;
  const auto publishAndRead = [&] {
    const double expected = ++sequence + 0.25;
    const auto id = "1700000000000-" + std::to_string(sequence);
    const RedisAdapter::Attrs fields{{"_", std::string(reinterpret_cast<const char*>(&expected), sizeof(expected))}};
    require(control.xadd("{notification-test}:sample", id, fields.begin(), fields.end()) == id, "XADD failed");
    for (const auto& runtime : {reference, candidate}) {
      const auto label = runtime->fullName() + " at " + id;
      eventually(label, [&] {
        const auto health = runtime->sourceHealth().front();
        return health.ready && health.lastValidCursor == id;
      });
      const auto status = runtime->sourceHealth().front().reader;
      require(status.epoch == 1 && status.entries == static_cast<uint64_t>(sequence) && status.cursor == id &&
              !status.readFailures && !status.readRejections && !status.retentionGaps,
              label + " lost stream continuity");
      const auto value = client.get(runtime->fullName()).exec()->wait(3.0);
      require(value["value"].as<double>() == expected && value["alarm.severity"].as<int>() == epicsSevNone &&
              value["timeStamp.secondsPastEpoch"].as<int64_t>() == 1700000000 &&
              value["timeStamp.nanoseconds"].as<int32_t>() == sequence, label + " returned stale or invalid data");
    }
    const auto status = blocking->readerBackendStatus();
    require(status.requested == Mode::Blocking && status.effective == Mode::Blocking &&
            status.fallbackReason == Reason::None, "Default blocking reader changed mode");
  };

  eventually("initial keyspace subscription", active);
  publishAndRead();
  control.command<void>("CONFIG", "SET", "notify-keyspace-events", "");
  require(setting("notify-keyspace-events").empty(), "Notifications still enabled");
  // Keep producing while reconciliation detects the missing XADD wakeups.
  eventually("blocking fallback after a missed notification", [&] { publishAndRead(); return fallback(); });
  publishAndRead();
  require(fallback(), "Reader left fallback while notifications were disabled");
  const auto throughFallback = sequence;

  control.command<void>("CONFIG", "SET", "notify-keyspace-events", flags);
  require(setting("notify-keyspace-events") == flags, "Could not restore notifications");
  eventually("return to keyspace mode", [&] { publishAndRead(); return active(); });
  publishAndRead();
  require(active(), "Reader did not remain in keyspace mode");
  client.close();
  server.stop();
  candidate->deactivate("done");
  reference->deactivate("done");
  std::cout << "Both PVA readers delivered " << sequence << " consecutive samples, "
            << throughFallback - 1 << " while notifications were disabled\n";
}
}  // namespace

int main() {
  try {
    exercise();
    return 0;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
