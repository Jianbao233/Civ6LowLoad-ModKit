#pragma once
#include <stdint.h>

// Civ6LowLoad cooperative worker extension, Windows x64. This is a private
// host API, independent of Civ6DllLoader. A DLL runs with the worker's full
// privileges. Only use reviewed code with a separately trusted SHA-256.
//
// Export exactly the three C functions below. Return 1 for success, 0 for
// failure. Keep callbacks synchronous. Never throw across the ABI, start
// threads, or keep the host pointer after Close. On failure the disposable
// worker stops immediately, so Close is only guaranteed on normal completion.
typedef struct Civ6CoreHostV1 {
    uint32_t size;
    uint32_t abi;
    // Only during Turn, on its calling thread. A chunk is a NUL-terminated
    // Gameplay Lua string (1..32768 bytes). Return an integer from the chunk.
    // Up to 64 evaluations per turn. Evaluation failure stops the worker.
    int (__cdecl *evaluate)(const char* chunk, int* value);
} Civ6CoreHostV1;

#ifdef __cplusplus
extern "C" {
#endif
#ifdef CIV6_CORE_BUILD_EXTENSION
#define CIV6_CORE_EXPORT __declspec(dllexport)
#else
#define CIV6_CORE_EXPORT
#endif
CIV6_CORE_EXPORT int __cdecl Civ6CoreOpenV1(const Civ6CoreHostV1* host);
// Write one integer to result for the worker's plugin_turn event.
CIV6_CORE_EXPORT int __cdecl Civ6CoreTurnV1(int turn, int* result);
CIV6_CORE_EXPORT int __cdecl Civ6CoreCloseV1(void);
#undef CIV6_CORE_EXPORT
#ifdef __cplusplus
}
#endif
