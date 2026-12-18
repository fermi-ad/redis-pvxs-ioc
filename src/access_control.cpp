// ExecOp forwarding requires the complete Timer type from the pinned PVXS API.
#ifndef PVXS_ENABLE_EXPERT_API
#define PVXS_ENABLE_EXPERT_API
#endif
#include "redis_pvxs_ioc/access_control.h"

#include <algorithm>
#include <arpa/inet.h>
#include <cctype>
#include <charconv>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <functional>
#include <future>
#include <iomanip>
#include <map>
#include <mutex>
#include <netdb.h>
#include <optional>
#include <shared_mutex>
#include <sstream>
#include <stdexcept>
#include <unordered_map>
#include <utility>
#include <vector>

#include <asLib.h>
#include <errSymTbl.h>
#include <macLib.h>

#include <pvxs/data.h>
#include <pvxs/source.h>

namespace redis_pvxs_ioc {
namespace {

constexpr uint8_t kRead = 0x01u;
constexpr uint8_t kWrite = 0x02u;
constexpr uint8_t kTrapWrite = 0x04u;
constexpr size_t kMaxRawPolicyBytes = 1024u * 1024u;
constexpr size_t kMaxExpandedPolicyBytes = 4u * 1024u * 1024u;
constexpr auto kHagInterval = std::chrono::seconds(60);

// asInitMem sets a process-wide input pointer before Base takes its lock.
// The public asCheck* macros also read the client directly. Protect both
// against concurrent loads. Never hold this lock during DNS or channel close.
std::mutex baseMutex;

std::string readTextFile(const std::string& path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("cannot open ACF file '" + path + "'");
  }
  input.seekg(0, std::ios::end);
  const auto length = input.tellg();
  if (length < 0) {
    throw std::runtime_error("cannot determine ACF file size for '" + path + "'");
  }
  if (static_cast<uint64_t>(length) > kMaxRawPolicyBytes) {
    throw std::runtime_error("ACF file exceeds the 1 MiB limit: '" + path + "'");
  }
  input.seekg(0, std::ios::beg);
  std::ostringstream stream;
  stream << input.rdbuf();
  if (!input.good() && !input.eof()) {
    throw std::runtime_error("cannot read ACF file '" + path + "'");
  }
  auto result = stream.str();
  if (result.find('\0') != std::string::npos) {
    throw std::runtime_error("ACF file contains a NUL byte: '" + path + "'");
  }
  return result;
}

std::string expandMacros(const std::string& input,
                         const std::map<std::string, std::string>& macros) {
  MAC_HANDLE* handle = nullptr;
  std::vector<const char*> pairs;
  pairs.reserve(macros.size() * 2u + 1u);
  for (const auto& entry : macros) {
    pairs.push_back(entry.first.c_str());
    pairs.push_back(entry.second.c_str());
  }
  pairs.push_back(nullptr);

  if (macCreateHandle(&handle, pairs.data()) != 0 || !handle) {
    throw std::runtime_error("failed to create ACF macro context");
  }

  struct HandleGuard {
    MAC_HANDLE* handle;
    ~HandleGuard() { macDeleteHandle(handle); }
  } guard{handle};

  size_t capacity = std::min(kMaxExpandedPolicyBytes + 1u,
                             std::max<size_t>(input.size() + 1024u, 4096u));
  while (capacity <= kMaxExpandedPolicyBytes + 1u) {
    std::vector<char> output(capacity, '\0');
    const long result = macExpandString(handle, input.c_str(), output.data(), static_cast<long>(output.size()));
    if (result < 0) {
      throw std::runtime_error("ACF contains an undefined macro");
    }
    if (static_cast<size_t>(result) + 1u < output.size()) {
      return std::string(output.data(), static_cast<size_t>(result));
    }
    if (capacity == kMaxExpandedPolicyBytes + 1u) break;
    capacity = std::min(kMaxExpandedPolicyBytes + 1u, capacity * 2u);
  }
  throw std::runtime_error("expanded ACF exceeds supported size");
}

std::string fingerprint(const std::string& text) {
  uint64_t hash = 1469598103934665603ull;
  for (const unsigned char ch : text) {
    hash ^= ch;
    hash *= 1099511628211ull;
  }
  std::ostringstream stream;
  stream << std::hex << std::setfill('0') << std::setw(16) << hash;
  return stream.str();
}

struct Token {
  std::string text;
  size_t line = 1;
  size_t column = 1;
  bool quoted = false;
  size_t offset = 0;
};

std::vector<Token> tokenizeAcf(const std::string& text) {
  std::vector<Token> tokens;
  size_t line = 1;
  size_t column = 1;
  for (size_t index = 0; index < text.size();) {
    const char ch = text[index];
    if (std::isspace(static_cast<unsigned char>(ch))) {
      if (ch == '\n') {
        ++line;
        column = 1;
      } else {
        ++column;
      }
      ++index;
      continue;
    }
    if (ch == '#') {
      while (index < text.size() && text[index] != '\n') {
        ++index;
        ++column;
      }
      continue;
    }
    if (ch == '"') {
      const auto start = index;
      const size_t startLine = line;
      const size_t startColumn = column;
      std::string value;
      ++index;
      ++column;
      bool escaped = false;
      bool closed = false;
      while (index < text.size()) {
        const char current = text[index++];
        ++column;
        if (current == '\n') {
          ++line;
          column = 1;
        }
        if (escaped) {
          value.push_back(current);
          escaped = false;
        } else if (current == '\\') {
          value.push_back(current);  // Base retains escapes in quoted names.
          escaped = true;
        } else if (current == '"') {
          closed = true;
          break;
        } else {
          value.push_back(current);
        }
      }
      if (!closed) {
        std::ostringstream error;
        error << "ACF " << startLine << ":" << startColumn << ": unterminated string";
        throw std::runtime_error(error.str());
      }
      tokens.push_back({value, startLine, startColumn, true, start});
      continue;
    }
    if (ch != '(' && ch != ')' && ch != '{' && ch != '}' && ch != ',') {
      const size_t start = index;
      const size_t startColumn = column;
      while (index < text.size()) {
        const unsigned char current = static_cast<unsigned char>(text[index]);
        if (std::isspace(current) || current == '(' || current == ')' ||
            current == '{' || current == '}' || current == ',' ||
            current == '#' || current == '"') break;
        ++index;
        ++column;
      }
      tokens.push_back({text.substr(start, index - start), line, startColumn, false, start});
      continue;
    }
    if (ch == '(' || ch == ')' || ch == '{' || ch == '}' || ch == ',') {
      tokens.push_back({std::string(1, ch), line, column, false, index});
    }
    ++index;
    ++column;
  }
  return tokens;
}

std::string upper(std::string text) {
  std::transform(text.begin(), text.end(), text.begin(), [](const unsigned char ch) {
    return static_cast<char>(std::toupper(ch));
  });
  return text;
}

[[noreturn]] void acfError(const Token& token, const std::string& message) {
  std::ostringstream error;
  error << "ACF " << token.line << ":" << token.column << ": " << message;
  throw std::runtime_error(error.str());
}

using GroupMembers = std::map<std::string, std::set<std::string>>;

struct HostGroup {
  std::string name;
  size_t begin, end;  // Body span in the expanded operator policy.
  std::set<std::string> addresses, names;
};

struct WriteRule {
  int level;
  bool trap = false;
  std::vector<std::string> users, hosts;
};

struct PreparedPolicy {
  std::string raw, expanded, fingerprint;
  std::set<std::string> groups;
  std::vector<HostGroup> hosts;
  GroupMembers users;
  std::map<std::string, std::vector<WriteRule>> writes;
  bool dynamic = false;
};

std::string ipv4Text(const in_addr& address) {
  char text[INET_ADDRSTRLEN]{};
  return inet_ntop(AF_INET, &address, text, sizeof(text)) ? text : "";
}

std::string resolveHost(const std::string& host) {
  addrinfo hints{};
  hints.ai_family = AF_INET;
  addrinfo* result = nullptr;
  if (getaddrinfo(host.c_str(), nullptr, &hints, &result) != 0 || !result) return {};
  std::unique_ptr<addrinfo, decltype(&freeaddrinfo)> guard(result, &freeaddrinfo);
  // Base uses the first IPv4 result. Do not expand the grant to all records.
  return ipv4Text(reinterpret_cast<const sockaddr_in*>(result->ai_addr)->sin_addr);
}

void addHost(HostGroup& group, const Token& token) {
  auto host = token.text;
  const auto port = host.find(':');
  if (port != std::string::npos) {
    // Like Base, compare only the IP part of a host:port entry.
    unsigned number = 0;
    const auto end = host.data() + host.size();
    const auto parsed = std::from_chars(host.data() + port + 1, end, number);
    if (parsed.ec != std::errc{} || parsed.ptr != end || number > 65535)
      acfError(token, "expected an IPv4 host and optional port");
    host.resize(port);
  }
  if (host.empty() || host.size() > 511u ||
      host.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.") !=
          std::string::npos)
    acfError(token, "invalid HAG host");
  // Preserve Base's decimal octets (including leading zeros) and raw
  // unsigned IPv4 form. Neither form should ever enter the DNS queue.
  if (host.find_first_not_of("0123456789.") == std::string::npos) {
    const bool dotted = host.find('.') != std::string::npos;
    uint32_t address = 0;
    const char* cursor = host.data();
    const auto end = cursor + host.size();
    for (unsigned part = 0; part < (dotted ? 4u : 1u); ++part) {
      uint32_t number = 0;
      const auto parsed = std::from_chars(cursor, end, number);
      if (parsed.ec != std::errc{} || (dotted && number > 255u) ||
          (dotted && part < 3u ? parsed.ptr == end || *parsed.ptr != '.' : parsed.ptr != end))
        acfError(token, "invalid HAG IPv4 address");
      address = (address << 8) | number;
      cursor = parsed.ptr == end ? end : parsed.ptr + 1;
    }
    in_addr numeric{};
    numeric.s_addr = htonl(address);
    group.addresses.insert(ipv4Text(numeric));
  } else {
    group.names.insert(std::move(host));
  }
}

class AcfSubsetParser {
public:
  explicit AcfSubsetParser(PreparedPolicy& policy)
      : policy_(policy), tokens_(tokenizeAcf(policy.expanded)) {}

