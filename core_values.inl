// Included in namespace script. Steam XP2 1.0.12.74, HKS 5.1 stack conventions.
namespace property {
constexpr unsigned maxLevels=64, maxEntries=1u<<20;
constexpr uint32_t arrayKey=0x22ce766e;
constexpr size_t stride=0x18;

void reserve(int slots){
    check(api<int(*)(void*,int)>("?CheckStack@LuaState@LuaPlus@@QEAAHH@Z",0x14250)(state,slots)!=0,"property stack");
}
int type(int i){
    return api<int(*)(void*,int)>("?lua_type@@YAHPEAUlua_State@@H@Z",0x39ef0)(state,i);
}
double number(int i){
    double n=api<double(*)(void*,int)>("?lua_tonumber@@YANPEAUlua_State@@H@Z",0x39eb0)(state,i);
    constexpr double limit=3.4028234663852886e38;
    check(n>=-limit && n<=limit,"property number outside float range");
    return n;
}
bool integer(double n){return n>=INT_MIN && n<=INT_MAX && static_cast<int>(n)==n;}
const char* text(int i){
    size_t bytes=0;
    auto s=api<const char*(*)(void*,int,size_t*)>("?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z",0x39ea0)(state,i,&bytes);
    check(s && bytes<0xffffff && bytes==strlen(s),"property string");
    return s;
}

// The native converter follows every reference. Reject cycles and unsupported
// keys before releasing the previous value. A shared subtree is valid.
struct Validator {
    const void* path[maxLevels];
    unsigned remaining=maxEntries;
    void table(int i,unsigned level){
        check(level<maxLevels,"property nesting");
        auto id=api<const void*(*)(void*,int)>("?lua_topointer@@YAPEBXPEAUlua_State@@H@Z",0x39ec0)(state,i);
        check(id!=nullptr,"property table");
        for(unsigned k=0;k<level;++k)check(path[k]!=id,"cyclic property table");
        path[level]=id;
        auto next=api<int(*)(void*,int)>("?lua_next@@YAHPEAUlua_State@@H@Z",0x39ca0);
        int base=depth();
        pushNil();
        while(next(state,i)){
            check(remaining!=0,"property entry limit");
            --remaining;
            int key=type(-2);
            if(key==4)check(*text(-2)!=0,"empty property key");
            else check(key==3 && integer(number(-2)) && number(-2)!=arrayKey,"property integer key");
            switch(type(-1)){
                case 1:break;
                case 3:number(-1);break;
                case 4:text(-1);break;
                case 5:table(base+2,level+1);break;
                default:fail("unsupported property element");
            }
            top(base+1);
        }
        check(depth()==base,"property iteration stack");
    }
};

void push(void* value,unsigned level);
void container(void* dict,void* array,unsigned level){
    check(level<maxLevels,"property nesting");
    reserve(4);
    unsigned count=0;
    if(dict){
        count=method<unsigned(*)(void*)>(dict,core,0xabf160,59,0x84e270)(dict);
        check(count<=maxEntries,"property dictionary size");
        auto seq=native<void*(*)(void*,uint32_t)>(0x99f5d0)(dict,arrayKey);
        if(seq && at<unsigned>(seq,0)==11)array=field(seq,8);
    }
    unsigned char* first=nullptr;
    int length=0;
    if(array){
        first=static_cast<unsigned char*>(field(array,0x28));
        auto span=at<uintptr_t>(array,0x30)-reinterpret_cast<uintptr_t>(first);
        check((first || !span) && span%stride==0 && span/stride<=maxEntries,"property array size");
        length=static_cast<int>(span/stride);
    }
    api<void(*)(void*,int,int)>("?lua_createtable@@YAXPEAUlua_State@@HH@Z",0x30e30)(state,length,static_cast<int>(count));
    for(int i=0;i<length;++i){
        push(first+i*stride,level+1);
        api<void(*)(void*,int,int)>("?lua_rawseti@@YAXPEAUlua_State@@HH@Z",0x39d70)(state,-2,i+1);
    }
    if(!dict)return;
    auto names=field(dict,0x20);
    auto end=static_cast<unsigned char*>(dict)+0x30;
    auto next=native<void*(*)(void*)>(0x994df0);
    for(auto node=field(dict,0x38);node!=end;node=next(node)){
        check(node && count,"property dictionary node");
        --count;
        auto key=at<uint32_t>(node,0x20);
        if(key==arrayKey)continue;
        const char* name=nullptr;
        if(names)native<bool(*)(void*,uint32_t,void*,const char**)>(0x9a3ec0)(names,key,nullptr,&name);
        if(name)pushString(name,strlen(name));
        else pushInt(static_cast<int>(key));
        push(static_cast<unsigned char*>(node)+0x28,level+1);
        api<void(*)(void*,int)>("?lua_rawset@@YAXPEAUlua_State@@H@Z",0x189f0)(state,-3);
    }
    check(!count,"property dictionary count");
}
void push(void* value,unsigned level){
    switch(at<unsigned>(value,0)){
        case 0:pushNil();break;
        case 1:pushBool(at<unsigned char>(value,8)!=0);break;
        case 2:case 3:pushInt(at<int>(value,8));break;
        case 4:pushNumber(at<float>(value,8));break;
        case 5:{auto s=at<const char*>(value,8);pushString(s?s:"",s?strlen(s):0);break;}
        case 10:container(field(value,8),nullptr,level);break;
        case 11:container(nullptr,field(value,8),level);break;
        default:fprintf(stderr,"property kind %u\n",at<unsigned>(value,0));fail("unsupported property type");
    }
}
}

void readProperty(void*,void* vm,void* value){
    check(vm==state && value,"property state");
    int base=depth();
    property::push(value,0);
    check(depth()==base+1,"property read stack");
}
void writeProperty(void*,void* vm,void* value,void* allocator,int index){
    check(vm==state && value,"write property state");
    int base=depth();
    if(index<0)index+=base+1;
    check(index>0 && index<=base,"property index");
    int kind=property::type(index);
    if(kind==5){
        property::reserve(4*property::maxLevels+8);
        property::Validator{}.table(index,0);
    }
    // Release any old owned string or subtree with the same XP2 allocator.
    native<void(*)(void*,void*)>(0x99e180)(allocator,value);
    memset(value,0,property::stride);
    auto dst=static_cast<unsigned char*>(value)+8;
    auto& tag=*static_cast<unsigned*>(value);
    if(kind==1){
        tag=1;
        *dst=api<bool(*)(void*,int)>("?lua_toboolean@@YA_NPEAUlua_State@@H@Z",0x39e60)(state,index);
    }else if(kind==3){
        auto num=property::number(index);
        if(property::integer(num)){
            tag=2;
            *reinterpret_cast<int*>(dst)=static_cast<int>(num);
        }else{
            tag=4;
            *reinterpret_cast<float*>(dst)=static_cast<float>(num);
        }
    }else if(kind==4){
        tag=5;
        native<void(*)(void*,const char*,int)>(0x5fd8a0)(dst,property::text(index),0);
    }else if(kind==5){
        native<void*(*)(void*,void*)>(0x99dfa0)(allocator,value);
        auto dict=field(value,8);
        check(tag==10 && dict,"property dictionary allocation");
        native<void(*)(void*,int,void*)>(0x9af920)(state,index,dict);
    }else fail("unsupported property value");
    check(depth()==base,"property write stack");
}
