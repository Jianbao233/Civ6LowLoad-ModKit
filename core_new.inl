// Only for the private PC .74 XP2 worker, after applyHeader and context[8].
// A fixed laboratory map in a fresh HavokScript state. No script path from
// the supplied configuration is opened, and no save state stream is read.
namespace newMap {
using Lua = void*;
using Callback = int(*)(Lua);
static HMODULE hks;
static void* api;
static Lua active;
static unsigned calls;
static int grass,plains;
static int seed=-1;
static unsigned mapSeed,terrainId,plainCount;
static int verifiedStarts;
static bool imported;
static unsigned featureCount,resourceCount;
template<class Fn> Fn h(const char* name,uintptr_t rva) { return exported<Fn>(hks,name,rva); }
static int protectedCall(Lua state,Callback callback,void* arg) {
    return h<int(*)(Lua,Callback,void*)>("?lua_cpcall@@YAHPEAUlua_State@@P6AH0@ZPEAX@Z",0x14180)(state,callback,arg);
}
static int compile(Lua state,const char* chunk) {
    return h<int(*)(Lua,const char*)>("?luaL_loadstring@@YAHPEAUlua_State@@PEBD@Z",0x38e50)(state,chunk);
}
static void error(Lua state,const char* operation) {
    auto text=h<const char*(*)(Lua,int,size_t*)>("?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z",0x39ea0)(state,-1,nullptr);
    std::fprintf(stderr,"map %s: %.512s\n",operation,text?text:"unknown script error");
    fail(operation);
}
static Lua create(void*,const char* name,bool) {
    check(name && !active && !std::strcmp(name,"Map Script"),"unexpected XP2 script");
    active=h<Lua(*)()>("?luaL_newstate@@YAPEAUlua_State@@XZ",0x38fb0)();
    check(active!=nullptr,"map Lua state");
    // Open only the Lua base library. No packages, debug, OS or I/O libraries.
    if(protectedCall(active,h<Callback>("?luaopen_base@@YAHPEAUlua_State@@@Z",0xc180),nullptr))
        error(active,"map base library");
    method<void(*)(void*,Lua)>(api,core,0xa12728,2,0x5a1de0)(api,active);
    return active;
}
static void close(void*,Lua state) {
    check(state && state==active,"map close");
    h<void(*)(Lua)>("?lua_close@@YAXPEAUlua_State@@@Z",0x392c0)(state);
    active=nullptr;
}
static bool execute(void*,Lua state,int nargs,int results) {
    check(state && state==active,"map call");
    if(h<int(*)(Lua,int,int,int)>("?lua_pcall@@YAHPEAUlua_State@@HHH@Z",0x39cc0)(state,nargs,results,0))
        error(state,"map call");
    return true;
}
static bool dispatch(void*,Lua state,Callback callback,void* arg) {
    check(state && state==active && arg,"map callback");
    check(calls<2 && callback==native<Callback>(calls ? 0x5ce060 : 0x5ce160),
          "unexpected XP2 map callback");
    if(protectedCall(state,callback,arg))error(state,"map callback");
    ++calls;
    if(calls==2){
        if(compile(state,"return verifiedStarts"))error(state,"map receipt");
        execute(nullptr,state,0,1);
        verifiedStarts=h<int(*)(Lua,int)>("?lua_tointeger@@YAHPEAUlua_State@@H@Z",0x39e90)(state,-1);
        h<void(*)(Lua,int)>("?lua_settop@@YAXPEAUlua_State@@H@Z",0x39e10)(state,-2);
        check(verifiedStarts>=2 && verifiedStarts<=16,"map start count");
    }
    return true;
}
static bool loadImported(Lua state) {
    Input source(L"..\\real-map.bin");
    constexpr unsigned n=44*26;
    check(source.size==4*n+32+40 && seed<0,"real map format");
    auto data=static_cast<const unsigned char*>(source.data);
    terrainId=2166136261u;
    for(unsigned i=0;i<source.size;++i)terrainId=(terrainId^data[i])*16777619u;
    // The controller checks this fingerprint, SHA-256 and every tile on readback.
    std::string script="function GenerateMap()\n local tiles={";
    for(unsigned i=0;i<4*n;i+=4){
        check(data[i]<=16 && data[i+1]<=40 && data[i+2]<=53 &&
              data[i+3]==(data[i+2]?1:0),"map index");
        featureCount+=data[i+1]!=0;
        resourceCount+=data[i+2]!=0;
        for(unsigned j=0;j<4;++j)script+=std::to_string(data[i+j])+",";
    }
    script+="}\n local starts={";
    for(unsigned i=4*n;i<4*n+32;i+=2){
        auto index=data[i]+256u*data[i+1];
        check(index<n,"map start index");
        script+=std::to_string(index)+",";
    }
    script+="}\n local sizes={";
    for(unsigned i=4*n+32;i<source.size;++i){
        check(data[i]<=4,"invalid multi-plot size");
        script+=std::to_string(data[i])+",";
    }
    script+=R"map(}
        local w,h=Map.GetGridSize()
        assert(w==44 and h==26 and #tiles==4*w*h)
        local majors=PlayerManager.GetAliveMajorIDs()
        local minors=PlayerManager.GetAliveMinorIDs()
        assert(#majors>=2 and #majors<=8 and #minors<=8)
        for i=0,w*h-1 do
            TerrainBuilder.SetTerrainType(Map.GetPlotByIndex(i),tiles[i*4+1])
        end
        AreaBuilder.Recalculate()
        TerrainBuilder.AnalyzeChokepoints()
        TerrainBuilder.StampContinents()
        local multi={}
        for i=0,w*h-1 do
            local p=Map.GetPlotByIndex(i)
            local f=tiles[i*4+2]-1
            local r=tiles[i*4+3]-1
            if f>=0 and sizes[f+1]>1 then
                multi[f]=multi[f] or {}
                multi[f][#multi[f]+1]=i
            elseif f>=0 then TerrainBuilder.SetFeatureType(p,f) end
            if r>=0 then ResourceBuilder.SetResourceType(p,r,tiles[i*4+4]) end
        end
        for f=0,39 do
            if multi[f] then
                assert(#multi[f]==sizes[f+1])
                TerrainBuilder.SetMultiPlotFeatureType(multi[f],f)
            end
        end
        local count=0
        local function place(id,index)
            local player=Players[id]
            player:SetStartingPlot(Map.GetPlotByIndex(index))
            local plot=player:GetStartingPlot()
            assert(plot and plot:GetIndex()==index,"starting plot readback")
            count=count+1
        end
        for i,id in ipairs(majors) do place(id,starts[i]) end
        for i,id in ipairs(minors) do place(id,starts[8+i]) end
        for i=0,w*h-1 do
            local p=Map.GetPlotByIndex(i)
            assert(p:GetTerrainType()==tiles[i*4+1],"terrain mismatch "..i)
            assert(p:GetFeatureType()==tiles[i*4+2]-1,"feature mismatch "..i)
            assert(p:GetResourceType()==tiles[i*4+3]-1,"resource mismatch "..i)
            assert(p:GetResourceCount()==tiles[i*4+4],"resource amount mismatch "..i)
        end
        verifiedStarts=count
    end)map";
    if(compile(state,script.c_str()))error(state,"real map compile");
    return execute(nullptr,state,0,0);
}
static bool load(void*,Lua state,const wchar_t*) {
    check(state && state==active,"map load");
    imported=GetFileAttributesW(L"..\\real-map.bin")!=INVALID_FILE_ATTRIBUTES;
    if(imported)return loadImported(state);
    char script[8192];
    std::string cells;
    unsigned prng=mapSeed;
    terrainId=2166136261u;
    for(unsigned i=0;i<44*26;++i){
        prng=1664525u*prng+1013904223u;
        const bool flat=seed>=0 && (prng>>24)<80;
        cells+=flat?'p':'g';
        plainCount+=flat;
        terrainId=(terrainId^(flat?1u:0u))*16777619u;
    }
    std::string bits;
    for(char c:cells)bits+=c=='p'?"1,":"0,";
    check(sprintf_s(script,R"map(
        function GenerateMap()
            local w,h=Map.GetGridSize()
            assert(w==44 and h==26,"requires a 44 x 26 Duel grid")
            local majors=PlayerManager.GetAliveMajorIDs()
            local minors=PlayerManager.GetAliveMinorIDs()
            assert(#majors>=2 and #majors<=8 and #minors<=8,"requires 2 major and <=8 minor slots")
            local grass,plains,rotation=%d,%d,%d
            local terrain={}
            local i=0
            local function fill(cell) terrain[i]=cell and plains or grass; i=i+1 end
            local values={%s}
            for j=1,1144 do fill(values[j]==1) end
            for i=0,w*h-1 do
                TerrainBuilder.SetTerrainType(Map.GetPlotByIndex(i),terrain[i])
            end
            AreaBuilder.Recalculate()
            TerrainBuilder.AnalyzeChokepoints()
            TerrainBuilder.StampContinents()
            for i=0,w*h-1 do
                assert(Map.GetPlotByIndex(i):GetTerrainType()==terrain[i],"terrain readback")
            end
            local count=0
            local function place(id,x,y)
                local player=Players[id]
                player:SetStartingPlot(Map.GetPlot(x,y))
                local plot=player:GetStartingPlot()
                assert(plot and plot:GetX()==x and plot:GetY()==y,"starting plot readback")
                count=count+1
            end
            if #majors==2 then
                place(majors[1],10,13)
                place(majors[2],32,13)
            else
                local starts={{10,9},{32,9},{21,9},{10,17},{32,17},{21,17},{3,13},{39,13}}
                for i,id in ipairs(majors) do
                    local point=starts[1+(i-1+rotation)%%#majors]
                    place(id,point[1],point[2])
                end
            end
            local x,y=5,4
            for i,id in ipairs(minors) do
                place(id,x,y)
                if y==4 then y=21 else x=x+11 y=4 end
            end
            assert(count==#majors+#minors)
            verifiedStarts=count
        end
    )map",grass,plains,seed<0?0:seed,bits.c_str())>0,"map fixture");
    if(compile(state,script))error(state,"map compile");
    return execute(nullptr,state,0,0);
}
}
void newGame(HMODULE xp,void* ctx,void* game) {
    using namespace newMap;
    hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    check(hks && core==xp && !stream.length && !calls && !active,"XP2 new game inputs");
    // Mirror the .74 map selector's MAP_SCRIPT lookup. Static .Civ6Map files
    // take a separate disk-loading branch, outside this fixture.
    auto mapConfig=static_cast<unsigned char*>(field(ctx,8))+0xd80+0xc28;
    wchar_t name[261]{};
    check(native<bool(*)(void*,wchar_t*,unsigned)>(0x169790)(mapConfig,name,260),"missing MAP_SCRIPT");
    const int length=lstrlenW(name);
    check(length>4 && length<260 && !lstrcmpiW(name+length-4,L".lua"),"requires a scripted map");
    auto db=GetModuleHandleW(L"DatabaseDLL_FinalRelease.dll");
    grass=countRows(db,field(field(ctx,8),0x58),"SELECT rowid-1 FROM Terrains WHERE TerrainType='TERRAIN_GRASS'");
    check(grass>=0,"grass terrain");
    char requested[20]{};
    const auto n=GetEnvironmentVariableA("LLQA_MAP_SEED",requested,sizeof requested);
    if(n){
        check(n<=10 && strspn(requested,"0123456789")==n && strtoull(requested,nullptr,10)<=2147483647u,"seed");
        seed=atoi(requested);
        mapSeed=(static_cast<unsigned>(seed)+1u)&0x7fffffffu;
        plains=countRows(db,field(field(ctx,8),0x58),"SELECT rowid-1 FROM Terrains WHERE TerrainType='TERRAIN_PLAINS'");
        check(plains>=0 && plains!=grass,"plains terrain");
    }
    api=method<void*(*)(void*)>(ctx,xp,ContextTable,13,0x590480)(ctx);
    // Save only this service's function pointers. Other bound services
    // and any post-generation Lua state belong to the outer worker.
    void* saved[_countof(resources.functions)]{};
    std::memcpy(saved,resources.functions,sizeof saved);
    resources.bind(0,&newMap::create);
    resources.bind(1,&newMap::close);
    resources.bind(3,&newMap::load);
    resources.bind(10,&newMap::dispatch);
    resources.bind(11,&newMap::execute);
    resources.bind(26,+[](void*){});
    resources.bind(27,+[](void*){});
    resources.bind(29,+[](void*,const char*){});
    auto start=method<bool(*)(void*,void*,void*)>(ctx,xp,ContextTable,38,0x590650);
    // The normal new-game path takes both seeds from the main configuration.
    check(start(ctx,nullptr,nullptr),"XP2 new game");
    std::memcpy(resources.functions,saved,sizeof saved);
    auto grid=field(game,0x248);
    check(!active && calls==2 && verifiedStarts>=2 && at<int>(grid,0x28)==44 &&
          at<int>(grid,0x2c)==26 && !stream.length && !stream.pos,"map completion");
    if(imported){
        std::fprintf(events,"{\"phase\":\"generated\",\"map\":\"real-duel\",\"plots\":1144,"
            "\"terrain_id\":%u,\"features\":%u,\"resources\":%u,\"checked\":1144,"
            "\"verified_starts\":%d,\"stream_bytes\":0}\n",terrainId,featureCount,resourceCount,verifiedStarts);
        return;
    }
    if(seed>=0){
        std::fprintf(events,"{\"phase\":\"generated\",\"map\":\"seeded-duel\",\"plots\":1144,"
            "\"seed\":%d,\"map_seed\":%u,\"plains\":%u,\"terrain_id\":%u,"
            "\"verified_starts\":%d,\"stream_bytes\":0}\n",seed,mapSeed,plainCount,terrainId,verifiedStarts);
        return;
    }
    std::fprintf(events,"{\"phase\":\"generated\",\"map\":\"grass-duel\",\"plots\":1144,"
                 "\"verified_starts\":%d,\"stream_bytes\":0}\n",verifiedStarts);
}