  std::set<std::string> parse() {
    std::set<std::string> groups;
    while (!done()) {
      rejectDeferred(peek());
      const auto& keyword = peek().text;
      if (keyword == "UAG" || keyword == "HAG") {
        parseNamedList(keyword);
      } else if (keyword == "ASG") {
        const auto group = parseAsg();
        if (!groups.insert(group).second) {
          acfError(tokens_[position_ - 1u], "duplicate ASG '" + group + "'");
        }
      } else {
        acfError(peek(), "unknown top-level construct '" + peek().text + "'");
      }
    }
    groups.insert("DEFAULT");
    return groups;
  }

private:
  bool done() const { return position_ == tokens_.size(); }

  const Token& peek() const {
    if (done()) throw std::runtime_error("ACF: unexpected end of policy");
    return tokens_[position_];
  }

  Token take() {
    const auto result = peek();
    ++position_;
    return result;
  }

  void expect(const std::string& text) {
    if (peek().quoted || peek().text != text) acfError(peek(), "expected '" + text + "'");
    ++position_;
  }

  Token name() {
    const auto result = take();
    if (result.text.empty() || (!result.quoted &&
        (result.text == "(" || result.text == ")" || result.text == "{" ||
         result.text == "}" || result.text == ","))) {
      acfError(result, "expected a name");
    }
    return result;
  }

  void rejectDeferred(const Token& token) const {
    if (token.quoted) return;
    const auto keyword = upper(token.text);
    if (keyword == "CALC" ||
        (keyword.size() == 4u && keyword.rfind("INP", 0u) == 0u &&
         keyword[3] >= 'A' && keyword[3] <= 'U')) {
      acfError(token, keyword + " is outside the supported ACF subset");
    }
  }

  std::vector<std::string> callNames(const std::string& keyword) {
    const auto actual = take();
    rejectDeferred(actual);
    if (actual.quoted || actual.text != keyword) {
      acfError(actual, "expected " + keyword);
    }
    expect("(");
    std::vector<std::string> result{name().text};
    while (peek().text == ",") {
      take();
      result.push_back(name().text);
    }
    expect(")");
    return result;
  }

  std::string definitionName(const std::string& keyword) {
    const auto names = callNames(keyword);
    if (names.size() != 1u) {
      acfError(tokens_[position_ - 1u], keyword + " definitions require exactly one name");
    }
    return names.front();
  }

  void parseNamedList(const std::string& keyword) {
    const auto definition = definitionName(keyword);
    auto& definitions = keyword == "UAG" ? uags_ : hags_;
    if (!definitions.insert(definition).second) {
      acfError(tokens_[position_ - 1u], "duplicate " + keyword + " '" + definition + "'");
    }
    if (keyword == "HAG" && (done() || peek().text != "{")) {
      const auto offset = tokens_[position_ - 1u].offset + 1u;
      policy_.hosts.push_back({definition, offset, offset, {}, {}});
      return;
    }
    HostGroup group{definition, peek().offset, 0u, {}, {}};
    expect("{");
    while (true) {
      const auto member = name();
      if (keyword == "HAG") addHost(group, member);
      else policy_.users[definition].insert(member.text);
      if (peek().text == "}") break;
      expect(",");
    }
    group.end = peek().offset + 1u;
    expect("}");
    if (keyword == "HAG") {
      if (!group.names.empty()) policy_.dynamic = true;
      policy_.hosts.emplace_back(std::move(group));
    }
  }

  std::string parseAsg() {
    const auto group = definitionName("ASG");
    expect("{");
    if (peek().text == "}") acfError(peek(), "empty ASG body");
    while (peek().text != "}") parseRule(group);
    expect("}");
    return group;
  }

  void parseRule(const std::string& group) {
    const auto rule = take();
    rejectDeferred(rule);
    if (rule.quoted || rule.text != "RULE") {
      acfError(rule, "only RULE is supported inside ASG");
    }
    expect("(");
    const auto level = name();
    if (level.quoted || (level.text != "0" && level.text != "1")) {
      acfError(level, "RULE access level must be 0 or 1");
    }
    expect(",");
    const auto permission = name();
    const auto permissionName = permission.quoted ? std::string{} : permission.text;
    if (permissionName != "NONE" && permissionName != "READ" && permissionName != "WRITE") {
      acfError(permission, "RULE permission must be NONE, READ, or WRITE");
    }
    WriteRule write{level.text == "0" ? 0 : 1, false, {}, {}};
    if (peek().text == ",") {
      take();
      const auto trap = name();
      const auto trapName = trap.quoted ? std::string{} : trap.text;
      if (trapName != "TRAPWRITE" && trapName != "NOTRAPWRITE") {
        acfError(trap, "RULE option must be TRAPWRITE or NOTRAPWRITE");
      }
      write.trap = trapName == "TRAPWRITE";
    }
    expect(")");
    if (!done() && peek().text == "{") {
      expect("{");
      if (peek().text == "}") acfError(peek(), "empty RULE body");
      while (peek().text != "}") {
        rejectDeferred(peek());
        const auto condition = peek().text;
        if (condition != "UAG" && condition != "HAG") {
          acfError(peek(), "only UAG and HAG conditions are supported in RULE");
        }
        const auto token = peek();
        const auto& definitions = condition == "UAG" ? uags_ : hags_;
        for (const auto& referenced : callNames(condition)) {
          if (!definitions.count(referenced))
            acfError(token, condition + " references undefined group '" + referenced + "'");
          (condition == "UAG" ? write.users : write.hosts).push_back(referenced);
        }
      }
      expect("}");
    }
    if (permissionName == "WRITE") policy_.writes[group].push_back(std::move(write));
  }

  PreparedPolicy& policy_;
  std::vector<Token> tokens_;
  size_t position_ = 0u;
  std::set<std::string> uags_;
  std::set<std::string> hags_;
};

PreparedPolicy preparePolicy(const AccessConfig& config,
                             const std::set<std::string>& requiredAsgs) {
  PreparedPolicy prepared;
  prepared.raw = config.file.empty() ? "ASG(DEFAULT) { RULE(0, READ) }\n" : readTextFile(config.file);
  prepared.expanded = expandMacros(prepared.raw, config.macros);
  prepared.groups = AcfSubsetParser(prepared).parse();
  for (const auto& asg : requiredAsgs) {
    if (prepared.groups.count(asg) == 0u) {
      throw std::runtime_error("ACF does not define required ASG '" + asg + "'");
    }
  }
  prepared.fingerprint = fingerprint(prepared.expanded);
  return prepared;
}

struct ResolvedPolicy {
  std::shared_ptr<const PreparedPolicy> source;
  std::string effective;
  GroupMembers hosts;
  std::set<std::string> unresolved;

