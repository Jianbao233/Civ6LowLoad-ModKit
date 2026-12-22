// Steam XP2 1.0.12.74. UI HasActiveTradingPost (693080 -> 7aa10)
// reads a cached byte. Its writer (7a648) and Gameplay (38d6b0) call
// 14e090 on CityTrade at City+e88. Use that predicate, including its
// diplomacy checks, without constructing or updating a UI cache.
int hasTradingPost(void* vm){
    check(vm==state && depth()==3,"HasTradingPost(x,y,playerID)");
    int args[3];
    for(int i=0;i<3;++i){
        check(property::type(i+1)==3,"HasTradingPost numeric argument");
        auto n=property::number(i+1);
        check(property::integer(n),"HasTradingPost integer argument");
        args[i]=static_cast<int>(n);
    }
    int player=args[2];
    bool active=false;
    auto map=native<void*(*)()>(0x44d40)();
    if(map && player>=0 && player<64 && args[0]>=0 && args[0]<at<int>(map,0x28)
            && args[1]>=0 && args[1]<at<int>(map,0x2c)){
        // Gameplay CityManager.GetCityAt (6ccc60) resolves a pair of
        // signed 32-bit coordinates. Non-city plots have no active post.
        auto city=native<void*(*)(const int*)>(0x42f20)(args);
        if(city){
            auto trade=static_cast<unsigned char*>(city)+0xe88;
            active=native<bool(*)(void*,int)>(0x14e090)(trade,player);
        }
    }
    pushBool(active);
    return 1;
}
