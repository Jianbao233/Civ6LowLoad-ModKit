// Private child of core_lab.py, never a game plugin. The parent hashes the four
// inputs, clones the snapshots and controls the lifetime of this process.
// Steam PC 1.0.12.74 XP2 x64 only. Fail closed on a different runtime ABI.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <winsock2.h>
#include <bcrypt.h>
#include <string>
#include <functional>
#include <map>
#include <vector>
#include <objbase.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <psapi.h>
#include <utility>
#include <intrin.h>
#include <share.h>
#include <memory>
#include "core_extension.h"

// XP2's CRT constructors resolve this host export before DllMain. The native
// basic string stores its capacity and length in the eight bytes before data.
extern "C" __declspec(dllexport) void* EXP_GetEmptyBasicString() {
    struct Empty { uint32_t capacity, length; wchar_t data[4]; };
    static Empty empty{};
    return empty.data;
}

namespace {
static FILE* events=stdout;
static_assert(sizeof(void*)==8, "XP2 requires Win64");

[[noreturn]] void fail(const char* operation) {
    std::fprintf(stderr,"core_lab: %s (Win32 %lu)\n",operation,GetLastError());
    std::fflush(stderr);
    // A partially restored game cannot be unwound safely through XP2 DllMain.
    // This program is always a disposable worker, never the game client.
    TerminateProcess(GetCurrentProcess(),3);
    ExitProcess(3);
}

void check(bool ok, const char* operation) {
    if(!ok) fail(operation);
}

void* address(HMODULE module, uintptr_t rva) {
    return reinterpret_cast<void*>(reinterpret_cast<uintptr_t>(module)+rva);
}

template<typename Fn>
Fn exported(HMODULE module, const char* name, uintptr_t rva) {
    void* result=reinterpret_cast<void*>(GetProcAddress(module,name));
    check(result && result==address(module,rva),name);
    return reinterpret_cast<Fn>(result);
}

template<typename Fn>
Fn method(void* object, HMODULE module, uintptr_t tableRva, unsigned index, uintptr_t functionRva) {
    check(object!=nullptr,"null interface");
    auto table=*static_cast<void***>(object);
    check(table==address(module,tableRva) && table[index]==address(module,functionRva),"interface version");
    return reinterpret_cast<Fn>(table[index]);
}

void* field(void* object, size_t offset) {
    check(object!=nullptr,"null context");
    return *reinterpret_cast<void**>(static_cast<unsigned char*>(object)+offset);
}

void luaSmoke() {
    // Bare HavokScript, no standard libraries, game globals or scripts from disk.
    auto hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    check(hks!=nullptr,"HavokScript dependency");
    auto create=exported<void*(*)()>(hks,"?luaL_newstate@@YAPEAUlua_State@@XZ",0x38fb0);
    auto compile=exported<int(*)(void*,const char*)>(hks,"?luaL_loadstring@@YAHPEAUlua_State@@PEBD@Z",0x38e50);
    auto call=exported<int(*)(void*,int,int,int)>(hks,"?lua_pcall@@YAHPEAUlua_State@@HHH@Z",0x39cc0);
    auto number=exported<int(*)(void*,int)>(hks,"?lua_tointeger@@YAHPEAUlua_State@@H@Z",0x39e90);
    auto close=exported<void(*)(void*)>(hks,"?lua_close@@YAXPEAUlua_State@@@Z",0x392c0);
    auto state=create();
    check(state!=nullptr,"luaL_newstate");
    const char* script="local n=0 for i=1,9 do n=n+i end return n, Game~=nil and 1 or 0, Map~=nil and 1 or 0";
    check(compile(state,script)==0 && call(state,0,3,0)==0,"HKS script");
    const int sum=number(state,-3),game=number(state,-2),map=number(state,-1);
    close(state);
    check(sum==45 && !game && !map,"HKS results");
    std::fprintf(events,"{\"phase\":\"lua\",\"sum\":%d,\"game\":false,\"map\":false}\n",sum);
}

constexpr uintptr_t ContextTable=0xa10248;
using Initialized=bool(*)(void*);

// The base lab only binds cold-start services. The opt-in --play worker binds
// additional offline services after checking its database connections.
[[noreturn]] void unsupported() { fail("unimplemented host service"); }
template<size_t N> struct Service {
    void** vtable;
    void* functions[N];
    template<size_t I> [[noreturn]] static void missing(void*) {
        auto xp=GetModuleHandleW(L"GameCore_XP2_FinalRelease.dll");
        auto caller=(uintptr_t)_ReturnAddress()-(uintptr_t)xp;
        fprintf(stderr,"service %zu slot %zu XP2 offset %llx\n",N,I,caller<0xc00000 ? caller : 0);
        unsupported();
    }
    template<size_t... I> Service(std::index_sequence<I...>):vtable(functions),
        functions{reinterpret_cast<void*>(&missing<I>)...} {}
    Service():Service(std::make_index_sequence<N>{}) {}
    template<typename Fn> void bind(size_t index, Fn function) {
        check(index<N,"invalid host slot");
        functions[index]=reinterpret_cast<void*>(function);
    }
};
Service<1> provider;
Service<46> app;
Service<64> resources;
Service<4> cleanup;
Service<11> logging;
unsigned registrations,logFiles,dbLogs,errors,cleanups,releases;

void* getApp(void*, const GUID* id) {
    constexpr GUID expected={0x27ce99c2,0x78a8,0x41d5,{0x91,0xa2,0x56,0x7c,0x08,0x3e,0x47,0xaf}};
    check(id && !std::memcmp(id,&expected,sizeof expected),"AppHost GUID");
    return &app;
}

void setupHost() {
    provider.bind(0,&getApp);
    app.bind(1,+[](void*){++releases;});
    app.bind(2,+[](void*){return &resources;});
    app.bind(3,+[](void*){return &logging;});
    app.bind(19,+[](void*,uint32_t,uint32_t,int){++registrations;});
    app.bind(34,+[](void*){return &cleanup;});
    app.bind(39,+[](void*){return "DebugGameplay.sqlite";});
    app.bind(40,+[](void*){return "DebugConfiguration.sqlite";});
    logging.bind(5,+[](void*,uint32_t,bool){++dbLogs;});
    logging.bind(8,+[](void*,uint32_t,const wchar_t*,int,uintptr_t){++logFiles;});
    logging.bind(10,+[](void*,uint32_t)->void*{++errors;return nullptr;});
    cleanup.bind(1,+[](void*,void*){++cleanups;});
}

int countRows(HMODULE db,void* connection,const char* sql) {
    constexpr uintptr_t stmtTable=0xb8cc8;
    auto prepare=method<void*(*)(void*,const char*,int)>(connection,db,0xb8578,3,0x23a0);
    auto statement=prepare(connection,sql,-1);
    check(statement!=nullptr,"Database query failed");
    auto step=method<bool(*)(void*)>(statement,db,stmtTable,4,0x4e10);
    auto readInt=method<int(*)(void*,int)>(statement,db,stmtTable,34,0x4930);
    auto release=method<void(*)(void*)>(statement,db,stmtTable,1,0x4600);
    check(step(statement),"no scalar result");
    const int value=readInt(statement,0);
    release(statement);
    return value;
}

void readFixture(HMODULE db,void* gameplay,int index,const char* key) {
    // Keys only, never accept arbitrary SQL or expressions from a project.
    const auto len=std::strlen(key);
    check(len && len<=120 && std::strspn(key,"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==len,"fixture identifier");
    const char* sql=nullptr;
    if(!std::strncmp(key,"LEADER_",7))
        sql="SELECT COUNT(*) FROM Leaders WHERE LeaderType='%s'";
    else if(!std::strncmp(key,"TECH_",5))
        sql="SELECT COALESCE((SELECT Cost FROM Technologies WHERE TechnologyType='%s'),-1)";
    else fail("unsupported fixture type");
    char query[256]{};
    check(sprintf_s(query,sql,key)>0,"query format");
    const auto value=countRows(db,gameplay,query);
    std::fprintf(events,"{\"phase\":\"fixture\",\"index\":%d,\"key\":\"%s\",\"value\":%d}\n",index,key,value);
}

bool snapshotQueries(void* ctx,HMODULE xp2,HMODULE database,Initialized initialized,int argc,char** argv) {
    setupHost();
    auto bind=method<void(*)(void*,void*)>(ctx,xp2,ContextTable,12,0x591790);
    auto init=method<bool(*)(void*)>(ctx,xp2,ContextTable,5,0x590630);
    bind(ctx,&provider);
    check(registrations==16,"host registration count");
    check(init(ctx) && initialized(ctx),"context initialization");
    // The two connections belong to XP2. Only release the statements.
    auto inner=field(ctx,8);
    auto config=field(inner,0x50),gameplay=field(inner,0x58);
    const int players=countRows(database,config,"SELECT COUNT(*) FROM Players");
    const int units=countRows(database,gameplay,"SELECT COUNT(*) FROM Units");
    const int leaders=countRows(database,gameplay,"SELECT COUNT(*) FROM Leaders");
    const int techs=countRows(database,gameplay,"SELECT COUNT(*) FROM Technologies");
    for(int i=2;i<argc;++i) readFixture(database,gameplay,i-2,argv[i]);
    std::fprintf(events,"{\"phase\":\"db\",\"initialized\":true,\"players\":%d,\"units\":%d,"
                "\"leaders\":%d,\"technologies\":%d,\"registrations\":%u,\"log_files\":%u,"
                "\"db_logs\":%u,\"db_errors\":%u}\n",
                players,units,leaders,techs,registrations,logFiles,dbLogs,errors);
    return logFiles==3 && dbLogs==2 && errors==0;
}

// Every worker opens the same temporary backing file, with no write access.
// Verify the stream against this XP2 context, but never pass it to an unknown
// deserializer or claim that the map or any gameplay objects were created.
const void* mapSave(const GUID& id,const char* offset) {
    check(*offset && std::strspn(offset,"0123456789")==std::strlen(offset),"grid offset");
    const auto pos=std::strtoul(offset,nullptr,10);
    auto file=CreateFileW(L"..\\save-stream.bin",GENERIC_READ,FILE_SHARE_READ,nullptr,
                          OPEN_EXISTING,FILE_ATTRIBUTE_NORMAL,nullptr);
    check(file!=INVALID_HANDLE_VALUE,"open shared save");
    LARGE_INTEGER length{};
    check(GetFileSizeEx(file,&length) && length.QuadPart<=128*1024*1024 &&
          pos>=81 && pos<1024*1024 && length.QuadPart>=pos+12,"save bounds");
    auto mapping=CreateFileMappingW(file,nullptr,PAGE_READONLY,0,0,nullptr);
    check(mapping!=nullptr,"create save mapping");
    auto bytes=static_cast<const unsigned char*>(MapViewOfFile(mapping,FILE_MAP_READ,0,0,0));
    check(bytes && CloseHandle(mapping) && CloseHandle(file),"map shared save");
    wchar_t guidText[39]{};
    check(StringFromGUID2(id,guidText,39)==39 && bytes[80]==0,"XP2 GUID encoding");
    for(unsigned i=0;i<36;++i)
        check(guidText[i+1]==bytes[44+i],"XP2 save GUID");
    uint32_t grid[3]{};
    std::memcpy(grid,bytes+pos,sizeof(grid));
    check(grid[0] && grid[0]==grid[2] && grid[1] && grid[0]%grid[1]==0,"save grid");
    std::fprintf(events,"{\"phase\":\"save_stream\",\"stream_bytes\":%lu,\"width\":%u,\"height\":%u,"
                "\"guid_match\":true,\"restored\":false}\n",length.LowPart,grid[1],grid[0]/grid[1]);
    return bytes;
}
bool handshake() {
    std::fprintf(events,"%s\n",R"({"phase":"ready"})");
    char input[16]{};
    return std::fgets(input,sizeof input,stdin) && !std::strcmp(input,"q\n");
}
#include "core_play.inl"
}

int main(int argc,char** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    std::setvbuf(stdout,nullptr,_IONBF,0);
    const char* gridOffset=nullptr;
    if(argc>=3 && !std::strcmp(argv[1],"--save-grid")) {
        gridOffset=argv[2];
        argc-=2;
        argv+=2;
    }
    bool play=argc==4 && !std::strcmp(argv[1],"--play") && !std::strcmp(argv[3],"--snapshot");
    unsigned turns=0;
    if(play) {
        check(!gridOffset && *argv[2] && std::strspn(argv[2],"0123456789")==std::strlen(argv[2]),"turn limit");
        // XP2 sometimes prints AI diagnostics to stdout, even after shutdown.
        events=_fsopen("worker.log","wbx",_SH_DENYWR);
        check(events!=nullptr,"open event stream");
        std::setvbuf(events,nullptr,_IONBF,0);
        turns=std::strtoul(argv[2],nullptr,10);
        check(turns>=1 && turns<=100000,"turn range");
        argc-=2;
        argv+=2;
    }
    bool snapshot=argc>=2 && !std::strcmp(argv[1],"--snapshot");
    check(argc==1 || (snapshot && argc<=34),"usage: core_lab [--snapshot [KEY...]]");
    check(SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)!=FALSE,"DLL search policy");
    wchar_t path[32768]{};
    const auto library=play ? L"..\\runtime\\GameCore_XP2_FinalRelease.dll" : L"GameCore_XP2_FinalRelease.dll";
    const auto size=GetFullPathNameW(library,_countof(path),path,nullptr);
    check(size && size<_countof(path),"XP2 path");
    auto xp2=LoadLibraryExW(path,nullptr,LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|LOAD_LIBRARY_SEARCH_SYSTEM32);
    check(xp2!=nullptr,"LoadLibraryExW XP2");
    auto db=GetModuleHandleW(L"DatabaseDLL_FinalRelease.dll");
    check(db && GetModuleHandleW(L"Localization_FinalRelease.dll"),"dependencies");
    auto dbStart=exported<bool(*)()>(db,"?Initialize@Database@@YA_NXZ",0x1120);
    auto dbStop=exported<bool(*)()>(db,"?Shutdown@Database@@YA_NXZ",0x1150);
    auto create=exported<void*(*)()>(xp2,"DllCreateGameContext",0x752d90);
    auto destroy=exported<void(*)(void*)>(xp2,"DllDestroyGameContext",0x752da0);
    if(snapshot) check(dbStart(),"Database::Initialize");
    auto ctx=create();
    auto guid=method<void*(*)(void*,GUID*)>(ctx,xp2,ContextTable,2,0x750560);
    auto version=method<const char*(*)(void*)>(ctx,xp2,ContextTable,3,0x750570);
    auto initialized=method<Initialized>(ctx,xp2,ContextTable,7,0x5906a0);
    constexpr GUID expected={0x347ab2c4,0x678f,0x4ae1,{0xbc,0xc5,0x21,0x1f,0xb7,0xa5,0x3a,0xb2}};
    GUID id{};
    check(guid(ctx,&id)==&id && !std::memcmp(&id,&expected,sizeof id),"context GUID");
    check(!std::strcmp(version(ctx),"1.0.0") && !initialized(ctx),"context metadata");
    std::fprintf(events,"%s\n",R"({"phase":"created","guid":"347ab2c4-678f-4ae1-bcc5-211fb7a53ab2","version":"1.0.0","initialized":false})");
    luaSmoke();
    if(snapshot) check(snapshotQueries(ctx,xp2,db,initialized,argc,argv),"snapshot queries");
    auto gridView=gridOffset ? mapSave(id,gridOffset) : nullptr;
    const bool acknowledged=play ? playGame(xp2,ctx,turns) : handshake();
    if(gridView) check(UnmapViewOfFile(gridView)!=FALSE,"unmap shared save");
    if(snapshot) {
        auto shutdown=method<void(*)(void*)>(ctx,xp2,ContextTable,6,0x5918c0);
        shutdown(ctx);
        check(!initialized(ctx),"context shutdown");
        check(releases==1 && cleanups==10,"host shutdown");
    }
    destroy(ctx);
    if(snapshot) check(dbStop(),"Database::Shutdown");
    check(FreeLibrary(xp2)!=FALSE,"FreeLibrary XP2");
    check(acknowledged,"controller acknowledgement");
    if(snapshot) std::fprintf(events,"{\"phase\":\"closed\",\"initialized\":false,\"cleanups\":%u,\"releases\":%u}\n",cleanups,releases);
    else std::fprintf(events,"%s\n",R"({"phase":"closed"})");
    if(play)check(std::fclose(events)==0,"close event stream");
    return 0;
}
