// Gameplay provides synchronous GameEvents. The native app event queue is a
// distinct interface. Keep scalar copies of recognized events until tick ends.
static unsigned published,nativeEvents,queuedEvents,filters;
struct Args:Service<18>{
    struct Item {int tag;int value;};
    std::vector<Item> items;
    std::vector<std::string> texts;
    bool unsupported=false;
    // Synchronous EXECUTE_SCRIPT only. The source survives until notify returns.
    std::vector<void*> vectors;
    void add(int tag,int value){
        check(items.size()<24,"event argument count");
        items.push_back({tag,value});
    }
    Args(){
        for(int i=1;i<=6;++i)bind(i,+[](Args* self){self->unsupported=true;});
        bind(2,+[](Args* self,void* dict){
            if(!dict || field(dict,0)!=address(core,0xabf9f8)){self->unsupported=true;return;}
            self->add(12,static_cast<int>(self->vectors.size()));
            self->vectors.push_back(dict);
        });
        bind(5,+[](Args* self,int n){self->add(2,n);});
        bind(6,+[](Args* self,const char* text,size_t n){
            check(text && n<=65536,"event string");
            self->add(5,static_cast<int>(self->texts.size()));
            self->texts.emplace_back(text,n);
        });
        bind(7,+[](Args* self,bool yes){self->add(1,yes?1:0);});
        bind(8,+[](Args* self){self->add(0,0);});
        bind(9,+[](Args* self){return static_cast<int>(self->items.size());});
        bind(17,+[](Args*){return &resources;});
    }
};
void function(const char* name){
    static auto get=api<void(*)(void*,int,const char*)>("?lua_getfield@@YAXPEAUlua_State@@HPEBD@Z",0x39430);
    get(state,-10002,name);
}
int invoke(int count,const char* label){
    static auto call=api<int(*)(void*,int,int,int)>("?lua_pcall@@YAHPEAUlua_State@@HHH@Z",0x39cc0);
    static auto integer=api<int(*)(void*,int)>("?lua_tointeger@@YAHPEAUlua_State@@H@Z",0x39e90);
    if(call(state,count,1,0)){
        size_t size=0;
        auto text=api<const char*(*)(void*,int,size_t*)>("?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z",0x39ea0)(state,-1,&size);
        fprintf(stderr,"callback %s: %.1500s\n",label,text?text:"error");
        fail("Gameplay callback");
    }
    int answer=integer(state,-1);
    top(-2);
    return answer;
}
void arguments(Args* args){
    property::reserve(32);
    if(args)for(auto item:args->items){
        if(item.tag==2)pushInt(item.value);
        else if(item.tag==1)pushBool(item.value!=0);
        else if(item.tag==12){
            auto v=args->vectors.at(item.value);
            auto count=native<unsigned(*)(void*)>(0x9a5de0)(v);
            check(count<=1024,"script payload size");
            auto names=field(v,0x20);
            api<void(*)(void*,int,int)>("?lua_createtable@@YAXPEAUlua_State@@HH@Z",0x30e30)(state,0,count);
            for(unsigned i=0;i<count;++i){
                uint32_t key=0;
                auto value=native<void*(*)(void*,unsigned,uint32_t*)>(0x9a5e30)(v,i,&key);
                const char* name=nullptr;
                if(names)native<bool(*)(void*,uint32_t,void*,const char**)>(0x9a3ec0)(names,key,nullptr,&name);
                if(name)pushString(name,strlen(name)); else pushInt(static_cast<int>(key));
                property::push(value,0);
                api<void(*)(void*,int)>("?lua_rawset@@YAXPEAUlua_State@@H@Z",0x189f0)(state,-3);
            }
        }
        else if(item.tag==5){
            const auto& s=args->texts[item.value];
            pushString(s.data(),s.size());
        }else pushNil();
    }
}
// XP2 supplies the last argument as an in/out dictionary. Use the game's
// table converter after Lua, preserving its choice of native Variant kinds.
bool filter(void*,const char* name,Args* args,void* dict){
    check(name && dict,"mutable event");
    int base=depth();
    function("LLQAFilter");
    pushString(name,strlen(name));
    pushBool(args && args->unsupported);
    arguments(args);
    property::container(dict,nullptr,0);
    auto call=api<int(*)(void*,int,int,int)>("?lua_pcall@@YAHPEAUlua_State@@HHH@Z",0x39cc0);
    if(call(state,depth()-base-1,1,0)){
        fprintf(stderr,"filter %s: %.1500s\n",name,property::text(-1));
        fail("mutable Gameplay callback");
    }
    bool changed=property::type(-1)!=0;
    if(changed){
        check(property::type(-1)==5,"event dictionary");
        property::reserve(4*property::maxLevels+8);
        property::Validator{}.table(depth(),0);
        native<void(*)(void*,int,void*)>(0x9af920)(state,depth(),dict);
        ++filters;
    }
    top(base);
    return changed;
}
static std::map<std::string,unsigned> notifications;
bool notify(const char* name,const char* mode,Args* args,bool* out){
    check(name && strlen(name)<256,"event name");
    int base=depth();
    function("LLQAEvent");
    pushString(name,strlen(name));
    pushString(mode,strlen(mode));
    pushBool(args && args->unsupported);
    arguments(args);
    int answer=invoke(depth()-base-1,name);
    ++nativeEvents;
    // Count engine notifications, never calls made by a Lua test.
    const auto len=strlen(name);
    if(len && strspn(name,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")==len)
        ++notifications[name];
    else ++notifications["_other"];
    if(answer && out)*out=answer==2;
    return answer!=0;
}
struct Pending {
    const char* name;
    int size,player;
    bool initial,plot;
    int x,y,details[6];
    std::function<void()> extra;
};
// Only count native app messages after a successful publish. Lua .Call
// and synthetic publish-complete notifications cannot change these counts.
static std::map<std::string,unsigned> delivered;
void* eventValue(void* params,uint32_t key){
    check(params,"native event dictionary");
    return native<void*(*)(void*,uint32_t)>(0x99f5d0)(params,key);
}
int eventInt(void* params,uint32_t key){
    auto v=eventValue(params,key);
    check(v,"native event field");
    auto type=at<uint16_t>(v,0);
    check(type>=1 && type<=3,"native integer event field");
    return type==1?at<unsigned char>(v,8):at<int>(v,8);
}
std::pair<int,int> eventXY(void* params,uint32_t key=0x8c468e3c){
    auto v=eventValue(params,key);
    // XP2 uses either an opaque array of one 8-byte pair or its native XY tag.
    check(v && (at<uint16_t>(v,0)==13 || (at<uint16_t>(v,0)==0 &&
          at<unsigned>(v,16)==8 && (at<unsigned>(v,20)&0xffffff)==1)),"native plot coordinates");
    auto xy=field(v,8);
    check(xy,"empty native plot coordinates");
    return {at<int>(xy,0),at<int>(xy,4)};
}
#include "core_post.inl"
#include "core_city_events.inl"
#include "core_move_events.inl"
#include "core_unit_events.inl"
#include "core_combat_events.inl"
#include "core_rules_events.inl"
static std::vector<Pending> queue;
int receive(void*,uint32_t kind,void* params){
    Pending event{};
    switch(kind){
        case 0x8953f126:event.name="PlayerTurnActivated";event.size=2;break;
        case 0x6c4dc5c4:event.name="PlayerTurnDeactivated";event.size=1;break;
        case 0x1e39e493:event.name="PreTurnBegin";break;
        case 0x21535587:event.name="TurnBegin";break;
        case 0x66ade3b3:event.name="TurnEnd";break;
        case 0x30ae2a3d:event.name="ImprovementChanged";event.plot=true;break;
        case 0xe5b20b82:event.name="ImprovementAddedToMap";event.plot=true;break;
        case 0xb1a27578:event.name="ImprovementRemovedFromMap";event.plot=true;event.size=1;break;
        default:
            if(!receiveCity(kind,params,event) && !receiveUnit(kind,params,event) &&
               !receiveMove(kind,params,event) && !receiveCombat(kind,params,event) &&
               !receiveRules(kind,params,event))return 0;
            check(event.name && event.extra,"extended app event");
            break;
    }
    auto value=[&](uint32_t key){
        auto v=native<void*(*)(void*,uint32_t)>(0x99f5d0)(params,key);
        check(v!=nullptr,"native event argument");
        return at<int>(v,8);
    };
    if(event.plot){
        // XP2's event dictionary is destroyed when the callback returns.
        auto coords=native<void*(*)(void*,uint32_t)>(0x99f5d0)(params,0x8c468e3c);
        auto xy=field(coords,8);
        event.x=at<int>(xy,0);
        event.y=at<int>(xy,4);
        if(!event.size){
            // Snapshot every change, including two changes in the same tick.
            // The last flag comes from the improvement, not the plot's generic properties.
            auto map=native<void*(*)()>(0x44d40)();
            auto lookup=field(field(map,0),0x50);
            check((uintptr_t)lookup-(uintptr_t)core<0x9b5000,"map lookup ABI");
            auto plot=reinterpret_cast<void*(*)(void*,void*)>(lookup)(map,xy);
            check(at<short>(plot,0x28)==event.x && at<short>(plot,0x2a)==event.y,"event plot");
            event.details[0]=at<short>(plot,0x44);
            event.details[1]=at<signed char>(plot,0x46);
            event.details[2]=at<short>(plot,0x40);
            event.details[3]=at<unsigned char>(plot,0x4d)&1;
            event.details[4]=native<int(*)(void*)>(0x5f610)(plot)>0;
            event.details[5]=native<bool(*)(void*)>(0x5ffa0)(plot)?1:0;
        }
    }
    if(event.size)event.player=value(0xd6fcf3e4);
    if(event.size==2)event.initial=(value(0xa1fbc372)&255)!=0;
    check(queue.size()<65536,"app event queue limit");
    queue.push_back(std::move(event));
    return 0;
}
static bool publishing=false;
void publish();
int flushBatch(void* vm){
    check(vm==state && depth()==0,"event flush arguments");
    publish();
    return 0;
}
void bindEvents(){
    initCombat();
    struct Reg {const char* name; int(*fn)(void*);};
    const Reg methods[]{{"Publish",flushBatch},{"HasTradingPost",hasTradingPost},{nullptr,nullptr}};
    api<void(*)(void*,const char*,const Reg*)>("?luaL_register@@YAXPEAUlua_State@@PEBDPEBUluaL_Reg@@@Z",
                                              0x39240)(state,"XP2Host",methods);
    top(-2);
    resources.bind(8,+[](void*){return new Args();});
    resources.bind(9,+[](void*,Args* args){delete args;});
    resources.bind(12,+[](void*,const char* name,Args* args,bool* out){return notify(name,"Call",args,out);});
    resources.bind(13,&filter);
    resources.bind(16,+[](void*,const char* name,Args* args,bool* out){return notify(name,"TestAll",args,out);});
    resources.bind(17,+[](void*,const char* name,Args* args,bool* out){return notify(name,"TestAny",args,out);});
    app.bind(20,&receive);
}
void publish(){
    if(!state)return;
    check(!publishing,"recursive event flush");
    publishing=true;
    std::vector<Pending> batch;
    batch.swap(queue);
    for(const auto& event:batch){
        int base=depth();
        property::reserve(32);
        function("LLQAQueued");
        pushString(event.name,strlen(event.name));
        int count=event.size;
        if(event.plot){
            pushInt(event.x);
            pushInt(event.y);
            count+=2;
            if(!event.size){
                for(int n:event.details)pushInt(n);
                count+=6;
            }
        }
        if(event.size)pushInt(event.player);
        if(event.size==2)pushBool(event.initial);
        if(event.extra){
            event.extra();
            count=depth()-base-2;
            check(count>=1 && count<=24,"app event argument count");
        }
        invoke(count+1,event.name);
        check(depth()==base,"app event stack");
        ++delivered[event.name];
        ++queuedEvents;
    }
    function("LLQAPublish");
    invoke(0,"GameCoreEventPublishComplete");
    ++published;
    publishing=false;
}
