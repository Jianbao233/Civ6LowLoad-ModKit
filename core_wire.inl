// Explicit XP2 command relay for two private, same-machine workers. This is
// not the game's FireWire LAN lobby. No client, discovery, or public listener.
// Include after Reader, finish, at<T> and the version-pinned context helpers.
#pragma comment(lib, "ws2_32.lib")
#pragma comment(lib, "bcrypt.lib")
namespace wire {
constexpr unsigned Limit = 64 * 1024;
constexpr DWORD Timeout = 15000;
static SOCKET peer = INVALID_SOCKET, guests[8]{};
static int seats=2;
static std::string roster;
static int role = -1, active = -1;
static unsigned sequence, length;
static unsigned char key[64], data[Limit];
static void* context;
static BCRYPT_ALG_HANDLE sha;

int side() {return role;}
static bool live=false;
bool session(){return live;}

// One independent secret per invocation. Neither logs nor the peer receive it.
struct Frame {
    uint32_t version, serial, sender, bytes;
};
static_assert(sizeof(Frame)==16);
struct Tag { unsigned char bytes[32]; };
Tag authenticate(Frame frame) {
    BCRYPT_HASH_HANDLE hash{};
    Tag tag{};
    check(BCryptCreateHash(sha,&hash,nullptr,0,key,sizeof key,0)==0 &&
          BCryptHashData(hash,reinterpret_cast<PUCHAR>(&frame),sizeof frame,0)==0 &&
          (!frame.bytes || BCryptHashData(hash,data,frame.bytes,0)==0) &&
          BCryptFinishHash(hash,tag.bytes,sizeof tag.bytes,0)==0 &&
          BCryptDestroyHash(hash)==0,"pair authentication");
    return tag;
}
void transfer(bool writing,void* buffer,int bytes) {
    auto pos=static_cast<char*>(buffer);
    while(bytes>0) {
        int n=writing ? send(peer,pos,bytes,0) : recv(peer,pos,bytes,0);
        check(n>0 && n<=bytes,"pair transfer");
        pos+=n;
        bytes-=n;
    }
}
Tag frame(bool writing,int sender,unsigned serial) {
    Frame packet{1,serial,static_cast<uint32_t>(sender),length};
    transfer(writing,&packet,sizeof packet);
    check(packet.version==1 && packet.serial==serial && packet.sender==static_cast<unsigned>(sender) &&
          (serial ? (packet.bytes>=4 && packet.bytes<=Limit) : packet.bytes==0),"pair frame");
    length=packet.bytes;
    transfer(writing,data,length);
    auto expected=authenticate(packet);
    Tag received=expected;
    transfer(writing,&received,sizeof received);
    unsigned diff=0;
    for(unsigned i=0;i<sizeof received.bytes;++i)diff|=received.bytes[i]^expected.bytes[i];
    check(!diff,"pair authentication mismatch");
    return expected;
}
bool start(void* ctx) {
    char port[8]{},id[4]{},nonce[65]{};
    const auto p=GetEnvironmentVariableA("LLQA_PAIR_PORT",port,sizeof port);
    const auto r=GetEnvironmentVariableA("LLQA_PAIR_ROLE",id,sizeof id);
    const auto n=GetEnvironmentVariableA("LLQA_PAIR_NONCE",nonce,sizeof nonce);
    if(!p && !r && !n)return false;
    check(ctx && role==-1 && p>=4 && p<=5 && std::strspn(port,"0123456789")==p &&
          r==1 && (id[0]>='0' && id[0]<='7') && n==64 &&
          std::strspn(nonce,"0123456789abcdef")==64,"pair settings");
    int number=std::atoi(port);
    check(number>=1024 && number<=65535,"pair port");
    role=id[0]-'0';
    char mode[8]{};
    auto modeLen=GetEnvironmentVariableA("LLQA_PAIR_LIVE",mode,sizeof mode);
    check(!modeLen || (modeLen==1 && mode[0]=='1'),"session mode");
    live=modeLen==1;
    char count[4]{};
    auto len=GetEnvironmentVariableA("LLQA_PAIR_COUNT",count,sizeof count);
    if(len){
        check(live && len==1 && count[0]>='3' && count[0]<='8',"room size");
        seats=count[0]-'0';
    }
    check(role<seats,"role exceeds roster");
    roster="for i=0,"+std::to_string(seats-1)+
           " do if not Players[i]:IsHuman() or not Players[i]:IsTurnActive() then return 0 end end return 1";
    context=ctx;
    std::memcpy(key,nonce,sizeof key);
    SecureZeroMemory(nonce,sizeof nonce);
    check(SetEnvironmentVariableA("LLQA_PAIR_NONCE",nullptr)!=FALSE,"pair secret release");
    check(BCryptOpenAlgorithmProvider(&sha,BCRYPT_SHA256_ALGORITHM,nullptr,
          BCRYPT_ALG_HANDLE_HMAC_FLAG)==0,"pair digest");
    WSADATA startup{};
    check(!WSAStartup(MAKEWORD(2,2),&startup),"pair Winsock");
    sockaddr_in addr{};
    addr.sin_family=AF_INET;
    addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    addr.sin_port=htons(static_cast<u_short>(number));
    auto endpoint=reinterpret_cast<const sockaddr*>(&addr);
    if(!role) {
        SOCKET server=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
        BOOL exclusive=TRUE;
        check(server!=INVALID_SOCKET && !setsockopt(server,SOL_SOCKET,SO_EXCLUSIVEADDRUSE,
              reinterpret_cast<const char*>(&exclusive),sizeof exclusive) &&
              !bind(server,endpoint,sizeof addr) && !listen(server,seats-1),"pair listener");
        for(int i=1;i<seats;++i){
            fd_set incoming{};
            FD_SET(server,&incoming);
            timeval wait{Timeout/1000,0};
            check(select(0,&incoming,nullptr,nullptr,&wait)==1,"pair accept timeout");
            sockaddr_in remote{};
            int size=sizeof remote;
            peer=accept(server,reinterpret_cast<sockaddr*>(&remote),&size);
            check(peer!=INVALID_SOCKET && remote.sin_family==AF_INET &&
                  remote.sin_addr.s_addr==addr.sin_addr.s_addr,"pair accept");
            for(int opt:{SO_RCVTIMEO,SO_SNDTIMEO})check(!setsockopt(peer,SOL_SOCKET,opt,
                    reinterpret_cast<const char*>(&Timeout),sizeof Timeout),"paired socket");
            unsigned char seat=1;
            if(seats>2)transfer(false,&seat,1);
            check(seat>0 && seat<seats && !guests[seat],"unknown peer");
            frame(false,seat,0);
            guests[seat]=peer;
        }
        check(!closesocket(server),"room socket");
        for(int i=1;i<seats;i++){peer=guests[i];frame(true,0,0);}
    } else {
        auto until=GetTickCount64()+Timeout;
        for(;;) {
            peer=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
            check(peer!=INVALID_SOCKET,"pair socket");
            if(!connect(peer,endpoint,sizeof addr))break;
            check(WSAGetLastError()==WSAECONNREFUSED && !closesocket(peer) &&
                  GetTickCount64()<until,"pair connect");
            Sleep(30);
        }
        for(int option:{SO_RCVTIMEO,SO_SNDTIMEO})check(!setsockopt(peer,SOL_SOCKET,option,
              reinterpret_cast<const char*>(&Timeout),sizeof Timeout),"pair socket timeout");
        unsigned char seat=static_cast<unsigned char>(role);
        if(seats>2)transfer(true,&seat,1);
        frame(true,role,0);
        frame(false,0,0);
    }
    std::fprintf(events,"{\"phase\":\"wire_open\",\"side\":%d,\"pid\":%lu}\n",role,GetCurrentProcessId());
    return true;
}
bool pending() {
    return method<bool(*)(void*)>(context,core,ContextTable,72,0x590620)(context);
}
void begin(int actor) {
    check(role>=0 && (actor>=0 && actor<seats) && active==-1 && !length && !pending(),
          "pair begin requires empty queue and a valid sender");
    active=actor;
}
// XP2 owns the outgoing Writer until this callback returns. Only the written
// payload can cross processes. The capacity, pointers and vtable stay local.
static unsigned char done[8];
static bool waiting;
void complete();
bool capture(void* msg) {
    if(active<0 && live){
        check(!waiting && field(msg,0)==address(core,0xac0000) && at<size_t>(msg,16)==sizeof done &&
              at<uint32_t>(field(msg,8),0)==0x1bdb4f5c && at<int>(field(msg,8),4)==role,
              "unexpected internal XP2 message");
        memcpy(done,field(msg,8),sizeof done);
        waiting=true;
        return false;
    }
    if(active<0)return false;
    check(role==active && !length && field(msg,0)==address(core,0xac0000),"pair expected one local Writer");
    const size_t count=at<size_t>(msg,16);
    check(count>=4 && count<=Limit && count<=at<size_t>(msg,24) && field(msg,8),"pair command size");
    length=static_cast<unsigned>(count);
    std::memcpy(data,field(msg,8),count);
    return true;
}
// Controlled link loss at a quiescent checkpoint. No engine replacement or
// native Firaxis disconnect is implied. New sockets must agree on the cursor.
static bool disconnected;
void detach(){
    check(live && !disconnected && !waiting && active<0 && !length && !pending() && sequence,"detach boundary");
    if(role<=1){
        peer=role?peer:guests[1];
        char extra;
        check(!shutdown(peer,SD_SEND) && recv(peer,&extra,1,0)==0 && !closesocket(peer),"seat 1 EOF");
        peer=INVALID_SOCKET;
        if(!role)guests[1]=INVALID_SOCKET;
        fprintf(events,"{\"phase\":\"detached\",\"side\":%d,\"cursor\":%u}\n",role,sequence);
    }
    disconnected=true;
}
void rejoin(int port){
    check(live && disconnected && !waiting && active<0 && !length && !pending() &&
          port>=1024 && port<=65535 && sequence,"rejoin boundary");
    disconnected=false;
    if(role>1)return;
    sockaddr_in addr{};
    addr.sin_family=AF_INET;
    addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    addr.sin_port=htons(static_cast<u_short>(port));
    auto ep=reinterpret_cast<const sockaddr*>(&addr);
    if(!role){
        SOCKET server=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
        BOOL exclusive=TRUE;
        check(server!=INVALID_SOCKET && !setsockopt(server,SOL_SOCKET,SO_EXCLUSIVEADDRUSE,
            reinterpret_cast<const char*>(&exclusive),sizeof exclusive) &&
            !bind(server,ep,sizeof addr) && !listen(server,1),"rejoin bind");
        fd_set incoming{}; FD_SET(server,&incoming);
        timeval limit{Timeout/1000,0};
        check(select(0,&incoming,nullptr,nullptr,&limit)==1,"rejoin timeout");
        sockaddr_in remote{};
        int size=sizeof remote;
        peer=accept(server,reinterpret_cast<sockaddr*>(&remote),&size);
        check(!closesocket(server) && peer!=INVALID_SOCKET &&
              remote.sin_addr.s_addr==addr.sin_addr.s_addr,"rejoin accept");
        guests[1]=peer;
    }else{
        auto until=GetTickCount64()+Timeout;
        for(;;){
            peer=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
            check(peer!=INVALID_SOCKET,"rejoin socket");
            if(!connect(peer,ep,sizeof addr))break;
            check(WSAGetLastError()==WSAECONNREFUSED && !closesocket(peer) &&
                  GetTickCount64()<until,"rejoin connect");
        }
    }
    for(int opt:{SO_RCVTIMEO,SO_SNDTIMEO})check(!setsockopt(peer,SOL_SOCKET,opt,
        reinterpret_cast<const char*>(&Timeout),sizeof Timeout),"rejoin socket option");
    const auto cursor=sequence|0x80000000u;
    length=4;
    memcpy(data,&cursor,4);
    frame(true,role,cursor);
    frame(false,1-role,cursor);
    check(length==4 && !memcmp(data,&cursor,4),"rejoin cursor");
    length=0;
    std::fprintf(events,"{\"phase\":\"rejoined\",\"side\":%d,\"cursor\":%u}\n",role,sequence);
}
void exchange(int actor,bool defer=false) {
    check(!disconnected && active>=0 && active==actor && (length!=0)==(role==actor) && (defer || !pending()),
          "pair expected one outgoing XP2 command");
    active=-1;
    ++sequence;
    Tag tag{};
    if(role)tag=frame(role==actor,actor,sequence);
    else {
        if(actor){peer=guests[actor];tag=frame(false,actor,sequence);}
        for(int i=1;i<seats;++i)if(i!=actor){
            peer=guests[i];
            tag=frame(true,actor,sequence);
        }
    }
    Reader input{};
    auto ctor=reinterpret_cast<void*(*)(Reader*,const void*,size_t)>(address(core,0x9a9f20));
    check(ctor(&input,data,length)==&input && input.table==address(core,0xabffa0) &&
          input.length==length && !input.pos && !input.owner,"pair reader");
    // In this standalone host both engines already simulate all seats.
    // Deliver each player action to both. GameTurnComplete is a barrier:
    // enqueuing both receipts here double-advances the offline processor.
    if(defer)check(length==8 && at<uint32_t>(data,0)==0x1bdb4f5c &&
                   at<int>(data,4)==actor,"peer turn acknowledgement");
    if(!defer){
        method<void(*)(void*,int,void*)>(context,core,ContextTable,70,0x590850)(context,actor,&input);
        check(pending(),"pair command not queued");
    }
    finish(input);
    if(!defer){
        method<void(*)(void*)>(context,core,ContextTable,71,0x5907d0)(context);
        check(!pending(),"pair command not drained");
    }
    uint32_t kind{};
    std::memcpy(&kind,data,sizeof kind);
    std::fprintf(events,"{\"phase\":\"wire\",\"side\":%d,\"actor\":%d,\"sequence\":%u,"
                 "\"sent\":%s,\"bytes\":%u,\"kind\":%u,\"tag\":\"",
                 role,actor,sequence,role==actor?"true":"false",length,kind);
    for(auto octet:tag.bytes)std::fprintf(events,"%02x",octet);
    std::fprintf(events,"\"}\n");
    length=0;
    if(!defer)complete();
}
// Both endpoints must actually emit and receive GameTurnComplete.
void complete(){
    if(!waiting)return;
    waiting=false;
    for(int i=0;i<seats;i++){
        check(!length && active<0,"turn frame"); active=i;
        if(i==role){
            length=sizeof done;
            memcpy(data,done,length);
        }
        exchange(i,true);
    }
}
// The Gameplay registrar does not expose client CityManager.RequestCommand.
// Its UI wrapper also requires a CacheCity, unavailable in this standalone
// host. Use the same XP2 parameter converter, CityCommand and native sender.
// Keep this adapter limited to the reversible NAME_CITY fixture.
struct CityCommand {
    alignas(16) unsigned char body[0x50]{};
    CityCommand() {
        check(native<void*(*)(void*)>(0x33c40)(body)==body &&
              field(body,0)==address(core,0x9bdae8) && at<uint32_t>(body,8)==0x346b0a13,"city command");
    }
    ~CityCommand(){native<void(*)(void*)>(0x3a300)(body);}
    CityCommand(const CityCommand&)=delete;
    CityCommand& operator=(const CityCommand&)=delete;
};
int renameCity(void* vm) {
    auto hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    auto count=exported<int(*)(void*)>(hks,"?lua_gettop@@YAHPEAUlua_State@@@Z",0x16ef0);
    auto num=exported<int(*)(void*,int)>(hks,"?lua_tointeger@@YAHPEAUlua_State@@H@Z",0x39e90);
    auto text=exported<const char*(*)(void*,int,size_t*)>(hks,
        "?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z",0x39ea0);
    check(active==role && role>=0 && count(vm)==3,"pair rename arguments");
    int owner=num(vm,1),id=num(vm,2);
    size_t size{};
    const char* name=text(vm,3,&size);
    check((owner==0 || owner==1) && id>=0 && name && size>=5 && size<=24 &&
          std::memcmp(name,"LLQA",4)==0 &&
          std::strspn(name,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")==size,
          "pair rename fixture");
    // Convert the same { [CityCommandTypes.PARAM_NAME] = name } as the UI.
    exported<void(*)(void*,int,int)>(hks,"?lua_createtable@@YAXPEAUlua_State@@HH@Z",0x30e30)(vm,0,1);
    exported<void(*)(void*,int)>(hks,"?lua_pushvalue@@YAXPEAUlua_State@@H@Z",0x39d20)(vm,3);
    exported<void(*)(void*,int,int)>(hks,"?lua_rawseti@@YAXPEAUlua_State@@HH@Z",0x39d70)(vm,4,-645889547);
    Variant params;
    native<void(*)(void*,int,void*)>(0x9af920)(vm,4,params.data);
    auto manager=native<void*(*)()>(0x13a10)();
    CityCommand operation,message;
    auto convert=method<bool(*)(void*,int,void*,void*)>(manager,core,0x9bb8a0,17,0x13c10);
    check(convert(manager,-678358572,params.data,operation.body+0x20),"pair city parameters");
    struct City { uint16_t owner,kind; int id; } city{static_cast<uint16_t>(owner),2,id};
    native<void(*)(void*,void*,void*)>(0x33f70)(message.body,&city,operation.body+0x20);
    native<void(*)(void*)>(0x366b0)(message.body);
    return 0;
}
// GameCore exports generate the same Writer as the client. Restrict the
// session adapter to tested local player, unit and turn requests.
int submit(void* vm){
    check(live && role==active && role>=0 && vm==script::state && script::depth()==3,
          "live command arguments");
    auto hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    auto num=exported<int(*)(void*,int)>(hks,"?lua_tointeger@@YAHPEAUlua_State@@H@Z",0x39e90);
    int kind=num(vm,1),unit=num(vm,2);
    if(kind==-2089494188 || kind==1463004268 || kind==1477390184 || kind==164636970){
        check(unit>=0,"unit identifier");
        struct Unit {uint16_t owner,type;int id;} id{static_cast<uint16_t>(role),1,unit};
        Variant params;
        native<void(*)(void*,int,void*)>(0x9af920)(vm,3,params.data);
        // The UI cache player list is absent in Gameplay. Use the operation
        // converter and XP2 message constructors after checking the live seat.
        struct Req { int a=-1,b=-1; std::shared_ptr<void> payload; unsigned value=0; unsigned more=0; unsigned flags=0; } req;
        auto manager=native<void*(*)()>(0x408f0)();
        auto convert=reinterpret_cast<bool(*)(void*,int,void*,void*)>(field(field(manager,0),0xf8));
        check(convert(manager,kind,params.data,&req),"unit operation conversion");
        alignas(16) unsigned char msg[0x60]{};
        native<void(*)(void*)>(0x3a640)(msg);
        native<void(*)(void*,void*,void*,int)>(0x3ab60)(msg,&id,&req,0);
        native<void(*)(void*)>(0x366b0)(msg);
        native<void(*)(void*)>(0x3a300)(msg);
    }else{
        check(unit==role && (kind==-966415096 || kind==1848062833 || kind==-1616526040 || kind==751412917),"player action");
        alignas(16) unsigned char params[0x60]{};
        native<void(*)(void*)>(0x9a4fc0)(params);
        native<void(*)(void*,int,void*)>(0x9af980)(vm,3,params);
        using Request=void(*)(void*,int,int,void*);
        if(kind==751412917)
            method<Request>(context,core,ContextTable,63,0x5908c0)(context,kind,role,params);
        else {
            struct Operation {int kind=-1; int mode=2; unsigned char values[0x48]{};} op;
            native<void(*)(void*)>(0x9a4fc0)(op.values);
            native<void(*)(int,int,void*,void*)>(0x30be20)(role,kind,params,&op);
            check(op.kind==kind,"player conversion");
            alignas(16) unsigned char msg[0x80]{};
            native<void(*)(void*,int,void*)>(0x38990)(msg,role,&op);
            native<void(*)(void*)>(0x366b0)(msg);
            native<void(*)(void*)>(0x9a5040)(msg+0x28);
            native<void(*)(void*)>(0x9a5040)(op.values);
        }
        native<void(*)(void*)>(0x9a5040)(params);
    }
    return 0;
}
void install(void* state) {
    check(state && role>=0,"pair Lua state");
    struct Reg {const char* name; int(*fn)(void*);};
    const Reg methods[]{{"Rename",renameCity},{"Submit",submit},{nullptr,nullptr}};
    auto hks=GetModuleHandleW(L"HavokScript_FinalRelease.dll");
    auto enroll=exported<void(*)(void*,const char*,const Reg*)>(hks,
        "?luaL_register@@YAXPEAUlua_State@@PEBDPEBUluaL_Reg@@@Z",0x39240);
    enroll(state,"XP2Wire",methods);
    exported<void(*)(void*,int)>(hks,"?lua_settop@@YAXPEAUlua_State@@H@Z",0x39e10)(state,-2);
}
void stop() {
    if(role<0)return;
    char value[4]{};
    auto retire=GetEnvironmentVariableA("LLQA_PAIR_RETIRE",value,sizeof value);
    if(retire){
        check(retire==1 && value[0]=='1' && live && seats==2 && disconnected && sequence &&
              peer==INVALID_SOCKET && (role || guests[1]==INVALID_SOCKET) && !pending(),"retire after EOF");
        std::fprintf(events,"{\"phase\":\"retired\",\"side\":%d,\"cursor\":%u}\n",role,sequence);
    }else{
        check(!disconnected,"missing reconnect");
        if(!role)for(int i=1;i<seats;i++)check(!closesocket(guests[i]),"close guest");
        else check(!closesocket(peer),"close host");
    }
    check(!waiting && active<0 && !length && !WSACleanup() &&
          BCryptCloseAlgorithmProvider(sha,0)==0,"pair shutdown");
    SecureZeroMemory(key,sizeof key);
    std::fprintf(events,"{\"phase\":\"wire_closed\",\"side\":%d,\"count\":%u}\n",role,sequence);
    role=-1;
}
}