  // Only Base grants access. For an identity it authorized, retrieve the
  // first matching WRITE rule's audit option without reading private fields.
  bool trapWrite(const AccessAssignment& assignment, const std::string& user,
                 const std::string& host) const {
    const auto matches = [](const std::vector<std::string>& names, const GroupMembers& groups,
                            const std::string& value) {
      return names.empty() || std::any_of(names.begin(), names.end(), [&](const auto& name) {
        const auto group = groups.find(name);
        return group != groups.end() && group->second.count(value) != 0;
      });
    };
    const auto rules = source->writes.find(assignment.asg);
    if (rules != source->writes.end()) {
      for (const auto& rule : rules->second) {
        if (assignment.asl <= rule.level && matches(rule.users, source->users, user) &&
            matches(rule.hosts, hosts, host)) return rule.trap;
      }
    }
    return true; // Preserve audit coverage if Base reports an unexpected grant.
  }
};

using PolicyPtr = std::shared_ptr<const ResolvedPolicy>;
using CancelLookup = std::shared_ptr<std::atomic<bool>>;

PolicyPtr resolvePolicy(std::shared_ptr<const PreparedPolicy> policy,
                        const AccessController::HostResolver& resolver,
                        const CancelLookup& cancelled = {}) {
  auto result = std::make_shared<ResolvedPolicy>();
  result->source = policy;
  std::map<std::string, std::string> answers;
  size_t offset = 0;
  for (const auto& group : policy->hosts) {
    if (cancelled && cancelled->load()) return {};
    auto& members = result->hosts[group.name];
    members = group.addresses;
    for (const auto& name : group.names) {
      const auto inserted = answers.try_emplace(name);
      auto& address = inserted.first->second;
      if (inserted.second) {
        if (cancelled && cancelled->load()) return {};
        try { address = resolver(name); }
        catch (const std::exception&) { address.clear(); }
        if (cancelled && cancelled->load()) return {};
        in_addr numeric{};
        if (inet_pton(AF_INET, address.c_str(), &numeric) != 1 || address != ipv4Text(numeric)) {
          address.clear();
          result->unresolved.insert(name);
        }
      }
      if (!address.empty()) members.insert(address);
    }
    // Rewrite only the parsed HAG definition body. The bare header declares
    // an empty group in Base. Removing the RULE condition would grant access.
    result->effective.append(policy->expanded, offset, group.begin - offset);
    if (!members.empty()) {
      for (const auto& address : members) {
        result->effective += (address == *members.begin() ? '{' : ',');
        result->effective += address;
      }
      result->effective += '}';
    }
    offset = group.end;
  }
  result->effective.append(policy->expanded, offset);
  return result;
}

PolicyPtr loadPolicy(const AccessConfig& config, const std::set<std::string>& requiredAsgs,
                     const AccessController::HostResolver& resolver) {
  return resolvePolicy(std::make_shared<PreparedPolicy>(preparePolicy(config, requiredAsgs)), resolver);
}

std::string clientHost(const std::string& peer) {
  std::string host = peer;
  if (!host.empty() && host.front() == '[') {
    const auto end = host.find(']');
    if (end != std::string::npos) host = host.substr(1u, end - 1u);
  } else {
    const auto colon = host.rfind(':');
    if (colon != std::string::npos && host.find(':') == colon) host.resize(colon);
  }
  const std::string mapped = "::ffff:";
  if (host.rfind(mapped, 0u) == 0u) host.erase(0u, mapped.size());
  return host;
}

std::vector<std::string> clientUsers(const pvxs::server::ClientCredentials& credentials) {
  // Base and the system role lookup accept C strings. Reject an identity
  // that would be truncated before either lookup.
  if (credentials.account.find('\0') != std::string::npos ||
      credentials.method.find('\0') != std::string::npos ||
      credentials.peer.find('\0') != std::string::npos) return {};
  std::vector<std::string> users;
  if (credentials.method == "ca") {
    const auto slash = credentials.account.find_last_of('/');
    users.push_back(slash == std::string::npos ? credentials.account : credentials.account.substr(slash + 1u));
  } else {
    users.push_back(credentials.method + "/" + credentials.account);
  }
  for (const auto& role : credentials.roles()) {
    if (role.find('\0') != std::string::npos) return {};
    users.push_back("role/" + role);
  }
  return users;
}

class BoundedStreamBuffer final : public std::streambuf {
public:
  explicit BoundedStreamBuffer(const size_t limit) : limit_(limit) { output_.reserve(limit); }

  std::string result() const { return output_ + (truncated_ ? "..." : ""); }

protected:
  std::streamsize xsputn(const char* data, const std::streamsize count) override {
    const auto available = limit_ - output_.size();
    const auto copied = std::min<size_t>(available, static_cast<size_t>(count));
    output_.append(data, copied);
    if (copied != static_cast<size_t>(count)) truncated_ = true;
    return count;
  }

  int overflow(const int ch) override {
    if (ch == traits_type::eof()) return traits_type::not_eof(ch);
    if (output_.size() < limit_) output_.push_back(static_cast<char>(ch));
    else truncated_ = true;
    return ch;
  }

private:
  size_t limit_;
  std::string output_;
  bool truncated_ = false;
};

std::string valuePreview(const pvxs::Value& value) {
  BoundedStreamBuffer buffer(256u);
  std::ostream stream(&buffer);
  stream << value.format().arrayLimit(8u);
  auto result = buffer.result();
  std::replace(result.begin(), result.end(), '\n', ' ');
  std::replace(result.begin(), result.end(), '\r', ' ');
  return result;
}

std::string auditTimestamp() {
  const auto now = std::chrono::system_clock::now();
  const auto seconds = std::chrono::system_clock::to_time_t(now);
  std::tm utc{};
#ifdef _WIN32
  gmtime_s(&utc, &seconds);
#else
  gmtime_r(&seconds, &utc);
#endif
  const auto millis = std::chrono::duration_cast<std::chrono::milliseconds>(
      now.time_since_epoch()).count() % 1000;
  std::ostringstream stream;
  stream << std::put_time(&utc, "%Y-%m-%dT%H:%M:%S") << '.'
         << std::setfill('0') << std::setw(3) << millis << 'Z';
  return stream.str();
}

std::string auditField(const std::string& input) {
  auto result = input.substr(0, 256);
  for (auto& ch : result) if (static_cast<unsigned char>(ch) < 32 || ch == 127 || ch == '"' || ch == '\\') ch = '?';
  if (input.size() > 256) result += "...";
  return result;
}

class AccessMember;
class ChannelState;

struct CloseHandle {
  std::mutex mutex;
  std::weak_ptr<pvxs::server::ChannelControl> channel;

  void close() {
    std::shared_ptr<pvxs::server::ChannelControl> current;
    {
      std::lock_guard<std::mutex> guard(mutex);
      current = channel.lock();
    }
    if (current) current->close();
  }
};

}  // namespace

struct AccessController::Impl : public std::enable_shared_from_this<AccessController::Impl> {
  Impl(AccessConfig initial, HostResolver resolve)
      : config(std::move(initial)), registry(std::make_shared<PVRegistry>()),
        resolver(std::move(resolve)) {}

  AccessConfig config;
  mutable std::mutex mutex;
  std::mutex reloadMutex;
  std::shared_mutex writeGate;
  std::shared_ptr<PVRegistry> registry;
  std::unordered_map<std::string, std::shared_ptr<AccessMember>> members;
  std::vector<std::weak_ptr<ChannelState>> dirty;
  std::atomic<bool> recomputeNeeded{false};
  std::atomic<uint64_t> generation{0};
  std::atomic<uint64_t> activeClients{0};
  std::atomic<uint64_t> deniedReads{0};
  std::atomic<uint64_t> deniedWrites{0};
  std::atomic<uint64_t> rightsChanges{0};
  std::atomic<uint64_t> authorizedOperations{0}, operationsInFlight{0};
  std::atomic<uint64_t> operationsSucceeded{0}, operationsFailed{0};
  std::atomic<uint64_t> operationsCancelled{0}, operationsAbandoned{0}, operationsDenied{0};
  std::atomic<uint64_t> denialLogsSuppressed{0};
  std::string lastStatus = "initializing";
  std::string lastError;
  const HostResolver resolver;
  PolicyPtr active;
  // Serialized by reloadMutex. The internal revision never rolls back.
  uint64_t revision = 0, resolvingRevision = 0;
  std::future<PolicyPtr> resolving;
  CancelLookup cancelLookup;
  std::chrono::steady_clock::time_point nextLookup{};
  std::atomic<uint64_t> hagRefreshes{0}, hagChanges{0};
  AccessConfig previousConfig;
  std::set<std::string> previousConfiguredAsgs;
  std::shared_ptr<const PreparedPolicy> previousPolicy;
  uint64_t previousGeneration = 0u;
  std::string watchStatus = "disabled";
  std::string pendingTrigger;
  std::chrono::steady_clock::time_point lastMaintenance{};
  std::chrono::steady_clock::time_point lastWatchPoll{};
  std::chrono::steady_clock::time_point watchCandidateSince{};
  std::string watchCandidateRaw;
  std::string watchLastAttemptRaw;
  bool watchMissingReported = false;
  std::set<std::string> configuredAsgs;

  bool install(const PolicyPtr& policy, std::string& error, std::optional<uint64_t> newGeneration);
  void refreshHosts(std::chrono::steady_clock::time_point now);
  bool reloadLocked(const std::string& trigger,
                    const AccessConfig& configSnapshot,
                    const std::set<std::string>& requiredAsgs,
                    std::string& error);
  void markDirty(const std::weak_ptr<ChannelState>& state);
  void drainDirty();
  void collectClientsLocked(std::vector<std::shared_ptr<ChannelState>>& live);
  void recomputeAllClients();
  // id is the admitted operation's audit id for a dispatch-time denial; zero
  // for requests refused at admission, which were never assigned one.
  void recordDenied(const ChannelState& state, bool write, const pvxs::Value* value,
                    const char* operation = "put", uint64_t id = 0);
  void recordAudit(const ChannelState& state, uint64_t id, const char* operation,
                   const char* phase, const char* result, const pvxs::Value* value = nullptr) noexcept;
};

namespace {

class AccessMember {
public:
  explicit AccessMember(AccessAssignment value) : assignment(std::move(value)) {
    std::lock_guard<std::mutex> guard(baseMutex);
    if (asAddMember(&member, assignment.asg.c_str()) != 0 || !member) {
      throw std::runtime_error("failed to add access member for ASG '" + assignment.asg + "'");
    }
  }

  ~AccessMember() {
    if (member) {
      std::lock_guard<std::mutex> guard(baseMutex);
      const auto status = asRemoveMember(&member);
      if (status != 0) {
        std::fprintf(stderr, "[redis-pvxs-ioc] access member cleanup failed for ASG %s: %s\n",
                     assignment.asg.c_str(), errSymMsg(status));
      }
    }
  }

