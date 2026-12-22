// Steam XP2 .74. CombatResultParameters is registered by XP2 (0x5b3189).
// CombatTypes and WMDStatus come from the DX11 app's registrar (0x15ee5e).
void initCombat(){
    check(run(R"lua(
        local p = CombatResultParameters
        assert(p and p.ATTACKER == 1431908133 and p.DEFENDER == -1632097141
                 and p.ID == 1472654640 and p.COMBAT_TYPE == -2102924904)
        CombatTypes = {
            MELEE=748940753, RANGED=784649805, BOMBARD=1338578493,
            AIR=1184946373, ICBM=1640240290, RELIGIOUS=1580168296
        }
        WMDStatus = {
            WMD_NONE=-1507201801, WMD_OK=447518686, WMD_FAIL_NOT_CAPABLE=-1072418246,
            WMD_FAIL_NO_ATTACKER=1885064494, WMD_FAIL_ATTACKER_LOW_HEALTH=-106498130
        }
        return true
    )lua","combat constants"),"XP2 combat constants");
}

namespace combat {
// XP2 0x163c30 writes a dictionary with four side dictionaries (0x1637f0).
// Keep the exact signed keys and types. Entries follow their parent in order.
// No engine references or Lua handles survive the app callback.
struct Snapshot {
    struct Entry { int key; unsigned kind; int a,b,c; };
    std::vector<Entry> data;
    std::vector<std::string> strings;
    size_t bytes=0;

    void preview(void* array,Entry& item){
        // Report text is an array of UTF-8 strings (0x5fd5d0).
        auto first=static_cast<unsigned char*>(field(array,0x28));
        auto span=at<uintptr_t>(array,0x30)-reinterpret_cast<uintptr_t>(first);
        check((first || !span) && span%property::stride==0 &&
              span/property::stride<=2048-strings.size(),"combat text count");
        item.a=static_cast<int>(strings.size());
        item.b=static_cast<int>(span/property::stride);
        for(int i=0;i<item.b;++i){
            auto value=first+i*property::stride;
            check(at<uint16_t>(value,0)==5,"combat text kind");
            auto text=at<const char*>(value,8);
            auto n=text?strnlen(text,65537):0;
            check(n<=65536 && bytes+n<=1024*1024,"combat text size");
            bytes+=n;
            strings.emplace_back(text?text:"",n);
        }
    }
    void capture(void* dict,unsigned level=0){
        unsigned count=method<unsigned(*)(void*)>(dict,core,0xabf160,59,0x84e270)(dict);
        check(count<=128 && level<=1,"combat dictionary size");
        auto end=static_cast<unsigned char*>(dict)+0x30;
        auto next=native<void*(*)(void*)>(0x994df0);
        for(auto node=field(dict,0x38);node!=end;node=next(node)){
            check(node && count && data.size()<512,"combat dictionary node");
            --count;
            auto value=static_cast<unsigned char*>(node)+0x28;
            Entry item{at<int>(node,0x20),at<uint16_t>(value,0),0,0,0};
            switch(item.kind){
                case 1:item.a=at<unsigned char>(value,8);break;
                case 2:case 3:item.a=at<int>(value,8);break;
                case 10:{
                    auto index=data.size();
                    data.push_back(item);
                    capture(field(value,8),level+1);
                    data[index].a=static_cast<int>(data.size());
                    continue;
                }
                case 11:preview(field(value,8),item);break;
                case 13:{
                    auto pos=field(value,8);
                    item.a=at<int>(pos,0);
                    item.b=at<int>(pos,4);
                    break;
                }
                case 0x400:{
                    // ComponentID, same signed layout as XP2's Lua push at 0x265b0.
                    auto id=field(value,8);
                    item.a=at<int16_t>(id,0);
                    item.b=at<int16_t>(id,2);
                    item.c=at<int>(id,4);
                    break;
                }
                default:fail("unsupported combat result kind");
            }
            data.push_back(item);
        }
        check(!count,"combat dictionary count");
    }
    static void table(int array,int keys){
        api<void(*)(void*,int,int)>("?lua_createtable@@YAXPEAUlua_State@@HH@Z",0x30e30)(state,array,keys);
    }
    static void set(){
        api<void(*)(void*,int)>("?lua_rawset@@YAXPEAUlua_State@@H@Z",0x189f0)(state,-3);
    }
    static void member(const char* key,int value){
        pushString(key,strlen(key));
        pushInt(value);
        set();
    }
    void push(size_t i,size_t end) const{
        table(0,16);
        while(i<end){
            const auto& item=data[i++];
            pushInt(item.key);
            switch(item.kind){
                case 1:pushBool(item.a!=0);break;
                case 2:case 3:pushInt(item.a);break;
                case 10:push(i,item.a);i=item.a;break;
                case 11:
                    table(item.b,0);
                    for(int j=0;j<item.b;++j){
                        const auto& s=strings[item.a+j];
                        pushInt(j+1);
                        pushString(s.data(),s.size());
                        set();
                    }
                    break;
                case 13:table(0,2);member("x",item.a);member("y",item.b);break;
                case 0x400:
                    table(0,3);
                    member("player",item.a);member("type",item.b);member("id",item.c);
                    break;
                default:fail("invalid combat snapshot");
            }
            set();
        }
    }
};
}

bool receiveCombat(uint32_t kind,void* params,Pending& event){
    if(kind!=0x8256dbe1)return false; // XP2 0x15d5f9, GameCoreEvent.Combat
    combat::Snapshot copy;
    copy.data.reserve(96);
    copy.capture(params);
    event.name="Combat";
    event.extra=[snapshot=std::move(copy)](){
        property::reserve(12);
        snapshot.push(0,snapshot.data.size());
    };
    return true;
}
