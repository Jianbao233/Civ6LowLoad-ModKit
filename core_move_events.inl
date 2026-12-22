// Steam 1.0.12.74 XP2 -> DX11 GameCore_Events_Translate -> Lua.
// Only scalar snapshots can survive the native event dictionary's lifetime.
bool receiveMove(uint32_t kind,void* params,Pending& event){
    switch(kind){
        case 0xcc6f2070: // DX11 +0x157011 also routes UnitJumped to UnitMoved.
        case 0xbe121408:event.name="UnitMoved";break;
        case 0x6e7ef927:event.name="UnitMoveComplete";break;
        case 0x9deb82e7:event.name="UnitTeleported";break;
        case 0xc50d66d6:event.name="UnitMovementPointsChanged";break;
        case 0xe992f3cd:event.name="UnitMovementPointsCleared";break;
        case 0x6e8a2f93:event.name="UnitMovementPointsRestored";break;
        default:return false;
    }
    auto value=eventValue(params,0xf0548bb7);
    check(value && at<unsigned short>(value,0)==0x400,"movement component variant");
    auto component=field(value,8);
    check(component && at<unsigned short>(component,2)==1,"movement component kind");
    int owner=at<short>(component,0),unit=at<int>(component,4);
    if(kind==0xbe121408 || kind==0xcc6f2070){
        // XP2 +0x5fc7a0 writes two flags. Lua +0x15c460 exposes only the first.
        auto xy=eventXY(params);
        bool visible=(eventInt(params,0x476bda03)&255)!=0;
        int change=eventInt(params,0x15808e44);
        if(std::getenv("LLQA_PAIR_LIVE"))
            std::fprintf(stderr,"[D-PATH] %d %d %d %d %d %d\n",owner,unit,xy.first,xy.second,int(visible),change);
        event.extra=[=](){
            pushInt(owner);pushInt(unit);pushInt(xy.first);pushInt(xy.second);
            pushBool(visible);pushInt(change);
        };
    }else if(kind==0x6e7ef927 || kind==0x9deb82e7){
        // The two callbacks share Lua +0x15c200, which pushes four arguments.
        auto xy=eventXY(params);
        if(kind==0x6e7ef927 && std::getenv("LLQA_PAIR_LIVE"))
            std::fprintf(stderr,"[D-MOVE] %d %d %d %d\n",owner,unit,xy.first,xy.second);
        event.extra=[=](){pushInt(owner);pushInt(unit);pushInt(xy.first);pushInt(xy.second);};
    }else if(kind==0xe992f3cd){
        event.extra=[=](){pushInt(owner);pushInt(unit);};
    }else{
        // XP2 +0x5fbdf0 already converted fixed-point to a float for this key.
        // Changed and Restored both use Lua +0x15dbd0 and preserve fractions.
        auto n=eventValue(params,0xd6fcf3e4);
        check(n && at<unsigned short>(n,0)==4,"movement points variant");
        float points=at<float>(n,8);
        event.extra=[=](){pushInt(owner);pushInt(unit);pushNumber(points);};
    }
    return true;
}