  void addClient(const std::shared_ptr<ChannelState>& state) {
    std::lock_guard<std::mutex> guard(mutex);
    clients.erase(std::remove_if(clients.begin(), clients.end(),
                                 [](const auto& prior) { return prior.expired(); }), clients.end());
    clients.emplace_back(state);
  }

  void appendClients(std::vector<std::shared_ptr<ChannelState>>& live) {
    std::lock_guard<std::mutex> guard(mutex);
    for (auto it = clients.begin(); it != clients.end();) {
      if (auto state = it->lock()) {
        live.emplace_back(std::move(state));
        ++it;
      } else {
        it = clients.erase(it);
      }
    }
  }

  AccessAssignment assignment;
  ASMEMBERPVT member = nullptr;
  std::mutex mutex;
  std::vector<std::weak_ptr<ChannelState>> clients;
};

class ChannelState : public std::enable_shared_from_this<ChannelState> {
public:
  ChannelState(AccessController::Impl& owner,
               std::shared_ptr<AccessMember> accessMember,
               std::string channelName,
               const pvxs::server::ClientCredentials& credentials)
      : lifetime(owner.shared_from_this()), owner(owner), member(std::move(accessMember)), name(std::move(channelName)), peer(credentials.peer),
        host(clientHost(credentials.peer)), method(credentials.method), account(credentials.account),
        users(clientUsers(credentials)), closer(std::make_shared<CloseHandle>()) {}

  ~ChannelState() {
    std::lock_guard<std::mutex> guard(baseMutex);
    for (auto& client : clients) {
      if (client) asRemoveClient(&client);
    }
    if (counted) owner.activeClients.fetch_sub(1u, std::memory_order_relaxed);
  }

  void initialize() {
    std::lock_guard<std::mutex> guard(baseMutex);
    clients.resize(users.size(), nullptr);
    for (size_t index = 0; index < users.size(); ++index) {
      if (asAddClient(&clients[index], member->member, member->assignment.asl,
                      users[index].c_str(), host.data()) != 0 || !clients[index]) {
        throw std::runtime_error("failed to add access client");
      }
    }
    for (auto client : clients) {
      asPutClientPvt(client, this);
      if (asRegisterClientCallback(client, &ChannelState::accessChanged) != 0) {
        throw std::runtime_error("failed to register access callback");
      }
    }
    recomputeLocked();
    initialized.store(true, std::memory_order_release);
    member->addClient(shared_from_this());
    owner.activeClients.fetch_add(1u, std::memory_order_relaxed);
    counted = true;
  }

  uint8_t loadRights() const { return rights.load(std::memory_order_acquire); }
  std::pair<uint8_t, uint64_t> admission() {
    std::shared_lock<std::shared_mutex> policy(owner.writeGate);
    std::lock_guard<std::mutex> fence(dispatchFence);
    return {rights.load(std::memory_order_acquire), rightsEpoch.load(std::memory_order_acquire)};
  }

  uint8_t calculateRightsLocked(const ResolvedPolicy& policy) const {
    uint8_t next = 0u;
    for (size_t index = 0; index < clients.size(); ++index) {
      const auto client = clients[index];
      if (asCheckGet(client)) next |= kRead;
      if (asCheckPut(client)) {
        next |= kWrite;
        if (policy.trapWrite(member->assignment, users[index], host)) next |= kTrapWrite;
      }
    }
    return next;
  }

  // Base calls accessChanged for a grant change only. A different WRITE
  // rule can change the audit option while retaining the same grant.
  // Both writeGate and baseMutex are held until publication completes.
  void refreshAuditLocked(const ResolvedPolicy& policy) {
    const auto current = loadRights();
    if (!(current & kWrite)) return; // A callback already invalidated changed grants.
    const auto next = calculateRightsLocked(policy);
    if (current == next) return;
    std::lock_guard<std::mutex> fence(dispatchFence);
    rightsBeforeChange.store(current, std::memory_order_release);
    rights.store(next, std::memory_order_release);
    ++rightsEpoch;
    owner.recomputeNeeded = true; // Retry deferred channel close if cleanup is interrupted.
  }

  bool recomputeLocked() {
    const auto next = calculateRightsLocked(*owner.active);
    uint8_t current;
    {
      std::lock_guard<std::mutex> fence(dispatchFence);
      current = rights.exchange(next, std::memory_order_acq_rel);
      if (current != next) ++rightsEpoch;
    }
    dirty.store(false, std::memory_order_release);
    const auto callbackPrior = rightsBeforeChange.exchange(0u, std::memory_order_acq_rel);
    const auto prior = callbackPrior != 0u ? callbackPrior : current;
    return prior != next;
  }

  void recompute() {
    {
      std::lock_guard<std::mutex> guard(baseMutex);
      if (!recomputeLocked()) return;
    }
    owner.rightsChanges.fetch_add(1u, std::memory_order_relaxed);
    closer->close();
  }

  static void accessChanged(ASCLIENTPVT client, asClientStatus status) {
    if (status != asClientCOAR) return;
    auto* self = static_cast<ChannelState*>(asGetClientPvt(client));
    if (!self) return;
    uint8_t prior;
    {
      std::lock_guard<std::mutex> fence(self->dispatchFence);
      prior = self->rights.exchange(0u, std::memory_order_acq_rel);
      ++self->rightsEpoch;
    }
    self->rightsBeforeChange.fetch_or(prior, std::memory_order_acq_rel);
    if (!self->initialized.load(std::memory_order_acquire)) return;
    if (!self->dirty.exchange(true, std::memory_order_acq_rel)) {
      try {
        self->owner.markDirty(self->weak_from_this());
      } catch (...) {
        // Never unwind a C access-library callback after policy activation.
        self->owner.recomputeNeeded = true;
      }
    }
  }

