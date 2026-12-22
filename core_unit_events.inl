// Steam XP2 1.0.12.74. GameCore emits an 8-byte unit ComponentID in
// Variant 0x400, key 0xf0548bb7. The target may no longer be on the map
// when the queue is flushed, so take every scalar directly at receipt.
bool receiveUnit(uint32_t kind,void* params,Pending& event){
    switch(kind){
        case 0xb8515a41:event.name="UnitAddedToMap";break;        // UNIT_ADDED_TO_MAP
        case 0xd8adfd71:event.name="UnitRemovedFromMap";break;    // UNIT_REMOVED_FROM_MAP
        case 0x4b7440e9:event.name="UnitUpgraded";break;          // UNIT_UPGRADED
        case 0x8dfa08b7:event.name="UnitGreatPersonCreated";break; // UNIT_GREATPERSON_CREATED
        default:return false;
    }
    auto value=eventValue(params,0xf0548bb7);
    check(value && at<unsigned short>(value,0)==0x400,"unit event component variant");
    auto component=field(value,8);
    check(component && at<unsigned short>(component,2)==1,"unit event component kind");
    int owner=at<short>(component,0),unit=at<int>(component,4);
    // XP2 emitters at 3b0e43, 3b09a9, 663b87 and 20d65c respectively.
    // DX11 pushes four numbers at 15c200 for creation and addition,
    // two at 15d450 for removal and three at 15c400 for upgrades.
    if(kind==0xb8515a41){
        auto xy=eventXY(params);
        event.extra=[=](){pushInt(owner);pushInt(unit);pushInt(xy.first);pushInt(xy.second);};
    }else if(kind==0xd8adfd71){
        event.extra=[=](){pushInt(owner);pushInt(unit);};
    }else if(kind==0x4b7440e9){
        int type=eventInt(params,0xd6fcf3e4);
        event.extra=[=](){pushInt(owner);pushInt(unit);pushInt(type);};
    }else{
        int gpClass=eventInt(params,0xd6fcf3e4),individual=eventInt(params,0xa1fbc372);
        event.extra=[=](){pushInt(owner);pushInt(unit);pushInt(gpClass);pushInt(individual);};
    }
    return true;
}
