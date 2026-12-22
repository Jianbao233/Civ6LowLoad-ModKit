// Included by core_lab.cpp. Only the controller's explicitly pinned extension
// is eligible. No directory discovery, game loader emulation or client hooks.
#pragma comment(lib, "bcrypt.lib")
namespace CorePlugin {
using Eval = bool (*)(const char*, int*);
static_assert(sizeof(Civ6CoreHostV1) == 16 && sizeof(int) == 4, "extension ABI");
static const char* const names[] = {"Civ6CoreOpenV1", "Civ6CoreTurnV1", "Civ6CoreCloseV1"};
static struct {
    HANDLE file;
    HMODULE module;
    decltype(&Civ6CoreTurnV1) onTurn;
    decltype(&Civ6CoreCloseV1) onClose;
    Eval eval;
    DWORD thread;
    bool inTurn, evaluating;
    unsigned turns, calls, total;
} state{};

// Read-only views of the *same* locked file: ordinary bytes for SHA-256,
// then an image with RVA layout but no code execution, imports or DllMain.
const BYTE* view(HANDLE file, DWORD flags) {
    auto mapping = CreateFileMappingW(file, nullptr, PAGE_READONLY | flags, 0, 0, nullptr);
    check(mapping != nullptr, "map extension");
    auto data = static_cast<const BYTE*>(MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0));
    check(data && CloseHandle(mapping), "read extension");
    return data;
}

void verifyHash(HANDLE file, DWORD length, const char* expected, char (&hex)[65]) {
    check(std::strlen(expected) == 64, "extension SHA-256 length");
    auto bytes = view(file, 0);
    BYTE digest[32]{};
    check(BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, const_cast<BYTE*>(bytes),
                     length, digest, sizeof digest) == 0, "hash extension");
    check(UnmapViewOfFile(bytes) != FALSE, "release extension bytes");
    for (unsigned i = 0; i < sizeof digest; ++i) {
        constexpr char digits[] = "0123456789abcdef";
        hex[2*i] = digits[digest[i] >> 4];
        hex[2*i+1] = digits[digest[i] & 15];
    }
    hex[64] = 0;
    check(_stricmp(hex, expected) == 0, "extension SHA-256 mismatch");
}

// Check every dereference stays in a committed region of this image. Require
// v1's three named exports only, all local and executable, before loading.
template<class T> const T* span(const BYTE* image, DWORD offset, size_t count = 1) {
    auto ptr = reinterpret_cast<const BYTE*>(reinterpret_cast<uintptr_t>(image) + offset);
    MEMORY_BASIC_INFORMATION info{};
    check(VirtualQuery(ptr, &info, sizeof info) == sizeof info && info.AllocationBase == image &&
          info.State == MEM_COMMIT && !(info.Protect & (PAGE_NOACCESS | PAGE_GUARD)) &&
          offset % alignof(T) == 0 &&
          count * sizeof(T) <= info.RegionSize - (ptr - static_cast<const BYTE*>(info.BaseAddress)),
          "invalid extension image");
    return reinterpret_cast<const T*>(ptr);
}

void preflight(HANDLE file, DWORD (&rvas)[3]) {
    auto image = view(file, SEC_IMAGE_NO_EXECUTE);
    auto dos = span<IMAGE_DOS_HEADER>(image, 0);
    check(dos->e_magic == IMAGE_DOS_SIGNATURE && dos->e_lfanew > 0, "extension DOS header");
    auto nt = span<IMAGE_NT_HEADERS64>(image, static_cast<DWORD>(dos->e_lfanew));
    check(nt->Signature == IMAGE_NT_SIGNATURE && nt->FileHeader.Machine == IMAGE_FILE_MACHINE_AMD64 &&
          (nt->FileHeader.Characteristics & IMAGE_FILE_DLL) &&
          nt->FileHeader.SizeOfOptionalHeader == sizeof(IMAGE_OPTIONAL_HEADER64) &&
          nt->OptionalHeader.Magic == IMAGE_NT_OPTIONAL_HDR64_MAGIC &&
          nt->OptionalHeader.NumberOfRvaAndSizes > IMAGE_DIRECTORY_ENTRY_EXPORT, "extension x64 DLL");
    auto sections = span<IMAGE_SECTION_HEADER>(image, static_cast<DWORD>(dos->e_lfanew) +
                                               sizeof(*nt), nt->FileHeader.NumberOfSections);
    auto dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXPORT];
    check(dir.VirtualAddress && dir.Size >= sizeof(IMAGE_EXPORT_DIRECTORY), "extension export table");
    auto table = span<IMAGE_EXPORT_DIRECTORY>(image, dir.VirtualAddress);
    check(table->NumberOfFunctions == 3 && table->NumberOfNames == 3, "extension requires core v1 exports");
    auto symbols = span<DWORD>(image, table->AddressOfNames, 3);
    auto ordinals = span<WORD>(image, table->AddressOfNameOrdinals, 3);
    auto functions = span<DWORD>(image, table->AddressOfFunctions, 3);
    for (unsigned i = 0; i < 3; ++i) {
        check(ordinals[i] < 3, "extension export ordinal");
        auto rva = functions[ordinals[i]];
        check(rva && (rva < dir.VirtualAddress || rva - dir.VirtualAddress >= dir.Size),
              "extension forwarded export");
        span<BYTE>(image, rva);
        bool executable = false;
        for (unsigned n = 0; n < nt->FileHeader.NumberOfSections; ++n) {
            const auto& section = sections[n];
            if (rva >= section.VirtualAddress && rva - section.VirtualAddress < section.Misc.VirtualSize &&
                (section.Characteristics & IMAGE_SCN_MEM_EXECUTE)) executable = true;
        }
        check(executable, "extension export outside code");
        for (unsigned j = 0; j < 3; ++j) {
            auto size = std::strlen(names[j]) + 1;
            if (!std::memcmp(span<char>(image, symbols[i], size), names[j], size)) rvas[j] = rva;
        }
    }
    check(rvas[0] && rvas[1] && rvas[2], "extension incompatible with core v1");
    check(UnmapViewOfFile(image) != FALSE, "release extension image");
}

