// Bounded one-command/one-reply protocol. The controller owns the deadline.
#include "core_snapshot.inl"
namespace console {
void reply(unsigned sequence,int turn,bool ok,const std::string& value){
    if(wire::session())std::fprintf(stderr,"[D-STEP] %u %d\n",sequence,turn);
    check(value.size()<=65536,"Lua result too long");
    // One write for the complete UTF-8 receipt. The stream is unbuffered so
    // writing a byte at a time is expensive for large state comparisons.
    std::string row="{\"phase\":\"command\",\"sequence\":"+std::to_string(sequence)+
        ",\"turn\":"+std::to_string(turn)+",\"ok\":"+(ok?"true":"false")+",\"value\":\"";
    static const char hex[]="0123456789abcdef";
    row.reserve(row.size()+value.size()+16);
    for(unsigned char c:value) {
        if(c=='"' || c=='\\')row.push_back('\\');
        if(c<32){ row+="\\u00"; row+=hex[c>>4]; row+=hex[c&15]; }
        else row.push_back(c);
    }
    row+="\"}\n";
    check(fwrite(row.data(),1,row.size(),events)==row.size() && !fflush(events),"command reply");
    static HANDLE wake=[]()->HANDLE{
        char name[80]={};
        const auto len=GetEnvironmentVariableA("LLQA_WAKE",name,sizeof name);
        if(len==42 && !strncmp(name,"Local\\XP2-",10))
            return OpenEventA(EVENT_MODIFY_STATE,FALSE,name);
        return nullptr;
    }();
    if(wake) SetEvent(wake);
}
unsigned digit(char c){
    if(c>='0' && c<='9')return c-'0';
    check(c>='a' && c<='f',"hex digit");
    return c-'a'+10;
}
unsigned request(int turn,unsigned remaining,void* instance,void* gameContext){
    static unsigned sequence=0;
    std::vector<char> line(65536*2+4);
    bool ok=true;
    std::string value=sequence?"advanced":"ready";
    for(;;){
        reply(sequence++,turn,ok,value);
        check(fgets(line.data(),static_cast<int>(line.size()),stdin)!=nullptr,"command input");
        const char* record=line.data();
        if(!strcmp(record,"e\n"))return 0;
        const size_t len=strlen(record);
        check(ok && len>=4 && record[1]==' ' && record[len-1]=='\n',"command framing");
        if(record[0]=='a'){
            char* end=nullptr;
            unsigned long n=strtoul(record+2,&end,10);
            check(n && n<=remaining && end==record+len-1,"command turn budget");
            return n;
        }
        check(record[0]=='l' && len%2==1,"command type");
        std::string code;
        for(size_t i=2;i+1<len-1;i+=2){
            unsigned c=digit(record[i])*16+digit(record[i+1]);
            check(c && (i>2 || c!=27),"Lua source text");
            code.push_back(static_cast<char>(c));
        }
        if(code=="--d-solo"){
            snapshot::write(gameContext,turn,true);
            value="solo";
        }else if(code=="--d-checkpoint"){
            if(wire::side()!=1)snapshot::write(gameContext,turn);
            value="checkpoint";
        }else if(code=="--lab-drop"){
            wire::detach();
            value="detached";
        }else if(code=="--lab-ai" || code=="--lab-human"){
            const bool ai=code=="--lab-ai";
            check(wire::session() && wire::disconnected==ai,"unexpected handoff phase");
            auto manager=native<void*(*)()>(0x305dc0)();
            // .74 SetAsAI returns false even after changing the configuration.
            // Require a real IsHuman transition on both sides of the call.
            auto human=[](){
                check(script::run("return Players[1]:IsHuman() and 1 or 0","handoff seat"),"seat read");
                return script::result=="1";
            };
            check(manager && human()==ai,"handoff precondition");
            native<bool(*)(void*,int)>(ai?0x307b70:0x307c20)(manager,1);
            script::publish();
            check(human()!=ai,"native controller transition");
            if(ai){
                auto ctx=wire::context;
                // Borrow the existing game wrapper. Reacquiring it takes a second lock.
                auto tick=method<void(*)(void*)>(instance,core,0xa10f48,6,0x5979f0);
                auto current=method<int(*)(void*)>(instance,core,0xa10f48,29,0x597a90);
                for(int n=0;n<4;++n){
                    tick(instance);
                    method<void(*)(void*,bool)>(ctx,core,ContextTable,44,0x5907c0)(ctx,true);
                    script::publish();
                    check(current(instance)==turn,"AI advanced while on hold");
                    if(wire::pending())break;
                }
            }
            value=ai?"computer":"human";
        }else if(code=="--lab-hold" || code=="--lab-return"){
            const bool hold=code=="--lab-hold";
            check(wire::session() && wire::disconnected==hold,"unexpected connection state");
            // The controller waited for every peer following EOF or cursor validation.
            const char* source=hold ?
                "Events.MultiplayerPrePlayerDisconnected.Call(1);return true" :
                "Events.MultiplayerPlayerConnected.Call(1);Events.MultiplayerPostPlayerDisconnected.Call(1);return true";
            check(script::run(source,"D transport lifecycle"),"connection event");
            script::publish();
            value=hold?"held":"returned";
        }else if(code.compare(0,14,"--lab-rejoin: ")==0){
            wire::rejoin(std::atoi(code.c_str()+14));
            value="rejoined";
        }else if(code.compare(0,7,"--wire ")==0){
            check(code.size()>9 && code[8]=='\n',"pair command header");
            int actor=code[7]-'0';
            wire::begin(actor);
            if(wire::side()==actor)check(script::run(code.c_str(),"wire"),"paired Lua command");
            wire::exchange(actor);
            if(wire::session())script::publish();
            value="true";
        }else{
            ok=script::run(code.c_str(),"command");
            value=script::result;
            if(ok && code=="return LabState(true,GameInfo.Buildings)"){
                check(script::run("return LabIntervalContext","context"),"detail context");
                std::fprintf(stdout,"%s\n",script::result.c_str());
                std::fflush(stdout);
            }
        }
    }
}
}