  std::shared_ptr<AccessController::Impl> lifetime;
  AccessController::Impl& owner;
  std::shared_ptr<AccessMember> member;
  std::string name;
  std::string peer;
  std::string host;
  std::string method;
  std::string account;
  std::vector<std::string> users;
  std::vector<ASCLIENTPVT> clients;
  std::shared_ptr<CloseHandle> closer;
  std::atomic<uint8_t> rights{0u};
  std::mutex dispatchFence;
  std::atomic<uint64_t> rightsEpoch{0};
  // Fixed-size throttling state expires with this live channel. Never retain
  // historical PV/peer keys (a new TCP port used to grow that map indefinitely).
  mutable std::atomic<int64_t> lastDeniedReadMs{0}, lastDeniedWriteMs{0};
  std::atomic<uint8_t> rightsBeforeChange{0u};
  std::atomic<bool> dirty{false};
  std::atomic<bool> initialized{false};
  bool counted = false;
};

struct AccessOperation {
  std::shared_ptr<ChannelState> state;
  const char* operation;
  const bool trap;
  uint64_t id;
  std::atomic<bool> done{false};
  AccessOperation(std::shared_ptr<ChannelState> channel, const char* kind, bool audited,
                   const pvxs::Value& value)
      : state(std::move(channel)), operation(kind), trap(audited), id(++state->owner.authorizedOperations) {
    ++state->owner.operationsInFlight;
    if (trap) state->owner.recordAudit(*state, id, operation, "authorization", "allowed",
                                      std::strcmp(operation, "rpc") == 0 ? nullptr : &value);
  }
  ~AccessOperation() { finish("abandoned"); }
  void finish(const char* outcome) noexcept {
    if (claim()) complete(outcome);
  }
  // Exactly one caller wins the right to record this operation's completion.
  bool claim() noexcept { return !done.exchange(true); }
  void complete(const char* outcome) noexcept {
    auto& owner = state->owner;
    --owner.operationsInFlight;
    if (std::strcmp(outcome, "success") == 0) ++owner.operationsSucceeded;
    else if (std::strcmp(outcome, "error") == 0) ++owner.operationsFailed;
    else if (std::strcmp(outcome, "cancelled") == 0) ++owner.operationsCancelled;
    else if (std::strcmp(outcome, "denied") == 0) ++owner.operationsDenied;
    else ++owner.operationsAbandoned;
    if (trap) owner.recordAudit(*state, id, operation, "completion", outcome);
  }
};

class AuthorizedExecOp final : public pvxs::server::ExecOp, public OperationAuthorization {
public:
  AuthorizedExecOp(std::unique_ptr<pvxs::server::ExecOp> target, std::shared_ptr<ChannelState> state,
                   const char* operation, bool trap, const pvxs::Value& value, uint64_t admittedEpoch)
      : ExecOp(target->name(), target->credentials(), target->op(), target->pvRequest()),
        target_(std::move(target)), state_(std::move(state)),
        audit_(std::make_shared<AccessOperation>(state_, operation, trap, value)),
        admittedEpoch_(admittedEpoch) {
    auto audit = audit_;
    target_->onCancel([audit] { audit->finish("cancelled"); });
  }
  ~AuthorizedExecOp() override { audit_->finish("abandoned"); }
  void reply() override { target_->reply(); audit_->finish("success"); }
  void reply(const pvxs::RemoteStatus& status) override { target_->reply(status); audit_->finish("success"); }
  void reply(const pvxs::Value& value, const pvxs::RemoteStatus& status) override { target_->reply(value, status); audit_->finish("success"); }
  void reply(const pvxs::Value& value) override { target_->reply(value); audit_->finish("success"); }
  void replyLength(uint64_t length, const pvxs::RemoteStatus& status = {}) {
    static_cast<pvxs::server::ProxyExecOp&>(*target_).replyLength(length, status);
    audit_->finish("success");
  }
  void error(const std::string& message) override { target_->error(message); audit_->finish("error"); }
  void error(const pvxs::RemoteStatus& status) override { target_->error(status); audit_->finish("error"); }
  void logRemote(pvxs::Level level, const std::string& message) override { target_->logRemote(level, message); }
  void onCancel(std::function<void()>&& fn) override {
    auto audit = audit_;
    target_->onCancel([audit, fn = std::move(fn)] { audit->finish("cancelled"); if (fn) fn(); });
  }
  bool authorized(const pvxs::Value& value) override {
    const auto snapshot = state_->admission();
    if ((snapshot.first & kWrite) != 0u && snapshot.second == admittedEpoch_)
      return authorizeWriteDispatch(*target_, value);
    // Rights changed after admission. Record the refusal under the admitted
    // audit id so it is not mistaken for a later backend error, then close the
    // operation as denied; the caller's PVA error reply cannot reclassify it.
    // If a cancellation completed the operation first, the denial did not
    // decide its outcome, so record it like an admission denial instead of
    // appending a record after that operation's completion.
    const bool open = audit_->claim();
    state_->owner.recordDenied(*state_, true, std::strcmp(audit_->operation, "rpc") == 0 ? nullptr : &value,
                               audit_->operation, open && audit_->trap ? audit_->id : 0);
    if (open) audit_->complete("denied");
    return false;
  }
  bool commit(const std::function<bool()>& action) noexcept override {
    std::shared_lock<std::shared_mutex> policy(state_->owner.writeGate, std::try_to_lock);
    if (!policy.owns_lock()) return false;
    std::unique_lock<std::mutex> fence(state_->dispatchFence, std::try_to_lock);
    return fence.owns_lock() && state_->rightsEpoch.load(std::memory_order_acquire) == admittedEpoch_ &&
        (state_->loadRights() & kWrite) != 0u && authorizeWriteCommit(*target_, action);
  }
private:
  pvxs::Timer _timerOneShot(double delay, std::function<void()>&& fn) override {
#ifdef PVXS_EXPERT_API_ENABLED
    return target_->timerOneShot(delay, std::move(fn));
#else
    (void)delay; (void)fn;
    throw std::logic_error("PVXS expert timer API is unavailable");
#endif
  }
  std::unique_ptr<pvxs::server::ExecOp> target_;
  std::shared_ptr<ChannelState> state_;
  std::shared_ptr<AccessOperation> audit_;
  const uint64_t admittedEpoch_;
};

bool processingRequest(const pvxs::Value& request) {
  const auto field = request["record._options.process"];
  if (!field) return false;
  std::string text;
  if (field.as(text)) return text != "false" && text != "0";
  bool value = false;
  return !field.as(value) || value;
}

class AuthorizedProxyExec final : public pvxs::server::ProxyExecOp, public OperationAuthorization {
public:
  AuthorizedProxyExec(std::unique_ptr<pvxs::server::ProxyExecOp> target, std::shared_ptr<ChannelState> state,
                      bool trap, const pvxs::Value& value, uint64_t admittedEpoch)
      : ProxyExecOp(target->name(), target->credentials(), target->kind(), target->action(), target->pvRequest()),
        secured_(std::make_unique<AuthorizedExecOp>(std::move(target), std::move(state), "proxy", trap, value, admittedEpoch)) {}
  void reply() override { secured_->reply(); }
  void reply(const pvxs::RemoteStatus& status) override { secured_->reply(status); }
  void reply(const pvxs::Value& value, const pvxs::RemoteStatus& status) override { secured_->reply(value, status); }
  void reply(const pvxs::Value& value) override { secured_->reply(value); }
  void replyLength(uint64_t length) override { secured_->replyLength(length); }
  void replyLength(uint64_t length, const pvxs::RemoteStatus& status) override { secured_->replyLength(length, status); }
  void error(const std::string& message) override { secured_->error(message); }
  void error(const pvxs::RemoteStatus& status) override { secured_->error(status); }
  void logRemote(pvxs::Level level, const std::string& message) override { secured_->logRemote(level, message); }
  void onCancel(std::function<void()>&& fn) override { secured_->onCancel(std::move(fn)); }
  bool authorized(const pvxs::Value& value) override { return secured_->authorized(value); }
  bool commit(const std::function<bool()>& action) noexcept override { return secured_->commit(action); }
private:
  pvxs::Timer _timerOneShot(double delay, std::function<void()>&& fn) override { return secured_->timerOneShot(delay, std::move(fn)); }
  std::unique_ptr<AuthorizedExecOp> secured_;
};

class AuthorizedProxySetup final : public pvxs::server::ProxySetupOp {
public:
  AuthorizedProxySetup(std::unique_ptr<pvxs::server::ProxySetupOp> target, std::shared_ptr<ChannelState> state)
      : ProxySetupOp(target->name(), target->credentials(), target->kind(), target->pvRequest()),
        target_(std::move(target)), state_(std::move(state)) {}
  void connect(const pvxs::ProxyPrototype& type) override { target_->connect(type); }
  void connect(const pvxs::ProxyPrototype& type, const pvxs::RemoteStatus& status) override { target_->connect(type, status); }
  void error(const std::string& message) override { target_->error(message); }
  void error(const pvxs::RemoteStatus& status) override { target_->error(status); }
  void logRemote(pvxs::Level level, const std::string& message) override { target_->logRemote(level, message); }
  void onClose(std::function<void(const std::string&)>&& fn) override { target_->onClose(std::move(fn)); }
  void onExec(std::function<void(std::unique_ptr<pvxs::server::ProxyExecOp>&&, pvxs::ProxyRequest&&)>&& fn) override {
    auto state = state_;
    target_->onExec([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ProxyExecOp>&& op, pvxs::ProxyRequest&& request) {
      const auto admitted = state->admission();
      const auto rights = admitted.first;
      const bool write = request.mutating();
      if ((rights & (write ? kWrite : kRead)) == 0u) {
        state->owner.recordDenied(*state, write, write ? &request.value : nullptr, "proxy");
        op->error("access denied"); return;
      }
      if (write) fn(std::make_unique<AuthorizedProxyExec>(std::move(op), state, (rights & kTrapWrite) != 0u, request.value, admitted.second), std::move(request));
      else fn(std::move(op), std::move(request));
    });
  }
private:
  std::unique_ptr<pvxs::server::ProxySetupOp> target_;
  std::shared_ptr<ChannelState> state_;
};

class AuthorizedConnectOp final : public pvxs::server::ConnectOp {
public:
  AuthorizedConnectOp(std::unique_ptr<pvxs::server::ConnectOp> target,
                      std::shared_ptr<ChannelState> state)
      : ConnectOp(target->name(), target->credentials(), target->op(), target->pvRequest(), target->subField()),
        target_(std::move(target)), state_(std::move(state)) {}

  void connect(const pvxs::Value& prototype) override { connect(prototype, pvxs::RemoteStatus{}); }
  void connect(const pvxs::Value& prototype, const pvxs::RemoteStatus& status) override {
    // GET_FIELD is a one-shot ConnectOp and never invokes onGet().  Enforce
    // READ here for that operation while leaving GET/PUT setup alone so their
    // execution paths retain the single cached-rights load.
    if (op() == pvxs::server::OpBase::Info && (state_->loadRights() & kRead) == 0u) {
      state_->owner.recordDenied(*state_, false, nullptr);
      target_->error("access denied");
      return;
    }
    target_->connect(prototype, status);
  }

  void error(const std::string& message) override { target_->error(message); }
  void error(const pvxs::RemoteStatus& status) override { target_->error(status); }
  void logRemote(pvxs::Level level, const std::string& message) override { target_->logRemote(level, message); }
  void onClose(std::function<void(const std::string&)>&& fn) override { target_->onClose(std::move(fn)); }

  void onGet(std::function<void(std::unique_ptr<pvxs::server::ExecOp>&&)>&& fn) override {
    auto state = state_;
    target_->onGet([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ExecOp>&& op) mutable {
      if ((state->loadRights() & kRead) == 0u) {
        state->owner.recordDenied(*state, false, nullptr);
        op->error("access denied");
        return;
      }
      if (processingRequest(op->pvRequest())) {
        const auto admitted = state->admission();
      const auto rights = admitted.first;
        if ((rights & kWrite) == 0u) {
          state->owner.recordDenied(*state, true, nullptr, "get-process");
          op->error("access denied"); return;
        }
        fn(std::make_unique<AuthorizedExecOp>(std::move(op), state, "get-process", (rights & kTrapWrite) != 0u, pvxs::Value{}, admitted.second));
      } else fn(std::move(op));
    });
  }

