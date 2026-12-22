// Local-only protocol for the exact PC XP2 x64 modules pinned in core_lab.py.
// Loaded in our worker, never injected. The host does not modify any game
// code, save bytes, turn counters, or victory flags.
static HMODULE core;

// The local-only telemetry sink exposes a full XP2 queue. Reserve the ABI span,
// commit only the counters and lock, and discard all events without storage.
extern "C" __declspec(dllexport) void* EXP_GetTelemetryEventSystem(){
    static auto sink=[](){
        auto base=static_cast<unsigned char*>(VirtualAlloc(nullptr,0x806280,MEM_RESERVE,PAGE_NOACCESS));
        check(base && VirtualAlloc(base,0x1000,MEM_COMMIT,PAGE_READWRITE) &&
              VirtualAlloc(base+0x800000,0x7000,MEM_COMMIT,PAGE_READWRITE),"telemetry counters");
        *reinterpret_cast<uint32_t*>(base+0x80)=0x400000;
        return base;
    }();
    return sink;
}
extern "C" __declspec(dllexport) uint64_t EXP_GetTelemetrySessionHash(){return 0;}
using LogEvent=void(*)(const void*,const char*,unsigned);
extern "C" __declspec(dllexport) LogEvent EXP_GetLogEventCallback(){
    return +[](const void*,const char*,unsigned){};
}
// XP2 issues batches of work. Submit on the calling thread in FIFO order.
// Pop before invoking the callback, which may itself submit work. XP2 owns
// the job object and reclaims it after the completion fence.
struct JobList {
    void* pending[1024];
    unsigned head,size;
    bool active;
};
static JobList lists[64]{};
static unsigned executed=0;
JobList& listFor(size_t id) {
    check(id && id<=_countof(lists) && lists[id-1].active,"invalid job list");
    return lists[id-1];
}
extern "C" __declspec(dllexport) size_t EXP_JobManager_CreateJobList() {
    for(size_t i=0;i<_countof(lists);++i)if(!lists[i].active){lists[i].active=true;return i+1;}
    fail("job list overflow");
}
extern "C" __declspec(dllexport) void EXP_JobManager_FreeJobList(size_t id) {
    if(!id)return;
    auto& list=listFor(id);
    check(!list.size,"pending jobs");
    list.active=false;
}
extern "C" __declspec(dllexport) void EXP_JobManager_PushJobOntoList(size_t id,void* job,void*,const void* tag) {
    auto& list=listFor(id);
    check(job && tag && list.size<_countof(list.pending),"invalid queued job");
    memcpy(static_cast<unsigned char*>(job)+0x18,tag,16);
    list.pending[(list.head+list.size++)%_countof(list.pending)]=job;
}
extern "C" __declspec(dllexport) void EXP_JobManager_SpawnList(size_t id) {
    auto& list=listFor(id);
    while(list.size){
        auto job=list.pending[list.head];
        list.head=(list.head+1)%_countof(list.pending);
        --list.size;
        auto fn=(*static_cast<void***>(job))[1];
        check((uintptr_t)fn-(uintptr_t)core<0x9b5000,"unexpected job");
        memset(static_cast<unsigned char*>(job)+8,0,16);
        reinterpret_cast<void(*)(void*,unsigned)>(fn)(job,0);
        ++executed;
    }
}
extern "C" __declspec(dllexport) void EXP_JobManager_Wait(void* set,void*) {
    check(set && !field(set,8),"pending async job");
}
extern "C" __declspec(dllexport) void EXP_JobManager_DestroyJobSet(void* set) {
    check(set && !field(set,8),"destroy async job");
}
// Private, version-pinned XP2 gameplay experiment. Only archived inputs.
struct Reader { void** table; const unsigned char* data; size_t pos, length; void* owner; };
static_assert(sizeof(Reader)==40);
static Reader stream;
LONG WINAPI crash(EXCEPTION_POINTERS* ex){
    const auto at=(uintptr_t)ex->ExceptionRecord->ExceptionAddress;
    auto delta=at-(uintptr_t)core;
    std::fprintf(stderr,"exception %lx XP2 offset %llx stream position %zu\n",
                 ex->ExceptionRecord->ExceptionCode,delta<0xc00000 ? delta : 0,stream.pos);
    return EXCEPTION_EXECUTE_HANDLER;
}

