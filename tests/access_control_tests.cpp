#include "redis_pvxs_ioc/access_control.h"

#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <future>
#include <list>
#include <set>
#include <string>
#include <thread>

#include <asLib.h>

using namespace redis_pvxs_ioc;

namespace {

class PolicyFile {
public:
  PolicyFile() {
    path = std::filesystem::temp_directory_path() /
           ("redis-pvxs-ioc-access-" + std::to_string(reinterpret_cast<uintptr_t>(this)) + ".acf");
  }
  ~PolicyFile() {
    std::error_code ignored;
    std::filesystem::remove(path, ignored);
  }
  void write(const std::string& text) const {
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    output << text;
    assert(output.good());
  }
  std::filesystem::path path;
};

AccessConfig enabledConfig(const PolicyFile& file) {
  AccessConfig config;
  config.enabled = true;
  config.file = file.path.string();
  return config;
}

bool validates(const AccessConfig& config,
               const std::set<std::string>& groups,
               std::string* errorResult = nullptr) {
  std::string result;
  std::string error;
  const bool okay = validateAccessPolicy(config, groups, result, error);
  if (errorResult) *errorResult = error;
  return okay;
}

void checkHostRefresh(PolicyFile& file) {
  using namespace std::chrono_literals;
  const std::string text = R"acf(
# HAG(ignored) { comment.example }
UAG(users) { "HAG(ignored)", alice }
HAG(nodes) { "$(HOST)", alias.example, "node.example" }
HAG(fixed) { 127.000.0.1, "2130706433", 127.0.0.1:5064, node.example }
ASG(SECURED) {
  RULE(1, READ) { HAG(fixed) }
  RULE(1, WRITE, TRAPWRITE) { HAG(nodes) UAG(users) }
}
)acf";
  file.write(text);
  auto config = enabledConfig(file);
  config.macros["HOST"] = "node.example";
  std::string error, fingerprint;
  assert(validateAccessPolicy(config, {"SECURED"}, fingerprint, error));
  std::string address, alias;
  std::atomic<unsigned> queries{0};
  std::atomic<bool> delay{false};
  std::promise<void> entered, release;
  auto ready = entered.get_future();
  auto resume = release.get_future().share();
  AccessController access(config, [&](const std::string& name) {
    assert(name == "node.example" || name == "alias.example");
    ++queries;
    if (name == "alias.example" && delay.exchange(false)) {
      const auto stale = address;
      entered.set_value();
      assert(resume.wait_for(5s) == std::future_status::ready);
      return stale;
    }
    return name == "node.example" ? address : alias;
  });
  assert(access.start({"SECURED"}, error));
  assert(queries == 2u);
  assert(access.status().policyFingerprint == fingerprint);
  ASMEMBERPVT member = nullptr;
  ASCLIENTPVT local = nullptr, remote = nullptr;
  char loopback[] = "127.0.0.1", other[] = "192.0.2.8";
  assert(asAddMember(&member, "SECURED") == 0);
  assert(asAddClient(&local, member, 1, "alice", loopback) == 0);
  assert(asAddClient(&remote, member, 1, "alice", other) == 0);
  assert(asCheckGet(local) && !asCheckPut(local) && !asCheckGet(remote));
  auto now = std::chrono::steady_clock::now();
  const auto refresh = [&] {
    const auto count = access.status().hagRefreshes;
    now += 61s;
    const auto deadline = std::chrono::steady_clock::now() + 3s;
    while (access.status().hagRefreshes == count) {
      assert(std::chrono::steady_clock::now() < deadline);
      access.pump(now);
      std::this_thread::sleep_for(1ms);
    }
    assert(access.status().generation == 1u);
    assert(access.status().policyFingerprint == fingerprint);
  };
  access.pump(now + 59s);
  assert(queries == 2u);
  address = alias = loopback;
  refresh();
  assert(queries == 4u && asCheckPut(local) && !asCheckGet(remote));
  alias.clear();
  refresh();
  assert(asCheckPut(local) && access.status().hagChanges == 1u);
  address = other;
  refresh();
  assert(asCheckPut(remote) && !asCheckPut(local) && asCheckGet(local));
  file.write("ASG(SECURED) { RULE(1, WRITE) { HAG(missing) } }\n");
  assert(!access.reload("invalid", error));
  assert(asCheckPut(remote));
  address.clear();
  refresh();
  assert(!asCheckGet(remote) && !asCheckPut(local) && asCheckGet(local));
  address = "127.0.0.1} ASG(UNEXPECTED) { RULE(1, WRITE) }";
  refresh();
  assert(!asCheckPut(local) && access.status().hagChanges == 3u);
  address = loopback;
  refresh();
  assert(asCheckPut(local));

