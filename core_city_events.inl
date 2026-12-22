// Steam 1.0.12.74. DX11 141af4..141c0e uses the associated building's
// location. XP2 10206c emits the event before removing that building.
std::pair<int,int> projectLocation(int owner,int city,int building){
    const std::pair<int,int> missing{-9999,-9999};
    if(building==-1)return missing;
    auto player=native<void*(*)(int)>(0x44d90)(owner);
    auto cities=player?field(player,0x6d0):nullptr;
    auto obj=cities?native<void*(*)(void*,int)>(0x2c3cd0)(cities,city):nullptr;
    if(!obj)return missing;
    check(at<int>(obj,0xa8)==city && at<int>(obj,0xd8)==owner,"project city identity");
    // Same lookups as XP2 lGetBuildings (6c8e60) and lGetBuildingLocation (6caba0).
    auto buildings=native<void*(*)(void*)>(0x72a960)(static_cast<unsigned char*>(obj)+0xca0);
    if(!buildings)return missing;
    int plot=native<int(*)(void*,int)>(0x10abf0)(buildings,building);
    if(plot<0)return missing;
    auto map=native<void*(*)()>(0x44d40)();
    check(map && at<int>(map,0x28)>0 && plot<at<int>(map,0x30),"project building plot");
    int width=at<int>(map,0x28);
    return {plot%width,plot/width};
}

// DX11 1465a0, 146720 and 1467c0 share the 4bef20 -> 15c6a0 Lua
// dispatcher. Only X and Y reach Lua, even when XP2 supplies a feature ID.
bool receiveFeature(uint32_t kind,void* params,Pending& event){
    switch(kind){
        case 0xb39c906a:event.name="FeatureAddedToMap";break;    // XP2 5dd039
        case 0xf7807ff9:event.name="FeatureChanged";break;       // XP2 5dd066
        case 0xda20b653:event.name="FeatureRemovedFromMap";break; // XP2 5dbb15, 7249f0
        default:return false;
    }
    auto xy=eventXY(params);
    event.extra=[=](){pushInt(xy.first);pushInt(xy.second);};
    return true;
}

bool receiveCity(uint32_t kind,void* params,Pending& event){
    switch(kind){
        case 0xfa5b1159:event.name="CityAddedToMap";break;         // XP2 144e06
        case 0x2b1ba0f8:event.name="CityInitialized";break;       // XP2 14526d
        case 0xfb5f1edb:event.name="CityTileOwnershipChanged";break; // XP2 11b56a
        case 0xe05ec908:event.name="CityTransfered";break;        // XP2 1445dc
        case 0x3182bc8e:
            // DX11 141aeb selects projects from the shared production event.
            if(eventInt(params,0xd6fcf3e4)!=3)return false;
            event.name="CityProjectCompleted";
            break;
        default:return receiveFeature(kind,params,event);
    }
    auto value=eventValue(params,0x23739f42);
    check(value && at<unsigned short>(value,0)==0x400,"city event component variant");
    auto id=field(value,8);
    check(id && at<unsigned short>(id,2)==2,"city event component kind");
    int owner=at<short>(id,0),city=at<int>(id,4);
    if(kind==0xe05ec908){
        // TransferCity's third argument (XP2 6ccf3b, 144563) is the signed
        // CityTransferTypes value. DX11 1423f0 passes it to Lua unchanged.
        int oldOwner=eventInt(params,0x5150e7c3),transferType=eventInt(params,0x2be74a24);
        event.extra=[=](){pushInt(owner);pushInt(city);pushInt(oldOwner);pushInt(transferType);};
    }else if(kind==0x3182bc8e){
        int project=eventInt(params,0xa1fbc372),building=eventInt(params,0x38f292c8);
        auto xy=projectLocation(owner,city,building);
        event.extra=[=](){
            pushInt(owner);pushInt(city);pushInt(project);pushInt(building);
            pushInt(xy.first);pushInt(xy.second);pushBool(false); // DX11 141c83, 15c5c0
        };
    }else{
        auto xy=eventXY(params);
        event.extra=[=](){pushInt(owner);pushInt(city);pushInt(xy.first);pushInt(xy.second);};
    }
    return true;
}