struct Input {
    const void* data;
    size_t size;
    explicit Input(const wchar_t* name){
        auto file=CreateFileW(name,GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,0,nullptr);
        LARGE_INTEGER length{};
        check(file!=INVALID_HANDLE_VALUE && GetFileSizeEx(file,&length) && length.QuadPart>128 &&
              length.QuadPart<=128*1024*1024,"archive size");
        size=length.LowPart;
        auto mapping=CreateFileMappingW(file,nullptr,PAGE_READONLY,0,0,nullptr);
        check(mapping!=nullptr,"archive mapping");
        data=MapViewOfFile(mapping,FILE_MAP_READ,0,0,0);
        check(data && CloseHandle(mapping) && CloseHandle(file),"archive view");
    }
    Input(const Input&)=delete;
    Input& operator=(const Input&)=delete;
    ~Input(){check(UnmapViewOfFile(data)!=FALSE,"archive unmap");}
};
void begin(Reader& reader, const Input& input){
    auto ctor=reinterpret_cast<void*(*)(Reader*,const void*,size_t)>(address(core,0x9a9f20));
    check(ctor(&reader,input.data,input.size)==&reader && reader.table==address(core,0xabffa0) &&
          reader.length==input.size && !reader.pos && !reader.owner,"XP2 reader");
}
void finish(Reader& r){reinterpret_cast<void(*)(Reader*)>(address(core,0x9a9fe0))(&r);}
uint32_t word(Reader& r) {
    check(r.pos+4<=r.length,"archive word");
    uint32_t x;memcpy(&x,r.data+r.pos,4);r.pos+=4;
    return x;
}
struct Variant {
    alignas(16) unsigned char data[0x60]{};
    Variant() {
        using Ctor=void*(*)(void*);
        reinterpret_cast<Ctor>(address(core,0x99e510))(data);
    }
    explicit Variant(Reader& r): Variant() {
        method<void(*)(void*,Reader*,void*)>(data,core,0xabf160,61,0x9a9aa0)(data,&r,nullptr);
    }
    Variant(const Variant&)=delete;
    Variant& operator=(const Variant&)=delete;
    ~Variant(){method<void(*)(void*,int)>(data,core,0xabf160,0,0x99e910)(data,0);}
};