int __cdecl evaluate(const char* code, int* value) {
    check(GetCurrentThreadId() == state.thread && state.inTurn && !state.evaluating &&
          state.calls < 64 && code && *code && strnlen_s(code, 32769) <= 32768 && value,
          "extension evaluation outside contract");
    state.evaluating = true;
    check(state.eval(code, value), "extension Gameplay Lua");
    state.evaluating = false;
    ++state.calls;
    return 1;
}

void open(HMODULE xp2, const char* expectedHex, Eval eval) {
    check(!state.module, "extension already open");
    if (!expectedHex) return;
    check(eval && xp2 && GetModuleHandleW(L"GameCore_XP2_FinalRelease.dll") == xp2 &&
          !GetModuleHandleW(L"core_extension.dll"), "extension host identity");
    wchar_t path[32768]{};
    auto length = GetFullPathNameW(L"..\\runtime\\core_extension.dll", _countof(path), path, nullptr);
    check(length && length < _countof(path), "extension path");
    state.file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                             FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    BY_HANDLE_FILE_INFORMATION info{};
    check(state.file != INVALID_HANDLE_VALUE && GetFileType(state.file) == FILE_TYPE_DISK &&
          GetFileInformationByHandle(state.file, &info) &&
          !(info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) &&
          !info.nFileSizeHigh && info.nFileSizeLow, "lock extension file");
    char hex[65]{};
    verifyHash(state.file, info.nFileSizeLow, expectedHex, hex);
    DWORD rvas[3]{};
    preflight(state.file, rvas);
    state.module = LoadLibraryExW(path, nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    check(state.module != nullptr, "load extension");
    wchar_t loaded[32768]{};
    check(GetModuleFileNameW(state.module, loaded, _countof(loaded)) == length &&
          !_wcsicmp(path, loaded), "extension module path");
    auto onOpen = exported<decltype(&Civ6CoreOpenV1)>(state.module, names[0], rvas[0]);
    state.onTurn = exported<decltype(&Civ6CoreTurnV1)>(state.module, names[1], rvas[1]);
    state.onClose = exported<decltype(&Civ6CoreCloseV1)>(state.module, names[2], rvas[2]);
    state.thread = GetCurrentThreadId();
    state.eval = eval;
    static const Civ6CoreHostV1 host{sizeof(Civ6CoreHostV1), 1, evaluate};
    check(onOpen(&host) == 1, "extension open");
    std::fprintf(events, "{\"phase\":\"plugin_open\",\"abi\":1,\"sha256\":\"%s\"}\n", hex);
}

void turn(int current) {
    if (!state.module) return;
    check(GetCurrentThreadId() == state.thread && !state.inTurn, "extension turn state");
    state.calls = 0;
    state.inTurn = true;
    int result = 0;
    check(state.onTurn(current, &result) == 1, "extension turn");
    state.inTurn = false;
    ++state.turns;
    state.total += state.calls;
    std::fprintf(events, "{\"phase\":\"plugin_turn\",\"turn\":%d,\"evals\":%u,\"result\":%d}\n",
                 current, state.calls, result);
}

void close() {
    if (!state.module) return;
    check(GetCurrentThreadId() == state.thread && !state.inTurn && state.onClose() == 1, "extension close");
    check(FreeLibrary(state.module) && !GetModuleHandleW(L"core_extension.dll") && CloseHandle(state.file),
          "release extension");
    std::fprintf(events, "{\"phase\":\"plugin_close\",\"turns\":%u,\"evals\":%u}\n", state.turns, state.total);
    state = {};
}
}