  void onPut(std::function<void(std::unique_ptr<pvxs::server::ExecOp>&&, pvxs::Value&&)>&& fn) override {
    auto state = state_;
    target_->onPut([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ExecOp>&& op,
                                               pvxs::Value&& value) mutable {
      const auto admitted = state->admission();
      const auto rights = admitted.first;
      if ((rights & kWrite) == 0u) {
        state->owner.recordDenied(*state, true, &value);
        op->error("access denied");
        return;
      }
      auto secured = std::make_unique<AuthorizedExecOp>(std::move(op), state, "put", (rights & kTrapWrite) != 0u, value, admitted.second);
      fn(std::move(secured), std::move(value));
    });
  }

private:
  std::unique_ptr<pvxs::server::ConnectOp> target_;
  std::shared_ptr<ChannelState> state_;
};

class AuthorizedChannelControl final : public pvxs::server::ChannelControl {
public:
  AuthorizedChannelControl(std::unique_ptr<pvxs::server::ChannelControl> target,
                           std::shared_ptr<ChannelState> state)
      : ChannelControl(target->name(), target->credentials(), target->op()),
        target_(std::move(target)), state_(std::move(state)) {
    std::lock_guard<std::mutex> guard(state_->closer->mutex);
    state_->closer->channel = target_;
  }

  ~AuthorizedChannelControl() override {
    std::lock_guard<std::mutex> guard(state_->closer->mutex);
    state_->closer->channel.reset();
  }

  void onOp(std::function<void(std::unique_ptr<pvxs::server::ConnectOp>&&)>&& fn) override {
    auto state = state_;
    target_->onOp([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ConnectOp>&& op) mutable {
      fn(std::make_unique<AuthorizedConnectOp>(std::move(op), state));
    });
  }

  void onProxy(std::function<void(std::unique_ptr<pvxs::server::ProxySetupOp>&&)>&& fn) override {
    auto state = state_;
    target_->onProxy([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ProxySetupOp>&& op) {
      fn(std::make_unique<AuthorizedProxySetup>(std::move(op), state));
    });
  }
  void onRPC(std::function<void(std::unique_ptr<pvxs::server::ExecOp>&&, pvxs::Value&&)>&& fn) override {
    auto state = state_;
    target_->onRPC([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::ExecOp>&& op,
                                               pvxs::Value&& value) mutable {
      const auto admitted = state->admission();
      const auto rights = admitted.first;
      if ((rights & kWrite) == 0u) {
        state->owner.recordDenied(*state, true, nullptr, "rpc");
        op->error("access denied");
        return;
      }
      auto secured = std::make_unique<AuthorizedExecOp>(std::move(op), state, "rpc", (rights & kTrapWrite) != 0u, value, admitted.second);
      fn(std::move(secured), std::move(value));
    });
  }

  void onSubscribe(std::function<void(std::unique_ptr<pvxs::server::MonitorSetupOp>&&)>&& fn) override {
    auto state = state_;
    target_->onSubscribe([state, fn = std::move(fn)](std::unique_ptr<pvxs::server::MonitorSetupOp>&& op) mutable {
      if ((state->loadRights() & kRead) == 0u) {
        state->owner.recordDenied(*state, false, nullptr);
        op->error("access denied");
        return;
      }
      fn(std::move(op));
    });
  }

  void onClose(std::function<void(const std::string&)>&& fn) override { target_->onClose(std::move(fn)); }
  void close() override { target_->close(); }
  void closeAsync() override { target_->closeAsync(); }

private:
  void _updateInfo(const std::shared_ptr<const pvxs::server::ReportInfo>& info) override {
#ifdef PVXS_EXPERT_API_ENABLED
    target_->updateInfo(info);
#else
    (void)info;
#endif
  }

  std::shared_ptr<pvxs::server::ChannelControl> target_;
  std::shared_ptr<ChannelState> state_;
};


}  // namespace

bool authorizeWriteDispatch(pvxs::server::ExecOp& operation, const pvxs::Value& value) {
  auto* authorized = dynamic_cast<OperationAuthorization*>(&operation);
  return !authorized || authorized->authorized(value);
}
bool authorizeWriteCommit(pvxs::server::ExecOp& operation,
                          const std::function<bool()>& action) noexcept {
  auto* authorized = dynamic_cast<OperationAuthorization*>(&operation);
  try { return authorized ? authorized->commit(action) : action(); }
  catch (...) { return false; }
}

void AccessController::Impl::markDirty(const std::weak_ptr<ChannelState>& state) {
  std::lock_guard<std::mutex> guard(mutex);
  dirty.emplace_back(state);
}

void AccessController::Impl::drainDirty() {
  if (recomputeNeeded.exchange(false)) { recomputeAllClients(); return; }
  std::vector<std::weak_ptr<ChannelState>> pending;
  {
    std::lock_guard<std::mutex> guard(mutex);
    pending.swap(dirty);
  }
  for (const auto& weak : pending) {
    if (const auto state = weak.lock()) state->recompute();
  }
}

void AccessController::Impl::collectClientsLocked(std::vector<std::shared_ptr<ChannelState>>& live) {
  // baseMutex excludes new registrations. Reserve before locking any weak
  // reference so a final ChannelState destructor never runs under baseMutex.
  live.reserve(activeClients.load());
  for (const auto& entry : members) entry.second->appendClients(live);
}

void AccessController::Impl::recomputeAllClients() {
  std::vector<std::shared_ptr<ChannelState>> live;
  {
    std::lock_guard<std::mutex> access(baseMutex);
    std::lock_guard<std::mutex> guard(mutex);
    collectClientsLocked(live);
    dirty.clear();
    recomputeNeeded = false;
  }
  for (const auto& state : live) state->recompute();
}

void AccessController::Impl::recordDenied(const ChannelState& state,
                                          const bool write,
                                          const pvxs::Value* value,
                                          const char* operation,
                                          const uint64_t id) {
  (write ? deniedWrites : deniedReads).fetch_add(1u, std::memory_order_relaxed);
  if (write) recordAudit(state, id, operation, "authorization", "denied", value);
  const auto now = std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now().time_since_epoch()).count() + 1;
  auto& stamp = write ? state.lastDeniedWriteMs : state.lastDeniedReadMs;
  auto prior = stamp.load(std::memory_order_relaxed);
  const bool emit = (prior == 0 || now - prior >= 5000) &&
                    stamp.compare_exchange_strong(prior, now, std::memory_order_relaxed);
  if (!emit) { ++denialLogsSuppressed; return; }
  const auto preview = value ? auditField(valuePreview(*value)) : std::string{};
  std::fprintf(stderr,
               "[redis-pvxs-ioc] access denied phase=authorization operation=%s pv=\"%s\" result=denied asg=\"%s\" asl=%d user=\"%s\" peer=\"%s\" auth=\"%s\"%s%s\n",
               write ? operation : "read", auditField(state.name).c_str(), auditField(state.member->assignment.asg).c_str(),
               state.member->assignment.asl,
               auditField(state.account).c_str(), auditField(state.peer).c_str(), auditField(state.method).c_str(),
               value ? " value=" : "", value ? preview.c_str() : "");
}

void AccessController::Impl::recordAudit(const ChannelState& state, uint64_t id, const char* operation,
    const char* phase, const char* result, const pvxs::Value* value) noexcept {
  try {
    const auto preview = value ? auditField(valuePreview(*value)) : "<omitted>";
    const auto timestamp = auditTimestamp();
    std::fprintf(stderr,
        "[redis-pvxs-ioc] access audit timestamp=%s id=%llu phase=%s operation=%s pv=\"%s\" result=%s "
        "asg=\"%s\" asl=%d user=\"%s\" peer=\"%s\" auth=\"%s\" value=\"%s\"\n",
        timestamp.c_str(), static_cast<unsigned long long>(id), phase, operation,
        auditField(state.name).c_str(), result, auditField(state.member->assignment.asg).c_str(),
        state.member->assignment.asl, auditField(state.account).c_str(), auditField(state.peer).c_str(),
        auditField(state.method).c_str(), preview.c_str());
  } catch (...) { /* logging allocation failures must not change authorization/completion */ }
}

AccessController::AccessController(AccessConfig config)
    : AccessController(std::move(config), resolveHost) {}

AccessController::AccessController(AccessConfig config, HostResolver resolver)
    : impl_(std::make_shared<Impl>(std::move(config), std::move(resolver))) {}

AccessController::~AccessController() {
  if (impl_->cancelLookup) impl_->cancelLookup->store(true);
  try { clearBindings(); }
  catch (const std::exception& ex) {
    std::fprintf(stderr, "[redis-pvxs-ioc] access endpoint cleanup failed: %s\n", ex.what());
  }
  // Channels can outlive the controller. Join the remaining system lookup
  // here, outside all locks, instead of on a transport thread at final release.
  if (impl_->resolving.valid()) impl_->resolving.wait();
}

struct AccessController::PreparedConfiguration {
  std::shared_ptr<AccessController::Impl> owner;
  std::unique_lock<std::mutex> serialized;
  AccessConfig config;
  std::set<std::string> requiredAsgs;
  PolicyPtr policy;
  std::string status = "config reload active";
  std::string watchStatus;
  bool activated = false;
  explicit PreparedConfiguration(AccessController::Impl& impl)
      : owner(impl.shared_from_this()), serialized(impl.reloadMutex) {}
};

std::shared_ptr<AccessController::PreparedConfiguration> AccessController::prepareConfiguration(
    const AccessConfig& config, const std::set<std::string>& requiredAsgs) {
  auto result = std::make_shared<PreparedConfiguration>(*impl_);
  result->config = config;
  result->requiredAsgs = requiredAsgs;
  result->policy = loadPolicy(config, requiredAsgs, impl_->resolver);
  result->watchStatus = config.watch.enabled ? "watching " + config.file : "disabled";
  std::lock_guard<std::mutex> guard(impl_->mutex);
  if (config.enabled != impl_->config.enabled)
    throw std::runtime_error("access.enabled is immutable after startup");
  return result;
}