template<class T> T at(void* object,size_t offset) {
    check(object!=nullptr,"null gameplay object");
    return *reinterpret_cast<T*>(static_cast<unsigned char*>(object)+offset);
}
template<class Fn> Fn native(uintptr_t rva) {return reinterpret_cast<Fn>(address(core,rva));}
int sample(const char* phase,int turn,void* game){
    auto map=field(game,0x248);
    int w=at<int>(map,0x28),h=at<int>(map,0x2c);
    check(w>0 && h>0 && w<=1024 && h<=1024 && w*h==at<int>(map,0x30),"map grid");
    int alive=0,cities=0,units=0,active=0,human=0;
    for(int id=0;id<64;++id){
        auto player=native<void*(*)(int)>(0x44d90)(id);
        if(!player || !at<unsigned char>(player,0x258))continue;
        check(at<int>(player,0xd8)==id,"player identity");
        alive++;
        if(at<unsigned char>(player,0x288))active++;
        if(native<bool(*)(void*)>(0x2f9830)(player))human++;
        cities+=at<int>(field(player,0x6d0),0xb8);
        units+=at<int>(field(player,0x6c8),0xb8);
    }
    int team=at<int>(field(game,0x258),4);
    int type=at<int>(field(game,0x258),8);
    const char* key="";
    if(team!=-1) {
        check(team>=0 && team<64 && type>=0,"winner range");
        auto victories=native<void*(*)()>(0x7d1ca0)();
        auto entry=native<void*(*)(void*,int)>(0x2210a0)(victories,type);
        check(entry && at<int>(entry,0x14)==type,"victory index");
        key=at<const char*>(entry,0x38);
        check(key && !std::strncmp(key,"VICTORY_",8) && std::strlen(key)<=128 &&
              std::strspn(key,"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==std::strlen(key),"victory key");
    }
    PROCESS_MEMORY_COUNTERS_EX mem{};
    check(GetProcessMemoryInfo(GetCurrentProcess(),reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&mem),sizeof mem)!=FALSE,"memory");
    std::fprintf(events,"{\"phase\":\"%s\",\"turn\":%d,\"width\":%d,\"height\":%d,\"alive\":%d,\"active\":%d,"
           "\"human\":%d,\"cities\":%d,\"units\":%d,\"jobs\":%u,\"consumed\":%zu,\"stream_bytes\":%zu,"
           "\"private_mib\":%.2f,\"working_mib\":%.2f,\"team\":%d,\"victory_type\":%d,\"key\":\"%s\"}\n",phase,turn,w,h,alive,active,human,cities,units,
           executed,stream.pos,stream.length,mem.PrivateUsage/1048576.,mem.WorkingSetSize/1048576.,
           team,type,key);
    return human;
}
// The engine copies configuration and gameplay state synchronously. Release both
// read-only views, the header dictionaries and the reader before advancing.
void applyHeader(void* ctx,bool fresh){
    fresh=fresh || GetFileAttributesW(L"..\\map-header.bin")!=INVALID_FILE_ATTRIBUTES;
    Input file(fresh?L"..\\map-header.bin":L"..\\save-source.bin");
    Reader header{};
    begin(header,file);
    check(word(header)==0x36564943 && word(header)==1,"archive header");
    Variant first(header);
    check(word(header)==16 && word(header)==1,"archive version");
    Variant second(header);
    check(word(header)==1,"settings version");
    Variant cfg(header);
    check(!fresh || header.pos==header.length,"map configuration length");
    finish(header);
    method<void(*)(void*,void*)>(ctx,core,ContextTable,36,0x591780)(ctx,cfg.data);
}
void restore(void* ctx){
    Input body(L"..\\save-stream.bin");
    begin(stream,body);
    int result=method<int(*)(void*,Reader*)>(ctx,core,ContextTable,46,0x590720)(ctx,&stream);
    check(!result && stream.pos==stream.length,"native restore");
    finish(stream);
    stream.data=nullptr;
}
void pragma(HMODULE db,void* connection,const char* sql){
    auto stmt=method<void*(*)(void*,const char*,int)>(connection,db,0xb8578,3,0x23a0)(connection,sql,-1);
    method<bool(*)(void*)>(stmt,db,0xb8cc8,4,0x4e10)(stmt);
    method<void(*)(void*)>(stmt,db,0xb8cc8,1,0x4600)(stmt);
}
#include "core_plugin.inl"
#include "core_lua.inl"
#include "core_seats.inl"
#include "core_new.inl"
#include "core_wire.inl"
#include "core_console.inl"
bool playGame(HMODULE xp,void* ctx,unsigned turns) {
    core=xp;
    script::Config config;
    SetUnhandledExceptionFilter(crash);
    auto loc=GetModuleHandleW(L"Localization_FinalRelease.dll");
    auto database=GetModuleHandleW(L"DatabaseDLL_FinalRelease.dll");
    auto open=exported<void*(*)(const char*,int,void*)>(database,
        "?CreateConnection@Database@@YAPEAVIDatabaseConnection1@1@PEBDHPEAVIDatabaseLogger@1@@Z",0x1020);
    auto locdb=open("..\\runtime\\DebugLocalization.sqlite",0x41,nullptr);
    auto start=exported<bool(*)(const wchar_t*,void*,const char*,bool,void*)>(loc,
        "?Initialize@Localization@@YA_NPEB_SPEAVIDatabaseConnection1@Database@@PEBD_NPEAVILocalizationLogger@1@@Z",0x192f0);
    check(locdb!=nullptr,"localization connection");
    auto inner=field(ctx,8);
    check(field(inner,0)==address(xp,0xa44fd0),"XP2 internal context");
    // Connection-local budgets only. Never persist settings into the snapshots.
    for(auto connection:{locdb,field(inner,0x50),field(inner,0x58)}){
        pragma(database,connection,"PRAGMA cache_size=-256");
        check(countRows(database,connection,"PRAGMA cache_size")==-256,"cache size");
    }
    check(start(L"..\\runtime\\icudt56l.dat",locdb,"en_US",false,nullptr),"localization init");
    // Native restoration runs before user scripts are registered.
    // The native scripting facade still builds event argument lists.
    app.bind(33,+[](void*)->void*{return nullptr;});
    app.bind(15,+[](void*){return 0;});
    app.bind(17,+[](void*){return 0;});
    app.bind(21,+[](void*){return 0;});
    resources.bind(0,+[](void*,const char*,bool)->void*{return nullptr;});
    static Service<18> args;
    resources.bind(8,+[](void*){return &args;});
    resources.bind(9,+[](void*,void*){});
    for(int i=1;i<=8;++i) args.bind(i,+[](void*,uintptr_t){});
    args.bind(9,+[](void*){return 0;});
    args.bind(17,+[](void*){return &resources;});
    for(auto i:{12,13,16,17}) resources.bind(i,+[](void*,const char*,void*,void*){return false;});
    resources.bind(18,+[](void*,int,const char*,void*){return true;});
    app.bind(22,+[](void*,int,void*){return 0;});
    logging.bind(7,+[](void*,uint32_t){return 0;});
    app.bind(45,+[](void*,int,int){return 0;});
    app.bind(4,+[](void*)->void*{return nullptr;});
    app.bind(13,+[](void*,int,unsigned){return false;});
    app.bind(26,+[](void*){return -1;});
    app.bind(35,+[](void*,unsigned){});
    app.bind(31,+[](void*,int val){return val;});
    static Variant* prefs=nullptr;
    Variant options;
    prefs=&options;
    app.bind(43,+[](void*,unsigned){return prefs->data;});
    app.bind(44,+[](void*){return prefs->data;});
    app.bind(12,+[](void*){return true;});
    app.bind(5,+[](void*)->void*{return nullptr;});
    app.bind(36,+[](void*){return false;});
    app.bind(10,+[](void*){return false;});
    app.bind(42,+[](void*,void*,void*){return false;});
    logging.bind(2,+[](void*,int){return false;});
    logging.bind(3,+[](void*){return false;});
    for(auto i:{20,23,24,25,38})app.bind(i,+[](void*){return 0;});
    logging.bind(6,+[](void*,uint32_t,int){});
    logging.bind(9,+[](void*,const wchar_t*,int,const char*)->void*{return nullptr;});
    // All XP2 work (including spawned lists) runs synchronously here.
    static int lockDepth=0;
    app.bind(6,+[](void*){return lockDepth!=0;});
    resources.bind(5,+[](void*){return 0;});
    app.bind(7,+[](void*){check(lockDepth>0,"host unlock");--lockDepth;});
    app.bind(8,+[](void*){++lockDepth;});
    app.bind(9,+[](void*){++lockDepth;return true;});
    app.bind(11,+[](void*){return false;});
    app.bind(28,+[](void*,const char*,void*){return false;});
    for(auto i:{29,30})app.bind(i,+[](void*,uint32_t){});
    // Send serialized single-player commands to the native inbound FIFO.
    static void* offline=nullptr;
    offline=ctx;
    app.bind(14,+[](void*,void* msg){
        if(wire::capture(msg))return;
        check(field(msg,0)==address(core,0xac0000) && at<size_t>(msg,16)>0,"outgoing command");
        method<void(*)(void*,int,void*)>(offline,core,ContextTable,70,0x590850)(offline,wire::session()?wire::side():0,msg);
    });
    cleanup.bind(0,+[](void*,void*,void*,void*){});
    applyHeader(ctx,config.fresh!=0);
    method<void(*)(void*)>(ctx,xp,ContextTable,8,0x5918b0)(ctx);
    auto game=field(inner,0x60);
    check(game && field(game,0)==address(xp,0xa451c0),"XP2 game");
    if(config.fresh)newGame(xp,ctx,game);
    else restore(ctx);
    for(auto connection:{locdb,field(inner,0x50),field(inner,0x58)})
        pragma(database,connection,"PRAGMA shrink_memory");
    auto wrapper=method<void*(*)(void*)>(ctx,xp,ContextTable,18,0x5901e0)(ctx);
    check(wrapper && field(wrapper,8)==game && *native<void**>(0xb8aa68)==game,"game identity");
    auto turn=method<int(*)(void*)>(wrapper,xp,0xa10f48,29,0x597a90);
    auto tick=method<void(*)(void*)>(wrapper,xp,0xa10f48,6,0x5979f0);
    int last=turn(wrapper);
    check(last>=1 && last<=100000,"invalid restored turn");
    check(lockDepth==1,"missing game lock");
    int humans=sample(config.fresh?"fresh":"restored",last,game);
    check(humans<=1 || config.seats,"multiple human seats require --take-seats");
    auto won=[&](){return at<int>(field(game,0x258),4)!=-1;};
    check(!won(),"already finished save");
    bool paired=config.interactive && wire::start(ctx);
    if(wire::session()){
        check(paired && humans==wire::seats && config.seats && (wire::seats==2 || config.fresh),"session seats");
        auto manager=native<void*(*)()>(0x305dc0)();
        if(native<int(*)(void*)>(0x63d200)(game)!=wire::side())
            check(native<bool(*)(void*,int,int,bool)>(0x307e20)(manager,wire::side(),-1,true),"session assign");
        check(native<int(*)(void*)>(0x63d200)(game)==wire::side(),"session local seat");
    }
    if(config.active)script::start(ctx,config);
    if(paired)wire::install(script::state);
    CorePlugin::open(xp,config.plugin[0]=='-'?nullptr:config.plugin,
                     +[](const char* code,int* value){return script::run(code,"extension",value);});
    auto update=method<void(*)(void*,bool)>(ctx,xp,ContextTable,44,0x5907c0);
    auto pending=method<bool(*)(void*)>(ctx,xp,ContextTable,72,0x590620);
    auto dispatch=method<void(*)(void*)>(ctx,xp,ContextTable,71,0x5907d0);
    if(config.seats && wire::side()>=0){
        check(humans==wire::seats,"human roster");
        // A mid-turn quicksave can still have minor AI players left to run.
        // Wait without Autoplay and never advance across the turn boundary.
        bool ready=false;
        for(unsigned n=0;n<1000 && !won() && turn(wrapper)==last;++n){
            check(script::run(wire::roster.c_str(),
                             "pair seats"),"pair seats");
            if(script::result=="1" && !pending(ctx)){ready=true;break;}
            if(pending(ctx))dispatch(ctx);
            if(!won())tick(wrapper);
            if(!won())update(ctx,true);
            script::publish();
        }
        check(ready && sample("pair_seats",last,game)==wire::seats,"pair human turn");
    }
    auto activateAuto=[&](){
        if(humans>1)takeSeats(xp,ctx,game);
        native<void(*)(int)>(0x42730)(0);
        native<void(*)(int)>(0x42720)(-1);
        native<void(*)(int)>(0x42740)(-1);
        native<void(*)(bool)>(0x42690)(true);
        update(ctx,true);
        check(sample("auto",last,game)==0,"autoplay incomplete");
    };
    // A solo D branch saved after advancing was already running native Autoplay.
    const bool resumeAuto=GetFileAttributesW(L"..\\solo-auto.allow")==FILE_ATTRIBUTE_ARCHIVE;
    if(resumeAuto){
        check(config.interactive && !wire::session() && humans<=1 && !config.fresh,"solo autoplay resume");
        activateAuto();
    }
    unsigned budget=0;
    for(unsigned t=0;t<turns && !won();t++){
        if(!budget){
            budget=config.interactive?console::request(last,turns-t,wrapper,ctx):turns;
            if(!budget)break;
        }
        --budget;
        if(t==0 && !wire::session() && !resumeAuto)activateAuto();
        for(unsigned n=0;n<1000 && turn(wrapper)==last && !won();++n){
            if(pending(ctx)) dispatch(ctx);
            if(!won()) tick(wrapper);
            if(!won()) update(ctx,true);
            wire::complete();
            script::publish();
        }
        if(turn(wrapper)==last && won())break;
        if(turn(wrapper)==last)sample("stalled",last,game);
        check(turn(wrapper)==last+1,"turn advancement");
        if(wire::session()){
            bool active=false;
            for(unsigned n=0;n<1000 && !won() && turn(wrapper)==last+1;++n){
                check(script::run(wire::roster.c_str(),"live seats"),"live seats");
                if(script::result=="1" && !pending(ctx)){active=true;break;}
                if(pending(ctx))dispatch(ctx);
                tick(wrapper); update(ctx,true); wire::complete(); script::publish();
            }
            // A native victory has no next human phase. Only a completed
            // world transition with an actual winning team can end this wait.
            if(!active && !won())sample("live_stalled",turn(wrapper),game);
            check((active || won()) && turn(wrapper)==last+1,"live turn stalled");
        }
        sample("turn",++last,game);
        CorePlugin::turn(last);
    }
    if(won()) sample("victory",last,game);
    check(lockDepth==1,"unexpected game lock depth");
    for(const auto& list:lists)check(!list.size,"job queue not empty");
    wire::stop();
    CorePlugin::close();
    if(config.active)script::receipt(config,wire::session());
    bool acknowledged=handshake();
    if(config.active)script::stop();
    method<void(*)(void*)>(wrapper,xp,0xa10f48,1,0x596e10)(wrapper);
    method<void(*)(void*)>(ctx,xp,ContextTable,9,0x5918a0)(ctx);
    check(exported<bool(*)()>(loc,"?Shutdown@Localization@@YA_NXZ",0x19980)(),"localization shutdown");
    method<void(*)(void*)>(locdb,database,0xb8578,1,0x1a80)(locdb);
    check(lockDepth==0,"game lock not released");
    return acknowledged;
}