  // A delayed grant must not survive a YAML reload followed by rollback to
  // the same operator generation. Rollback also resolves names afresh.
  delay = true;
  now += 61s;
  access.pump(now);
  assert(ready.wait_for(2s) == std::future_status::ready);
  address.clear();
  file.write("ASG(SECURED) { RULE(1, READ) }\n");
  assert(access.reconfigure(config, {"SECURED"}, error));
  assert(!asCheckPut(local));
  assert(access.restorePrevious(error));
  assert(!asCheckPut(local) && access.status().generation == 1u);
  const auto changes = access.status().hagChanges;
  const auto beforeResume = queries.load();
  release.set_value();
  refresh();
  // Only the two fresh lookups ran. The stale pass skipped node.example.
  assert(queries == beforeResume + 2u);
  assert(!asCheckPut(local) && access.status().hagChanges == changes);
  assert(asRemoveClient(&local) == 0 && asRemoveClient(&remote) == 0);
  assert(asRemoveMember(&member) == 0);
}

void checkShutdown(PolicyFile& file) {
  using namespace std::chrono_literals;
  file.write("HAG(nodes) { node.example }\nASG(STOP) { RULE(0, WRITE) { HAG(nodes) } }\n");
  std::promise<void> entered, release, stopping;
  auto resume = release.get_future().share();
  std::atomic<unsigned> calls{0};
  auto controller = std::make_unique<AccessController>(enabledConfig(file), [&](const std::string&) {
    if (++calls == 1u) return "";
    entered.set_value();
    assert(resume.wait_for(5s) == std::future_status::ready);
    return "127.0.0.1";
  });
  std::string error;
  assert(controller->start({"STOP"}, error));
  ASMEMBERPVT member = nullptr;
  ASCLIENTPVT client = nullptr;
  char host[] = "127.0.0.1";
  assert(asAddMember(&member, "STOP") == 0);
  assert(asAddClient(&client, member, 0, "alice", host) == 0);
  controller->pump(std::chrono::steady_clock::now() + 61s);
  assert(entered.get_future().wait_for(2s) == std::future_status::ready);
  auto stopped = std::async(std::launch::async, [&, owner = std::move(controller)]() mutable {
    stopping.set_value();
    owner.reset();
  });
  assert(stopping.get_future().wait_for(2s) == std::future_status::ready);
  release.set_value();
  stopped.get();
  assert(!asCheckPut(client));
  assert(asRemoveClient(&client) == 0 && asRemoveMember(&member) == 0);
}

}  // namespace

