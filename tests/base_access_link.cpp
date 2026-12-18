// Exercise the public Base ACF API with both shared and static libCom.
#include <asLib.h>
#include <cstdio>

int main() {
  asCheckClientIP = 1;
  constexpr const char* permit =
      "HAG(trusted) {127.0.0.1}\nASG(DEFAULT) {RULE(1,WRITE) {HAG(trusted)}}\n";
  constexpr const char* deny =
      "HAG(trusted)\nASG(DEFAULT) {RULE(1,WRITE) {HAG(trusted)}}\n";
  ASMEMBERPVT member = nullptr;
  ASCLIENTPVT client = nullptr;
  char peer[] = "127.0.0.1";
  if (asInitMem(permit, nullptr) || asAddMember(&member, "DEFAULT") ||
      asAddClient(&client, member, 1, "tester", peer) || !asCheckPut(client)) {
    std::fprintf(stderr, "initial access check failed\n");
    return 1;
  }
  if (asInitMem(deny, nullptr) || asCheckPut(client) ||
      asInitMem(permit, nullptr) || !asCheckPut(client)) {
    std::fprintf(stderr, "access did not follow HAG replacement\n");
    return 1;
  }
  return asRemoveClient(&client) || asRemoveMember(&member);
}
