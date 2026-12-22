// XP2 .74 app dictionaries. Copy IDs and values while they still belong
// to the emitter. No lookups on units that may already have been removed.
bool receiveRules(uint32_t kind,void* params,Pending& event){
    constexpr unsigned first=0xd6fcf3e4, second=0xa1fbc372;
    auto component=[&](unsigned key){
        auto value=eventValue(params,key);
        if(!value || at<unsigned short>(value,0)!=0x400)
            fprintf(stderr,"[XP2] %s component %08x tag=%d\n",event.name,key,value?int(at<unsigned short>(value,0)):-1);
        check(value && at<unsigned short>(value,0)==0x400,"rules component");
        auto data=field(value,8);
        check(data,"empty component");
        return std::pair<int,int>{at<short>(data,0),at<int>(data,4)};
    };
    switch(kind){
        case 0x10419f1f:event.name="CityPopulationChanged";break;
        case 0x7bbbe6e0:event.name="CapitalCityChanged";break;
        case 0xf8a5ab14:event.name="UnitDamageChanged";break;
        case 0xb2176dc4:event.name="UnitChargesChanged";break;
        case 0xe23b112d:event.name="UnitActivityChanged";break;
        case 0x754cbd1b:event.name="UnitKilledInCombat";break;
        case 0x7222312b:event.name="UnitEnterFormation";break;
        case 0x45b4e4f8:event.name="UnitExitFormation";break;
        case 0x48062f97:event.name="ResearchChanged";break;
        case 0xc5613042:event.name="CivicChanged";break;
        case 0xd7b3572b:event.name="RemotePlayerTurnBegin";break;
        case 0xf16721cf:event.name="RemotePlayerTurnEnd";break;
        default:return false;
    }
    switch(kind){
        case 0x7bbbe6e0:case 0x10419f1f:{
            auto c=component(0x23739f42);
            auto pop=kind==0x10419f1f?eventInt(params,first):0;
            event.extra=[=](){pushInt(c.first);pushInt(c.second);if(kind==0x10419f1f)pushInt(pop);};
            break;
        }
        case 0x754cbd1b:case 0x7222312b:case 0x45b4e4f8:{
            auto victim=component(0xf0548bb7);
            // XP2 can emit formation exits and combat kills without another unit.
            // Preserve the two supplied arguments without inventing a unit ID.
            if((kind==0x45b4e4f8 || kind==0x754cbd1b) && !eventValue(params,0x8753bb21)){
                event.extra=[=](){pushInt(victim.first);pushInt(victim.second);};
                break;
            }
            auto other=component(0x8753bb21);
            event.extra=[=](){pushInt(victim.first);pushInt(victim.second);pushInt(other.first);pushInt(other.second);};
            break;
        }
        case 0xf8a5ab14:case 0xb2176dc4:case 0xe23b112d:{
            auto u=component(0xf0548bb7);
            int now=eventInt(params,first),old=kind==0xe23b112d?0:eventInt(params,second);
            event.extra=[=](){pushInt(u.first);pushInt(u.second);pushInt(now);if(kind!=0xe23b112d)pushInt(old);};
            break;
        }
        default:{
            int player=eventInt(params,first);
            bool choice=kind==0x48062f97 || kind==0xc5613042;
            int item=choice?eventInt(params,second):0;
            event.extra=[=](){pushInt(player);if(choice)pushInt(item);};
            break;
        }
    }
    return true;
}