int main(int argc, char** argv) {
  {
    AccessConfig disabled;
    std::string fingerprint;
    std::string error;
    assert(validateAccessPolicy(disabled, {}, fingerprint, error));
    assert(fingerprint.empty());
  }

  PolicyFile file;
  file.write(R"acf(
UAG(operators) { alice, "role/ops" }
HAG(local) { 127.0.0.1 }
ASG(DEFAULT) { RULE(0, READ) }
ASG(OPERATORS) {
  RULE(0, READ)
  RULE(1, WRITE, TRAPWRITE) { UAG(operators) HAG(local) }
}
)acf");
  auto config = enabledConfig(file);
  assert(validates(config, {"DEFAULT", "OPERATORS"}));

  std::string error;
  assert(!validates(config, {"MISSING"}, &error));
  assert(error.find("MISSING") != std::string::npos);

  file.write("ASG(DEFAULT) { RULE(0, READ) { CALC(\"A=1\") } }\n");
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("1:") != std::string::npos);
  assert(error.find("CALC") != std::string::npos);

  file.write("ASG(DEFAULT) { RULE(0, READ) { INPA(\"x\") } }\n");
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("INPA") != std::string::npos);

  file.write("# CALC(ignored)\nASG(DEFAULT) { RULE(0, READ) }\n");
  assert(validates(config, {"DEFAULT"}));

  file.write("ASG(DEFAULT) { RULE(0, READ) } # INPU(ignored)\n");
  assert(validates(config, {"DEFAULT"}));

  file.write("UAG(words) { \"CALC(ignored)\", \"INPA(ignored)\" }\n"
             "ASG(DEFAULT) { RULE(0, READ) }\n");
  assert(validates(config, {"DEFAULT"}));

  file.write("FUTURE(thing) { value }\nASG(DEFAULT) { RULE(0, READ) }\n");
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("unknown top-level") != std::string::npos);

  file.write("ASG(DEFAULT) { UNKNOWN(0, READ) }\n");
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("only RULE") != std::string::npos);

  file.write("ASG(DEFAULT) { RULE(0, READ) { UAG(typo) } }\n");
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("undefined group 'typo'") != std::string::npos);
  for (const auto* invalid : {"HAG(group) {}", "HAG(group) { 127.0.0.256 }",
                              "HAG(group) { ::1 }", "HAG(group) { host:70000 }",
                              "ASG(DEFAULT) { RULE(0, write) }", "ASG(DEFAULT) {}",
                              "ASG(DEFAULT) { RULE(0, WRITE) {} }",
                              "ASG(DEFAULT) { RULE(0, WRITE) { HAG(later) } } HAG(later) { host }",
                              "ASG(DEFAULT) { RULE(0, WRITE) { UAG(later) } } UAG(later) { bob }"}) {
    file.write(invalid);
    assert(!validates(config, {}, &error));
  }
  file.write("HAG(empty)\nASG(DEFAULT) { RULE(0, WRITE) { HAG(empty) } }\n");
  assert(validates(config, {"DEFAULT"}));
  {
    AccessController empty(config);
    assert(empty.start({"DEFAULT"}, error));
    ASMEMBERPVT member = nullptr;
    ASCLIENTPVT client = nullptr;
    char host[] = "127.0.0.1";
    assert(asAddMember(&member, "DEFAULT") == 0);
    assert(asAddClient(&client, member, 0, "bob", host) == 0);
    assert(!asCheckPut(client));
    assert(asRemoveClient(&client) == 0 && asRemoveMember(&member) == 0);
  }

  file.write("ASG(DATA) { RULE(0, READ) }\nASG(DATA) { RULE(0, WRITE) }\n");
  assert(!validates(config, {"DATA"}, &error));
  assert(error.find("duplicate ASG") != std::string::npos);

  file.write("UAG(one) { alice }\nUAG(two) { bob }\n"
             "ASG(DEFAULT) { RULE(0, WRITE, NOTRAPWRITE) { UAG(one, two) } }\n");
  assert(validates(config, {"DEFAULT"}));

  auto nulPolicy = std::string("ASG(DEFAULT) { RULE(0, READ) }\n");
  nulPolicy.push_back('\0');
  nulPolicy += "trailing";
  file.write(nulPolicy);
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("NUL") != std::string::npos);

  file.write(std::string(1024u * 1024u + 1u, '#'));
  assert(!validates(config, {"DEFAULT"}, &error));
  assert(error.find("1 MiB") != std::string::npos);

  file.write("ASG($(GROUP)) { RULE(0, READ) }\n");
  config.macros["GROUP"] = "MACRO_GROUP";
  assert(validates(config, {"MACRO_GROUP"}));

  auto missingMacro = config;
  missingMacro.macros.clear();
  assert(!validates(missingMacro, {"MACRO_GROUP"}, &error));

  const auto firstConfig = config;
  std::string firstFingerprint;
  assert(validateAccessPolicy(firstConfig, {"MACRO_GROUP"}, firstFingerprint, error));
  file.write("ASG($(GROUP)) {\n  RULE(0, READ)\n}\n");
  std::string secondFingerprint;
  assert(validateAccessPolicy(firstConfig, {"MACRO_GROUP"}, secondFingerprint, error));
  assert(firstFingerprint != secondFingerprint);

  file.write(R"acf(
UAG(ops) { alice, "role/operators" }
HAG(local) { 127.0.0.1 }
ASG(DECISION) {
  RULE(0, READ)
  RULE(1, WRITE, TRAPWRITE) { UAG(ops) HAG(local) }
}
)acf");
  config.macros.clear();
  assert(validates(config, {"DECISION"}));
  asCheckClientIP = 1;
  assert(asInitFile(config.file.c_str(), nullptr) == 0);
  ASMEMBERPVT member = nullptr;
  assert(asAddMember(&member, "DECISION") == 0);
  // Base retains both pointers until the client is removed.
  std::list<std::pair<std::string, std::string>> identities;
  auto addClient = [&](const int asl, std::string user, std::string host) {
    auto& identity = identities.emplace_back(std::move(user), std::move(host));
    ASCLIENTPVT client = nullptr;
    assert(asAddClient(&client, member, asl, identity.first.c_str(), identity.second.data()) == 0);
    return client;
  };
  auto alice = addClient(1, "alice", "127.0.0.1");
  auto bob = addClient(1, "bob", "127.0.0.1");
  auto role = addClient(1, "role/operators", "127.0.0.1");
  auto remoteAlice = addClient(1, "alice", "192.0.2.10");
  auto asl0Alice = addClient(0, "alice", "127.0.0.1");
  auto asl0Bob = addClient(0, "bob", "127.0.0.1");
  assert(asCheckGet(alice));
  assert(asCheckPut(alice));
  assert(!asCheckGet(bob));
  assert(!asCheckPut(bob));
  assert(asCheckPut(role));
  assert(!asCheckPut(remoteAlice));
  assert(asCheckGet(asl0Alice));
  assert(asCheckPut(asl0Alice));
  assert(asCheckGet(asl0Bob));
  assert(!asCheckPut(asl0Bob));
  bool aggregateWrite = false;
  for (const auto client : {bob, role}) {
    if (asCheckPut(client)) {
      aggregateWrite = true;
    }
  }
  assert(aggregateWrite);
  asRemoveClient(&alice);
  asRemoveClient(&bob);
  asRemoveClient(&role);
  asRemoveClient(&remoteAlice);
  asRemoveClient(&asl0Alice);
  asRemoveClient(&asl0Bob);
  assert(asRemoveMember(&member) == 0);

  checkHostRefresh(file);
  checkShutdown(file);

  file.write("ASG(WATCHED) { RULE(0, READ) }\n");
  config.watch.enabled = true;
  config.watch.intervalMs = 100;
  config.watch.settleMs = 0;
  AccessController watched(config);
  assert(watched.start({"WATCHED"}, error));
  assert(watched.status().generation == 1u);
  file.write("ASG(WATCHED) { RULE(0, WRITE) }\n");
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 2u);
  file.write("ASG(WATCHED) { RULE(0, READ) { CALC(\"A=1\") } }\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 2u);
  assert(watched.status().lastError.find("CALC") != std::string::npos);
  // The same invalid content is suppressed; a later distinct valid replacement
  // is still observed and activated.
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 2u);
  // Returning to the already-active last-good bytes is recovery, not a new
  // activation. Clear the stale watcher error and allow the same invalid bytes
  // to be evaluated again if they are written after this recovery.
  file.write("ASG(WATCHED) { RULE(0, WRITE) }\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 2u);
  assert(watched.status().lastStatus == "watch active");
  assert(watched.status().lastError.empty());
  file.write("ASG(WATCHED) { RULE(0, READ) { CALC(\"A=1\") } }\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 2u);
  assert(watched.status().lastError.find("CALC") != std::string::npos);
  file.write("ASG(WATCHED) {\n RULE(0, READ)\n}\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 3u);
  const auto beforeReconfigure = watched.status().policyFingerprint;
  file.write("ASG(WATCHED) { RULE(0, WRITE) }\n");
  assert(watched.reconfigure(config, {"WATCHED"}, error));
  assert(watched.status().policyFingerprint != beforeReconfigure);
  file.write("this is no longer a policy\n");
  assert(watched.restorePrevious(error));
  assert(watched.status().policyFingerprint == beforeReconfigure);
  assert(watched.status().generation == 3u);
  const auto replacement = file.path.string() + ".replacement";
  {
    std::ofstream output(replacement, std::ios::binary | std::ios::trunc);
    output << "ASG(WATCHED) { RULE(0, WRITE) }\n";
    assert(output.good());
  }
  std::filesystem::rename(replacement, file.path);
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == 4u);
  const auto beforeConcurrentReloads = watched.status().generation;
  std::atomic<bool> concurrentOk{true};
  std::thread reloadThread([&]() {
    for (size_t index = 0; index < 8u; ++index) {
      std::string concurrentError;
      if (!watched.reload("concurrent-test", concurrentError)) concurrentOk.store(false);
    }
  });
  std::thread reconfigureThread([&]() {
    for (size_t index = 0; index < 8u; ++index) {
      std::string concurrentError;
      if (!watched.reconfigure(config, {"WATCHED"}, concurrentError)) concurrentOk.store(false);
    }
  });
  reloadThread.join();
  reconfigureThread.join();
  assert(concurrentOk.load());
  assert(watched.status().generation == beforeConcurrentReloads + 16u);
  std::filesystem::remove(file.path);
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == beforeConcurrentReloads + 16u);
  assert(watched.status().lastError.find("cannot open") != std::string::npos);
  file.write("ASG(WATCHED) { RULE(0, WRITE) }\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == beforeConcurrentReloads + 16u);
  assert(watched.status().lastStatus == "watch active" && watched.status().lastError.empty());
  file.write("ASG(WATCHED) { RULE(0, READ) }\n");
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  std::this_thread::sleep_for(std::chrono::milliseconds(110));
  watched.pump();
  assert(watched.status().generation == beforeConcurrentReloads + 17u);
  auto disabledReload = config;
  disabledReload.enabled = false;
  assert(!watched.reconfigure(disabledReload, {"WATCHED"}, error));
  assert(error.find("immutable") != std::string::npos);

  if (argc > 1) {
    const auto demo = loadConfigFile(argv[1]);
    std::set<std::string> groups{
      demo.access.defaults.adminRead.asg,
      demo.access.defaults.adminWrite.asg,
    };
    for (const auto& pv : demo.pvs) groups.insert(pv.access->asg);
    for (const auto& rpc : demo.rpcServices) groups.insert(rpc.access->asg);
    std::string demoFingerprint;
    assert(validateAccessPolicy(demo.access, groups, demoFingerprint, error));
    assert(!demoFingerprint.empty());
  }

  return 0;
}
