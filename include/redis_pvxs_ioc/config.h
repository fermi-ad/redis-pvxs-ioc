#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <variant>
#include <vector>

namespace redis_pvxs_ioc {

inline constexpr const char kDefaultRedisBackendAlias[] = "default";
inline constexpr uint64_t kAlarmQueueEntryBytes = 1024;
inline constexpr uint32_t kDefaultNDArrayMaxFrameGap = 10000;

enum class PrimitiveType {
  Boolean,
  Int8,
  UInt8,
  Int16,
  UInt16,
  Int32,
  UInt32,
  Int64,
  UInt64,
  Float32,
  Float64,
  String,
};

enum class Shape {
  Scalar,
  Array,
};

enum class PVKind {
  Value,
  NTNDArray,
};

enum class DisplayForm {
  Default,
  String,
  Binary,
  Decimal,
  Hex,
  Exponential,
  Engineering,
};

struct RouteConfig {
  std::string backend;
  std::string key;
};

struct ConfirmConfig {
  std::string backend;
  std::string key;
  int timeoutMs = 250;
};

struct LimitConfig {
  std::optional<double> low;
  std::optional<double> high;
};

struct AlarmConfig {
  std::optional<double> lowAlarm;
  std::optional<double> lowWarning;
  std::optional<double> highWarning;
  std::optional<double> highAlarm;
  double hysteresis = 0.0;
};

struct MetadataConfig {
  std::string description;
  std::string units;
  std::optional<int32_t> precision;
  std::optional<DisplayForm> form;
  LimitConfig display;
  LimitConfig control;
  std::optional<double> minStep;
};

struct LinearTransformConfig {
  double scale = 1.0;
  double offset = 0.0;
};

struct SourceHealthConfig {
  bool required = true;
  // Zero leaves source cadence unspecified. Age is measured on the local
  // monotonic clock, never by reinterpreting the source timestamp.
  uint32_t staleAfterMs = 0;
};

enum class SourceTimeMode {
  LegacyRedisId,
  UnixNanosecondsV1,
  Unavailable,
};

struct SourceTimeConfig {
  SourceTimeMode mode = SourceTimeMode::LegacyRedisId;
  std::string field;
  std::string validField;
};

struct AccessAssignment {
  std::string asg = "DEFAULT";
  int asl = 0;
};

struct AccessDefaultsConfig {
  AccessAssignment pv;
  AccessAssignment rpc;
  AccessAssignment adminRead;
  AccessAssignment adminWrite;
};

struct AccessWatchConfig {
  bool enabled = false;
  uint32_t intervalMs = 1000;
  uint32_t settleMs = 250;
};

struct AccessConfig {
  bool enabled = false;
  std::string file;
  std::map<std::string, std::string> macros;
  AccessWatchConfig watch;
  AccessDefaultsConfig defaults;
};

// A selected, explicitly addressed upstream PVA channel.  Local names are
// relative to server.namespace; upstream names are complete device PV names.
struct GatewayPVConfig {
  std::string name;
  std::string upstream;
  std::string server;
  std::vector<std::string> aliases;
  std::optional<AccessAssignment> access;
};

struct GatewayConfig {
  std::vector<GatewayPVConfig> pvs;
  std::string file;
  std::string cacheFile;
  AccessWatchConfig watch;
  // Main configuration only. Manifest input cannot select authorization policy.
  std::map<std::string, AccessAssignment> accessOverrides;
  std::string manifestRevision, manifestFingerprint;
};

struct GatewayManifest {
  std::string revision;
  std::string fingerprint;
  std::vector<GatewayPVConfig> pvs;
};

// A backend gRPC service to expose as RPC PVs. The IOC reflects the service at
// startup and creates one RPC PV per method; it has NO compiled-in knowledge of
// the service's methods or message types (see docs/rpc-forwarding.md). Each PV
// is named  <server.namespace>:<UPPER_SNAKE(MethodName)><suffix>.
struct RpcServiceConfig {
  std::string endpoint;   // gRPC "host:port"
  std::string service;    // fully-qualified, e.g. "bpm.query.v1.BpmQuery"
  std::string suffix;     // appended to each derived PV name (e.g. "_RPC")
  // Shared defaults must match at least one method, and are applied only to
  // methods with that field. Method defaults override shared defaults.
  std::map<std::string, std::string> defaults;
  std::map<std::string, std::map<std::string, std::string>> methodDefaults;
  bool optional = false;
  uint32_t discoveryTimeoutMs = 3000;
  uint32_t timeoutMs = 10000;
  uint32_t retryIntervalMs = 5000;
  std::optional<AccessAssignment> access;
};

using TypedValue = std::variant<
  std::monostate,
  bool,
  int8_t,
  uint8_t,
  int16_t,
  uint16_t,
  int32_t,
  uint32_t,
  int64_t,
  uint64_t,
  float,
  double,
  std::string,
  std::vector<int8_t>,
  std::vector<uint8_t>,
  std::vector<int16_t>,
  std::vector<uint16_t>,
  std::vector<int32_t>,
  std::vector<uint32_t>,
  std::vector<int64_t>,
  std::vector<uint64_t>,
  std::vector<float>,
  std::vector<double>>;

struct PVConfig {
  std::string name;
  std::vector<std::string> aliases;
  PVKind kind = PVKind::Value;
  PrimitiveType type = PrimitiveType::Float64;
  Shape shape = Shape::Scalar;
  RouteConfig read;
  std::optional<RouteConfig> write;
  std::optional<ConfirmConfig> confirm;
  MetadataConfig metadata;
  AlarmConfig alarms;
  std::optional<LinearTransformConfig> transform;
  TypedValue initialValue;
  std::optional<AccessAssignment> access;
  uint64_t maxFrameBytes = 32u * 1024u * 1024u;
  uint32_t maxFrameGap = kDefaultNDArrayMaxFrameGap;
  SourceHealthConfig sourceHealth;
  SourceTimeConfig sourceTime;
};

struct ServerConfig {
  std::string instance;
  std::string nameSpace;
  std::vector<std::string> interfaces;
  std::optional<unsigned short> tcpPort;
  std::optional<unsigned short> udpPort;
  bool autoBeacon = true;
};

enum class RedisReaderMode { Blocking, Keyspace };

struct RedisConfig {
  std::string baseKey;
  std::string host = "127.0.0.1";
  uint16_t port = 6379;
  std::string user;
  std::string password;
  uint16_t workers = 1;
  uint16_t readers = 1;
  RedisReaderMode readerMode = RedisReaderMode::Blocking;
  uint32_t readerProbeMs = 1000;
};

using RedisBackendConfigs = std::map<std::string, RedisConfig>;

struct AlarmStreamConfig {
  std::string backend;
  std::string stream = "acorn:alarms";
};

struct ChannelFinderConfig {
  std::string url;
  std::string owner = "redis-pvxs-ioc";
  std::vector<std::string> tags;
  std::map<std::string, std::string> properties;
};

struct DiscoveryConfig {
  bool enabled = true;
  std::string bindAddress = "0.0.0.0";
  uint16_t udpPort = 5049;
  uint32_t timeoutMs = 20000;
  uint32_t maxHoldoffMs = 10000;
  uint32_t maxRecords = 100000;
  uint64_t maxBytes = 16u * 1024u * 1024u;
};

struct OperationLimitsConfig {
  uint32_t writeWorkers = 4;
  uint32_t queuedWritesPerPV = 16;
  uint64_t queuedWriteBytes = 64u * 1024u * 1024u;
  uint32_t rpcWorkers = 4;
  uint32_t queuedRpcPerMethod = 16;
  uint64_t queuedRpcBytes = 64u * 1024u * 1024u;
  uint64_t maxPayloadBytes = 32u * 1024u * 1024u;
  // Omitted: max(5 seconds, configured confirmation wait + 2 seconds).
  std::optional<uint32_t> operationTimeoutMs;
  uint32_t alarmQueueEntries = 1024;
  uint64_t alarmStateBytes = 64u * 1024u * 1024u;
};

struct AppConfig {
  uint32_t schemaVersion = 1;
  bool legacyInput = true;
  ServerConfig server;
  AccessConfig access;
  RedisBackendConfigs redisBackends;
  AlarmStreamConfig alarms;
  ChannelFinderConfig channelFinder;
  DiscoveryConfig discovery;
  OperationLimitsConfig limits;
  std::vector<PVConfig> pvs;
  std::vector<RpcServiceConfig> rpcServices;
  GatewayConfig pvaGateway;
};

AppConfig loadConfigFile(const std::string& path);
AppConfig loadConfigForDiff(const std::string& path);
bool readGatewayManifestFile(const std::string& path, std::string& text);
AppConfig loadConfigString(const std::string& text);
std::string summarizeConfig(const AppConfig& config);
GatewayManifest loadGatewayManifestString(const std::string& text, const AppConfig& base);
AppConfig withGatewayManifest(const AppConfig& base, const GatewayManifest& manifest);
AccessAssignment gatewayAccess(const AppConfig& config, const GatewayPVConfig& pv,
                               const std::string& exportedName);
std::vector<std::string> fullGatewayNames(const ServerConfig& server, const GatewayPVConfig& pv);

bool isNumericType(PrimitiveType type);
bool isFloatingPointType(PrimitiveType type);
bool isArrayElementTypeSupported(PrimitiveType type);

std::string toString(PrimitiveType type);
std::string toString(Shape shape);
std::string toString(PVKind kind);
std::string toString(DisplayForm form);

bool sameReaderTopology(const PVConfig& lhs, const PVConfig& rhs);
bool sameServerConfig(const ServerConfig& lhs, const ServerConfig& rhs);
bool sameAccessAssignment(const AccessAssignment& lhs, const AccessAssignment& rhs);
bool sameAccessConfig(const AccessConfig& lhs, const AccessConfig& rhs);
bool sameRedisConfig(const RedisConfig& lhs, const RedisConfig& rhs);
bool sameRedisBackends(const RedisBackendConfigs& lhs, const RedisBackendConfigs& rhs);
bool sameAlarmStreamConfig(const AlarmStreamConfig& lhs, const AlarmStreamConfig& rhs);

std::string fullPVName(const ServerConfig& server, const PVConfig& pv);
std::string fullGatewayName(const ServerConfig& server, const GatewayPVConfig& pv);
std::vector<std::string> fullPVNames(const ServerConfig& server, const PVConfig& pv);
std::string adminPVName(const ServerConfig& server, const std::string& suffix);
std::string versionPVName(const ServerConfig& server);
std::string revisionPVName(const ServerConfig& server);
std::vector<std::string> adminPVNames(const ServerConfig& server);
bool sameDiscoveryConfig(const DiscoveryConfig& lhs, const DiscoveryConfig& rhs);
bool sameOperationLimits(const OperationLimitsConfig& lhs, const OperationLimitsConfig& rhs);

}  // namespace redis_pvxs_ioc