bool AccessController::activateConfiguration(const std::shared_ptr<PreparedConfiguration>& prepared,
                                             std::string& error) {
  if (!prepared || prepared->activated || prepared->owner.get() != impl_.get() ||
      !prepared->serialized.owns_lock()) {
    error = "invalid prepared access configuration";
    return false;
  }
  if (!impl_->install(prepared->policy, error, impl_->generation + 1u)) return false;
  prepared->activated = true;
  // Everything after the library's successful activation is a prepared swap.
  // Base callbacks have revoked changed grants. Reconnect affected channels
  // only after the complete endpoint set is published.
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    std::swap(impl_->config, prepared->config);
    impl_->configuredAsgs.swap(prepared->requiredAsgs);
    impl_->lastStatus.swap(prepared->status);
    impl_->watchStatus.swap(prepared->watchStatus);
    impl_->lastError.clear();
    impl_->watchLastAttemptRaw.clear();
    impl_->watchCandidateRaw.clear();
    impl_->watchMissingReported = false;
    impl_->previousPolicy.reset();
  }
  error.clear();
  return true;
}

void AccessController::finishConfiguration() { impl_->recomputeAllClients(); }

bool AccessController::start(const std::set<std::string>& requiredAsgs, std::string& error) {
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    if (!impl_->config.enabled) {
      error = "access controller requires enabled configuration";
      return false;
    }
    impl_->configuredAsgs = requiredAsgs;
  }
  return reload("startup", error);
}

bool AccessController::reconfigure(const AccessConfig& config,
                                   const std::set<std::string>& requiredAsgs,
                                   std::string& error) {
  std::lock_guard<std::mutex> reloadGuard(impl_->reloadMutex);
  if (config.enabled != impl_->config.enabled) {
    error = "access.enabled is immutable after startup";
    return false;
  }
  auto nextConfig = config;
  auto nextAsgs = requiredAsgs;
  const auto previous = impl_->active;
  const auto generation = impl_->generation.load();
  if (!impl_->reloadLocked("config", config, requiredAsgs, error)) return false;
  std::lock_guard<std::mutex> guard(impl_->mutex);
  impl_->previousConfig = std::move(impl_->config);
  impl_->previousConfiguredAsgs = std::move(impl_->configuredAsgs);
  impl_->previousPolicy = previous ? previous->source : nullptr;
  impl_->previousGeneration = generation;
  impl_->config = std::move(nextConfig);
  impl_->configuredAsgs = std::move(nextAsgs);
  return true;
}

bool AccessController::restorePrevious(std::string& error) {
  std::lock_guard<std::mutex> reloadGuard(impl_->reloadMutex);
  if (!impl_->previousPolicy) {
    error = "no previous access policy is available";
    return false;
  }
  // Roll back the operator policy, never an expired DNS grant.
  const auto restored = resolvePolicy(impl_->previousPolicy, impl_->resolver);
  if (!impl_->install(restored, error, impl_->previousGeneration)) return false;
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    impl_->config = std::move(impl_->previousConfig);
    impl_->configuredAsgs = std::move(impl_->previousConfiguredAsgs);
    impl_->lastStatus = "previous policy restored";
    impl_->lastError.clear();
    impl_->watchStatus = impl_->config.watch.enabled ? "watching " + impl_->config.file : "disabled";
    impl_->previousPolicy.reset();
  }
  impl_->recomputeAllClients();
  std::fprintf(stderr,
               "[redis-pvxs-ioc] previous access policy restored generation=%llu fingerprint=%s clients=%llu\n",
               static_cast<unsigned long long>(impl_->previousGeneration), restored->source->fingerprint.c_str(),
               static_cast<unsigned long long>(impl_->activeClients.load(std::memory_order_relaxed)));
  return true;
}

// All policy publication runs on the control path with reloadMutex held.
// DNS refresh keeps the operator generation and the file watcher untouched.
bool AccessController::Impl::install(const PolicyPtr& policy, std::string& error,
                                     std::optional<uint64_t> newGeneration) {
  const auto previous = active;
  const bool changed = !previous || previous->effective != policy->effective;
  std::vector<std::shared_ptr<ChannelState>> live;
  {
    // Keep admissions and dispatch checks on one side of the policy change.
    // Transport commits use try_lock and never wait on policy activation.
    std::unique_lock<std::shared_mutex> writes(writeGate, std::defer_lock);
    if (changed) writes.lock();
    std::lock_guard<std::mutex> access(baseMutex);
    if (changed) {
      {
        std::lock_guard<std::mutex> guard(mutex);
        collectClientsLocked(live);
      }
      asCheckClientIP = 1;
      const auto status = asInitMem(policy->effective.c_str(), nullptr);
      if (status != 0) {
        error = std::string("ACF parse failed: ") + errSymMsg(status);
        return false;
      }
      for (const auto& state : live) state->refreshAuditLocked(*policy);
    }
    std::lock_guard<std::mutex> guard(mutex);
    active = policy;
    if (newGeneration) {
      if (cancelLookup) cancelLookup->store(true);
      generation = *newGeneration;
      ++revision;
      nextLookup = std::chrono::steady_clock::now() + kHagInterval;
      watchLastAttemptRaw.clear();
      watchCandidateRaw.clear();
      watchMissingReported = false;
    }
  }
  for (const auto& name : policy->unresolved) {
    if (!previous || !previous->unresolved.count(name))
      std::fprintf(stderr, "[redis-pvxs-ioc] HAG host unresolved: %s\n", name.c_str());
  }
  error.clear();
  return true;
}

void AccessController::Impl::refreshHosts(std::chrono::steady_clock::time_point now) {
  try {
    if (resolving.valid()) {
      if (resolving.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
      const auto updated = resolving.get();
      cancelLookup.reset();
      if (!updated || resolvingRevision != revision) return;
      nextLookup = now + kHagInterval;
      const bool changed = active->hosts != updated->hosts;
      std::string error;
      if (!install(updated, error, std::nullopt)) throw std::runtime_error(error);
      if (changed) {
        recomputeAllClients();
        ++hagChanges;
        std::fprintf(stderr, "[redis-pvxs-ioc] HAG membership updated generation=%llu unresolved=%zu\n",
                     static_cast<unsigned long long>(generation.load()), updated->unresolved.size());
      }
      ++hagRefreshes;
    } else if (active && active->source->dynamic && now >= nextLookup) {
      resolvingRevision = revision;
      // One outstanding worker owns immutable inputs only. Future destruction
      // joins the worker. Only pump() can publish its result.
      cancelLookup = std::make_shared<std::atomic<bool>>(false);
      resolving = std::async(std::launch::async, resolvePolicy, active->source, resolver, cancelLookup);
    }
  } catch (const std::exception& ex) {
    nextLookup = now + kHagInterval;
    std::fprintf(stderr, "[redis-pvxs-ioc] HAG refresh failed: %s\n", ex.what());
  }
}

bool AccessController::Impl::reloadLocked(const std::string& trigger,
                                          const AccessConfig& configSnapshot,
                                          const std::set<std::string>& requiredAsgs,
                                          std::string& error) {
  try {
    const auto prepared = loadPolicy(configSnapshot, requiredAsgs, resolver);
    auto status = trigger + " reload active";
    auto watch = configSnapshot.watch.enabled ? "watching " + configSnapshot.file : "disabled";
    if (!install(prepared, error, generation + 1u)) throw std::runtime_error(error);
    {
      std::lock_guard<std::mutex> guard(mutex);
      lastStatus.swap(status);
      lastError.clear();
      watchStatus.swap(watch);
      previousPolicy.reset();
    }
  } catch (const std::exception& ex) {
    error = ex.what();
    std::lock_guard<std::mutex> guard(mutex);
    lastStatus = trigger + " reload failed";
    lastError = error;
    std::fprintf(stderr,
                 "[redis-pvxs-ioc] access policy reload failed trigger=%s generation=%llu "
                 "fingerprint=%s clients=%llu error=%s\n",
                 trigger.c_str(), static_cast<unsigned long long>(generation.load()),
                 active ? active->source->fingerprint.c_str() : "",
                 static_cast<unsigned long long>(activeClients.load()), error.c_str());
    return false;
  }
  recomputeAllClients();
  std::fprintf(stderr,
               "[redis-pvxs-ioc] access policy active trigger=%s generation=%llu fingerprint=%s clients=%llu\n",
               trigger.c_str(), static_cast<unsigned long long>(generation.load()),
               active->source->fingerprint.c_str(), static_cast<unsigned long long>(activeClients.load()));
  return true;
}

bool AccessController::reload(const std::string& trigger, std::string& error) {
  std::lock_guard<std::mutex> reloadGuard(impl_->reloadMutex);
  AccessConfig configSnapshot;
  std::set<std::string> requiredAsgs;
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    configSnapshot = impl_->config;
    requiredAsgs = impl_->configuredAsgs;
  }
  return impl_->reloadLocked(trigger, configSnapshot, requiredAsgs, error);
}

void AccessController::requestReload(const std::string& trigger) {
  std::lock_guard<std::mutex> guard(impl_->mutex);
  impl_->pendingTrigger = trigger;
}

