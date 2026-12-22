// Local D checkpoint. The private controller opts in with a marker in the
// disposable parent directory. Keep the native stream, never an address space.
namespace snapshot {
size_t write(void* ctx,int turn,bool solo=false){
    if(solo){
        check(!wire::session() && turn>=1 &&
              GetFileAttributesW(L"..\\solo.allow")==FILE_ATTRIBUTE_ARCHIVE,"solo checkpoint");
    }else{
        check(GetFileAttributesW(L"..\\snapshot.allow")==FILE_ATTRIBUTE_ARCHIVE &&
          turn>=1 && wire::session() && wire::seats==2 && wire::side()==0 &&
          !wire::disconnected && !wire::waiting && wire::active<0 && !wire::length &&
          !wire::pending(),"private checkpoint");
    }
    for(const auto& list:lists)check(!list.size,"checkpoint with unfinished XP2 jobs");
    // The pinned MemoryOStream can borrow a non-growing, caller-owned buffer.
    // The output cap is independent of the normal per-worker job limit.
    // Reserve growth relative to the input, instead of committing 128 MiB
    // for every small solo branch. The non-growing writer must fit in full.
    constexpr size_t mib=1024*1024;
    const size_t capacity=stream.length+stream.length/2+16*mib;
    const size_t limit=solo?(capacity<128*mib?capacity:128*mib):16*mib;
    auto memory=static_cast<unsigned char*>(VirtualAlloc(nullptr,limit,MEM_RESERVE|MEM_COMMIT,PAGE_READWRITE));
    check(memory!=nullptr,"checkpoint memory");
    Reader writer{};
    auto make=native<void*(*)(Reader*)>(0x9a9fb0);
    check(make(&writer)==&writer && writer.table==address(core,0xac0000) &&
          !writer.pos && !writer.length && !writer.owner && !writer.data,"XP2 memory writer");
    writer.data=memory;
    writer.length=limit;
    auto save=method<int(*)(void*,Reader*)>(ctx,core,ContextTable,45,0x591720);
    int status=save(ctx,&writer);
    auto count=writer.pos;
    constexpr char tail[]="CONTEXT_ACHIEVEMENTS";
    check(status==0 && writer.data==memory && !writer.owner && writer.length==limit &&
          count>128 && count<limit &&
          std::memcmp(memory+count-sizeof(tail)+1,tail,sizeof(tail)-1)==0,"XP2 incomplete checkpoint");
    HANDLE file=CreateFileW(L"checkpoint.xp2",GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
    DWORD written=0;
    check(file!=INVALID_HANDLE_VALUE &&
          WriteFile(file,memory,static_cast<DWORD>(count),&written,nullptr) && written==count &&
          FlushFileBuffers(file) && CloseHandle(file),"checkpoint output");
    method<void(*)(Reader*,int)>(&writer,core,0xac0000,0,0x9aa090)(&writer,0);
    check(VirtualFree(memory,0,MEM_RELEASE)!=FALSE,"checkpoint release");
    return count;
}
}
