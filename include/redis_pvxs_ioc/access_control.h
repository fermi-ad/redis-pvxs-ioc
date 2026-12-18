#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <set>
#include <string>

#include <pvxs/server.h>
#include <pvxs/sharedpv.h>

#include "redis_pvxs_ioc/config.h"
#include "redis_pvxs_ioc/pv_registry.h"

namespace redis_pvxs_ioc {

struct AccessStatus {
  bool enabled = false;
  uint64_t generation = 0;
  uint64_t hagRefreshes = 0, hagChanges = 0;
  uint64_t activeClients = 0;
  uint64_t deniedReads = 0;
  uint64_t deniedWrites = 0;
  uint64_t rightsChanges = 0;
  uint64_t authorizedOperations = 0, operationsInFlight = 0;
  uint64_t operationsSucceeded = 0, operationsFailed = 0;
  uint64_t operationsCancelled = 0, operationsAbandoned = 0, operationsDenied = 0;
  uint64_t denialLogsSuppressed = 0;
  std::string lastStatus = "disabled";
  std::string lastError;
  std::string policyFingerprint;
  std::string watchStatus = "disabled";
};

class AccessController : public std::enable_shared_from_this<AccessController> {
public:
  explicit AccessController(AccessConfig config);
  // Return one dotted IPv4 address, or an empty string on lookup failure.
  // A background refresh can overlap a configuration load.
  using HostResolver = std::function<std::string(const std::string&)>;
  AccessController(AccessConfig config, HostResolver resolver);
  ~AccessController();

  AccessController(const AccessController&) = delete;
  AccessController& operator=(const AccessController&) = delete;

  bool start(const std::set<std::string>& requiredAsgs, std::string& error);
  bool reconfigure(const AccessConfig& config,
                   const std::set<std::string>& requiredAsgs,
                   std::string& error);
  bool restorePrevious(std::string& error);
  struct PreparedConfiguration;
  struct PreparedBindings;
  std::shared_ptr<PreparedConfiguration> prepareConfiguration(
      const AccessConfig& config, const std::set<std::string>& requiredAsgs);
  bool activateConfiguration(const std::shared_ptr<PreparedConfiguration>& prepared, std::string& error);
  void finishConfiguration();
  std::shared_ptr<PreparedBindings> prepareBindings(const PVBindings& bindings);
  bool publishBindings(const std::shared_ptr<PreparedBindings>& prepared,
                       const std::function<bool(std::string&)>& beforeCommit, std::string& error);
  void finishBindings(const std::shared_ptr<PreparedBindings>& prepared);
  void clearBindings();
  bool reload(const std::string& trigger, std::string& error);
  void requestReload(const std::string& trigger);
  void pump(std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now());

  void addPV(const std::string& name,
             const pvxs::server::SharedPV& pv,
             const AccessAssignment& assignment);
  void removePV(const std::string& name);
  void setAssignment(const std::string& name, const AccessAssignment& assignment);
  std::shared_ptr<pvxs::server::Source> source() const;

  AccessStatus status() const;
  void validateActiveAsgs(const std::set<std::string>& requiredAsgs) const;

  struct Impl;

private:
  std::shared_ptr<Impl> impl_;
};

// Parse/expand/inspect an ACF without starting a PVA server.  Used by
// --check-config and focused tests.  The returned fingerprint identifies the
// expanded policy bytes; it is not a cryptographic signature.
bool validateAccessPolicy(const AccessConfig& config,
                          const std::set<std::string>& requiredAsgs,
                          std::string& fingerprint,
                          std::string& error);

// Recheck a queued write's current channel rights immediately before dispatch.
class OperationAuthorization {
public:
  virtual ~OperationAuthorization() = default;
  virtual bool authorized(const pvxs::Value& value) = 0;
  // Run the commitment under every identity/retirement fence. This path must
  // neither wait for a lock nor log: it runs on the upstream transport loop.
  virtual bool commit(const std::function<bool()>& action) noexcept = 0;
};
bool authorizeWriteDispatch(pvxs::server::ExecOp& operation, const pvxs::Value& value);
bool authorizeWriteCommit(pvxs::server::ExecOp& operation,
                          const std::function<bool()>& action) noexcept;

}  // namespace redis_pvxs_ioc