void AccessController::pump(std::chrono::steady_clock::time_point now) {
  std::string trigger;
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    trigger.swap(impl_->pendingTrigger);
  }
  if (!trigger.empty()) {
    std::string error;
    reload(trigger, error);
  }

  std::unique_lock<std::mutex> serialized(impl_->reloadMutex, std::try_to_lock);
  if (!serialized.owns_lock() || !impl_->active) return;
  impl_->refreshHosts(now);
  if (now - impl_->lastMaintenance >= std::chrono::seconds(1)) {
    impl_->lastMaintenance = now;
    impl_->drainDirty();
  }

  AccessConfig configSnapshot;
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    configSnapshot = impl_->config;
  }
  if (!configSnapshot.watch.enabled ||
      now - impl_->lastWatchPoll < std::chrono::milliseconds(configSnapshot.watch.intervalMs)) return;
  impl_->lastWatchPoll = now;

  try {
    const auto raw = readTextFile(configSnapshot.file);
    const bool recoveredMissing = impl_->watchMissingReported;
    impl_->watchMissingReported = false;
    if (raw == impl_->active->source->raw) {
      {
        std::lock_guard<std::mutex> guard(impl_->mutex);
        if (recoveredMissing || impl_->lastStatus == "watch reload failed") {
          impl_->lastStatus = "watch active";
          impl_->lastError.clear();
        }
      }
      impl_->watchCandidateRaw.clear();
      impl_->watchLastAttemptRaw.clear();
      return;
    }
    if (raw == impl_->watchLastAttemptRaw) {
      impl_->watchCandidateRaw.clear();
      return;
    }
    if (raw != impl_->watchCandidateRaw) {
      impl_->watchCandidateRaw = raw;
      impl_->watchCandidateSince = now;
      return;
    }
    if (now - impl_->watchCandidateSince >=
        std::chrono::milliseconds(configSnapshot.watch.settleMs)) {
      impl_->watchLastAttemptRaw = raw;
      std::string error;
      impl_->reloadLocked("watch", configSnapshot, impl_->configuredAsgs, error);
      impl_->watchCandidateRaw.clear();
    }
  } catch (const std::exception& ex) {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    if (!impl_->watchMissingReported) {
      impl_->lastStatus = "watch reload failed";
      impl_->lastError = ex.what();
      impl_->watchMissingReported = true;
      std::fprintf(stderr,
                   "[redis-pvxs-ioc] access policy reload failed trigger=watch generation=%llu "
                   "fingerprint=%s clients=%llu error=%s\n",
                   static_cast<unsigned long long>(impl_->generation.load(std::memory_order_relaxed)),
                   impl_->active->source->fingerprint.c_str(),
                   static_cast<unsigned long long>(impl_->activeClients.load(std::memory_order_relaxed)),
                   ex.what());
    }
  }
}

struct AccessController::PreparedBindings {
  std::shared_ptr<PVRegistry::Prepared> publication;
  std::unordered_map<std::string, std::shared_ptr<AccessMember>> members;
};

std::shared_ptr<AccessController::PreparedBindings> AccessController::prepareBindings(const PVBindings& bindings) {
  auto result = std::make_shared<PreparedBindings>();
  const auto existing = impl_->registry->bindings();
  decltype(result->members) previous;
  {
    std::lock_guard<std::mutex> guard(impl_->mutex);
    previous = impl_->members;
  }
  PVRegistry::Wrappers wrappers;
  for (const auto& entry : bindings) {
    const auto before = existing.find(entry.first);
    const auto member = previous.find(entry.first);
    std::shared_ptr<AccessMember> prepared;
    if (before != existing.end() && member != previous.end() &&
        before->second.owner == entry.second.owner &&
        sameAccessAssignment(before->second.access, entry.second.access))
      prepared = member->second;
    else
      prepared = std::make_shared<AccessMember>(entry.second.access);
    result->members.emplace(entry.first, prepared);
    wrappers.emplace(entry.first, [weak = std::weak_ptr<Impl>(impl_), prepared, name = entry.first](PVRegistry::Channel channel) -> PVRegistry::Channel {
      const auto owner = weak.lock();
      if (!owner) { channel->close(); return {}; }
      auto state = std::make_shared<ChannelState>(*owner, prepared, name, *channel->credentials());
      if (state->users.empty()) { channel->close(); return {}; }
      state->initialize();
      return std::make_unique<AuthorizedChannelControl>(std::move(channel), std::move(state));
    });
  }
  result->publication = impl_->registry->prepare(bindings, wrappers);
  return result;
}

bool AccessController::publishBindings(const std::shared_ptr<PreparedBindings>& prepared,
    const std::function<bool(std::string&)>& beforeCommit, std::string& error) {
  if (!prepared) { error = "invalid prepared endpoints"; return false; }
  return impl_->registry->publish(prepared->publication, [&](std::string& failure) {
    if (beforeCommit && !beforeCommit(failure)) return false;
    std::lock_guard<std::mutex> guard(impl_->mutex);
    impl_->members.swap(prepared->members);
    return true;
  }, error);
}

void AccessController::finishBindings(const std::shared_ptr<PreparedBindings>& prepared) {
  impl_->registry->finish(prepared->publication);
}

void AccessController::clearBindings() {
  std::string error;
  const auto prepared = prepareBindings({});
  if (!publishBindings(prepared, {}, error)) throw std::runtime_error(error);
  finishBindings(prepared);
}

void AccessController::addPV(const std::string& name,
                             const pvxs::server::SharedPV& pv,
                             const AccessAssignment& assignment) {
  auto desired = impl_->registry->bindings();
  auto owner = std::make_shared<pvxs::server::SharedPV>(pv);
  if (!desired.emplace(name, PVBinding{pv, std::move(owner), assignment}).second)
    throw std::runtime_error("duplicate secured PV '" + name + "'");
  std::string error;
  const auto prepared = prepareBindings(desired);
  if (!publishBindings(prepared, {}, error)) throw std::runtime_error(error);
  finishBindings(prepared);
}

void AccessController::removePV(const std::string& name) {
  auto desired = impl_->registry->bindings();
  if (!desired.erase(name)) return;
  std::string error;
  const auto prepared = prepareBindings(desired);
  if (!publishBindings(prepared, {}, error)) throw std::runtime_error(error);
  finishBindings(prepared);
}

void AccessController::setAssignment(const std::string& name, const AccessAssignment& assignment) {
  auto desired = impl_->registry->bindings();
  const auto found = desired.find(name);
  if (found == desired.end()) throw std::runtime_error("unknown secured PV '" + name + "'");
  if (sameAccessAssignment(found->second.access, assignment)) return;
  found->second.access = assignment;
  std::string error;
  const auto prepared = prepareBindings(desired);
  if (!publishBindings(prepared, {}, error)) throw std::runtime_error(error);
  finishBindings(prepared);
}

std::shared_ptr<pvxs::server::Source> AccessController::source() const { return impl_->registry; }

AccessStatus AccessController::status() const {
  AccessStatus result;
  result.enabled = true;
  result.hagRefreshes = impl_->hagRefreshes.load();
  result.hagChanges = impl_->hagChanges.load();
  result.activeClients = impl_->activeClients.load(std::memory_order_relaxed);
  result.deniedReads = impl_->deniedReads.load(std::memory_order_relaxed);
  result.deniedWrites = impl_->deniedWrites.load(std::memory_order_relaxed);
  result.rightsChanges = impl_->rightsChanges.load(std::memory_order_relaxed);
  result.authorizedOperations = impl_->authorizedOperations;
  result.operationsInFlight = impl_->operationsInFlight;
  result.operationsSucceeded = impl_->operationsSucceeded; result.operationsFailed = impl_->operationsFailed;
  result.operationsCancelled = impl_->operationsCancelled; result.operationsAbandoned = impl_->operationsAbandoned;
  result.operationsDenied = impl_->operationsDenied;
  result.denialLogsSuppressed = impl_->denialLogsSuppressed;
  std::lock_guard<std::mutex> guard(impl_->mutex);
  result.lastStatus = impl_->lastStatus;
  result.lastError = impl_->lastError;
  result.generation = impl_->generation.load();
  if (impl_->active) result.policyFingerprint = impl_->active->source->fingerprint;
  result.watchStatus = impl_->watchStatus;
  return result;
}

void AccessController::validateActiveAsgs(const std::set<std::string>& requiredAsgs) const {
  std::lock_guard<std::mutex> guard(impl_->mutex);
  for (const auto& asg : requiredAsgs)
    if (!impl_->active || !impl_->active->source->groups.count(asg))
      throw std::runtime_error("active ACF does not define required ASG '" + asg + "'");
}

bool validateAccessPolicy(const AccessConfig& config,
                          const std::set<std::string>& requiredAsgs,
                          std::string& resultFingerprint,
                          std::string& error) {
  if (!config.enabled) {
    resultFingerprint.clear();
    error.clear();
    return true;
  }
  try {
    const auto prepared = preparePolicy(config, requiredAsgs);
    resultFingerprint = prepared.fingerprint;
    error.clear();
    return true;
  } catch (const std::exception& ex) {
    resultFingerprint.clear();
    error = ex.what();
    return false;
  }
}

}  // namespace redis_pvxs_ioc
