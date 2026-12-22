// In-process HKS. All game handles come from XP2's own Gameplay registrar.
namespace script {
static void* state=nullptr;
static HMODULE hks;
static std::string result;
static bool returnedTrue;
struct Config {
    unsigned active=0, scripts=0, probes=0, interactive=0, seats=0, fresh=0;
    char plugin[66]="-";
    Config(){
        FILE* f=nullptr;
        auto err=fopen_s(&f,"..\\runtime\\options.txt","rb");
        if(err==ENOENT)return;
        check(!err && fscanf_s(f,"%u%u%u%u%u%u%65s",&active,&scripts,&probes,&interactive,&seats,
              &fresh,plugin,static_cast<unsigned>(sizeof plugin))==7 && fgetc(f)=='\n' && fgetc(f)==EOF &&
              !fclose(f) && active<=1 && scripts<=64 && probes<=64-scripts && interactive<=1 &&
              seats<=1 && fresh<=1 && (!strcmp(plugin,"-") ||
              (strlen(plugin)==64 && strspn(plugin,"0123456789abcdef")==64)) &&
              (active || !(scripts || probes || interactive || plugin[0]!='-')),"runtime options");
    }
};
template<class Fn> Fn api(const char* name,uintptr_t rva){return exported<Fn>(hks,name,rva);}
void top(int n){api<void(*)(void*,int)>("?lua_settop@@YAXPEAUlua_State@@H@Z",0x39e10)(state,n);}
int depth(){return api<int(*)(void*)>("?lua_gettop@@YAHPEAUlua_State@@@Z",0x16ef0)(state);}
bool run(const char* code,const char* label,int* number=nullptr) {
    int base=depth();
    auto compile=api<int(*)(void*,const char*,size_t,const char*)>("?luaL_loadbuffer@@YAHPEAUlua_State@@PEBD_K1@Z",0x17a00);
    auto call=api<int(*)(void*,int,int,int)>("?lua_pcall@@YAHPEAUlua_State@@HHH@Z",0x39cc0);
    auto text=api<const char*(*)(void*,int,size_t*)>("?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z",0x39ea0);
    auto kind=api<int(*)(void*,int)>("?lua_type@@YAHPEAUlua_State@@H@Z",0x39ef0);
    auto boolean=api<bool(*)(void*,int)>("?lua_toboolean@@YA_NPEAUlua_State@@H@Z",0x39e60);
    bool ok=!compile(state,code,strlen(code),label) && !call(state,0,1,0);
    int type=kind(state,-1);
    size_t length=0;
    if(number && type!=3)ok=false;
    if(number && ok){
        auto n=api<double(*)(void*,int)>("?lua_tonumber@@YANPEAUlua_State@@H@Z",0x39eb0)(state,-1);
        ok=n>=INT_MIN && n<=INT_MAX && static_cast<int>(n)==n;
        if(ok)*number=static_cast<int>(n);
    }
    returnedTrue=false;
    if(type==1) {
        bool yes=boolean(state,-1);
        result=yes?"true":"false";
        ok=ok && yes;
        returnedTrue=ok;
    } else {
        const char* value=text(state,-1,&length);
        result=value?std::string(value,length):type==0?"nil":"object";
    }
    if(!ok) fprintf(stderr,"failed %s (%d): %.1500s\n",label,type,result.c_str());
    top(base);
    return ok;
}
void load(const char* file,bool probe=false) {
    std::string path=std::string("..\\runtime\\")+file;
    FILE* f=nullptr;
    check(!fopen_s(&f,path.c_str(),"rb") && !fseek(f,0,SEEK_END),"script open");
    long size=ftell(f);
    check(size>0 && size<=16*1024*1024 && !fseek(f,0,SEEK_SET),"script length");
    std::string text(size,'\0');
    check(fread(text.data(),1,size,f)==text.size() && !fclose(f) &&
          text.find('\0')==std::string::npos && text[0]!=27,"script source");
    check(run(text.c_str(),file) && (!probe || returnedTrue),file);
}
// App-side scalar Variant conversions for XP2 Get/SetProperty.
void pushInt(int n){api<void(*)(void*,int)>("?lua_pushinteger@@YAXPEAUlua_State@@H@Z",0x32a40)(state,n);}
void pushBool(bool value){
    uintptr_t obj[2];
    api<void*(*)(void*,void*,bool)>("?PushBoolean@LuaState@LuaPlus@@QEAA?AVLuaStackObject@2@_N@Z",0x184d0)(state,obj,value);
}
void pushString(const char* value,size_t len){
    uintptr_t obj[2];
    api<void*(*)(void*,void*,const char*,size_t)>("?PushLString@LuaState@LuaPlus@@QEAA?AVLuaStackObject@2@PEBD_K@Z",0x187c0)(state,obj,value,len);
}
void pushNil(){api<void(*)(void*)>("?lua_pushnil@@YAXPEAUlua_State@@@Z",0x39d00)(state);}
void pushNumber(double value){api<void(*)(void*,double)>("?lua_pushnumber@@YAXPEAUlua_State@@N@Z",0x32d10)(state,value);}
#include "core_values.inl"
#include "core_events.inl"
void start(void* ctx,const Config& config){
    resources.bind(20,&readProperty);
    resources.bind(23,&writeProperty);
    hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    state=api<void*(*)()>("?luaL_newstate@@YAPEAUlua_State@@XZ",0x38fb0)();
    check(state,"gameplay state");
    api<void(*)(void*)>("?luaL_openlibs@@YAXPEAUlua_State@@@Z",0x39080)(state);
    load("host.lua");
    auto reg=method<void*(*)(void*)>(ctx,core,ContextTable,13,0x590480)(ctx);
    method<void(*)(void*,void*)>(reg,core,0xa12728,2,0x5a1de0)(reg,state);
    top(0);
    // The editor owns a different map. Its index resolver divides by a
    // zero width in this host. Do not expose it to Gameplay regression code.
    check(run("if WorldBuilder then WorldBuilder.MapManager=nil end;return true",
              "disable editor lookup"),"unsupported WorldBuilder map");
    bindEvents();
    load("info.lua");
    load("congress.lua");
    for(unsigned i=0;i<config.scripts+config.probes;++i){
        char name[32];sprintf_s(name,"input%u.lua",i);
        load(name,i>=config.scripts);
    }
    result="ready";
}
void receipt(const Config& config,bool paired){
    int callbacks=0;
    check(run("return LLQACallbacks()","callbacks",&callbacks),"callback count");
    check(run("return LLQAUnbridged()","subscriptions") && result.size()<=16384 &&
          strspn(result.c_str(),"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_,")==result.size(),
          "queued subscription names");
    fprintf(events,"{\"phase\":\"gameplay\",\"scripts\":%u,\"probes\":%u,\"native_events\":%u,"
                   "\"published\":%u,\"callbacks\":%d,\"queued_events\":%u,\"filters\":%u,"
                   "\"unbridged\":\"%s\",\"delivered\":{",config.scripts,config.probes,nativeEvents,published,callbacks,
                   queuedEvents,filters,result.c_str());
    bool first=true;
    for(const auto& pair:delivered){
        fprintf(events,"%s\"%s\":%u",first?"":",",pair.first.c_str(),pair.second);
        first=false;
    }
    fprintf(events,"},\"notifications\":{");
    first=true;
    for(const auto& pair:notifications){
        fprintf(events,"%s\"%s\":%u",first?"":",",pair.first.c_str(),pair.second);
        first=false;
    }
    fputc('}',events);
    fprintf(events,"}\n");
    fflush(events);
}
void stop(){
    api<void(*)(void*)>("?lua_close@@YAXPEAUlua_State@@@Z",0x392c0)(state);
    state=nullptr;
}
}
