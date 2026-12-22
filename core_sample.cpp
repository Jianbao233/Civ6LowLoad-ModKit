// Build from a VS x64 developer shell in a disposable output directory:
// cl /nologo /std:c++17 /W4 /O2 /MT /LD /Brepro /EHsc path\core_sample.cpp /link /OUT:core_extension.dll
#define CIV6_CORE_BUILD_EXTENSION
#include "core_extension.h"

static const Civ6CoreHostV1* api = nullptr;

int __cdecl Civ6CoreOpenV1(const Civ6CoreHostV1* host) {
    if (api || !host || host->size < sizeof(*host) || host->abi != 1 || !host->evaluate) return 0;
    api = host;
    return 1;
}

int __cdecl Civ6CoreTurnV1(int turn, int* result) {
    if (!api || !result || !api->evaluate("return Game.GetCurrentGameTurn()", result)) return 0;
    return *result == turn;
}

int __cdecl Civ6CoreCloseV1() {
    if (!api) return 0;
    api = nullptr;
    return 1;
}
