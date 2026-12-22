// XP2 1.0.12.74, offline worker only. AutoPlayStart takes one seat when
// there's a local player. With none it visits all humans (0x423dc..0x42464).
// Use PlayerManager.SetLocalPlayerAndObserver(-1,-1) as bound at 0x6f5330.
// The caller verifies zero remaining humans after the native autoplay update.
void takeSeats(HMODULE xp,void* ctx,void* game) {
    check(xp==core && game && field(field(ctx,8),0x60)==game,"seat game identity");
    auto manager=native<void*(*)()>(0x305dc0)();
    check(manager && manager==field(game,0x240),"seat manager identity");
    auto local=native<int(*)(void*)>(0x63d200);
    if(local(game)!=-1) {
        auto setSeats=native<bool(*)(void*,int,int,bool)>(0x307e20);
        check(setSeats(manager,-1,-1,true) && local(game)==-1,"native seat release");
    }
}
