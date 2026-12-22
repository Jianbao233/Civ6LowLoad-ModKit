-- This probe observes the XP2 dispatch functions, not local Lua .Call calls.
-- Event counts are diagnostic context only, never part of the peer equality test.
local interval, counts = 0, {}
local function checkpoint()
    if interval==0 then
        local function trace(bus,forward)
            return function(name,...)
                if type(name)=="string" and name:match("^[%w_]+$") then
                    local key=bus.."."..name
                    counts[key]=(counts[key] or 0)+1
                end
                return forward(name,...)
            end
        end
        LLQAQueued=trace("Events",LLQAQueued)
        LLQAEvent=trace("GameEvents",LLQAEvent)
        LLQAFilter=trace("GameEvents",LLQAFilter)
    end
    interval=interval+1
    local list={}
    for k,n in pairs(counts) do list[#list+1]=k.."="..n end
    table.sort(list)
    LabIntervalContext="[D-CONTEXT] "..interval.." "..table.concat(list,",")
    counts={}
end

local function detailPlayer(add,key,p,id)
    local r=p:GetReligion()
    add(key.."faith",r:GetFaithBalance())
    add(key.."religion",r:GetReligionTypeCreated())
    add(key.."pantheon",r:GetPantheon())
    add(key.."science",p:GetTechs():GetScienceYield())
    add(key.."culture",p:GetCulture():GetCultureYield())
    local d=p:GetDiplomacy()
    for _,other in ipairs(PlayerManager.GetAliveMajorIDs()) do
        if id~=other then
            local prefix=key.."diplomacy."..other.."."
            add(prefix.."war",d:IsAtWarWith(other))
            add(prefix.."friend",d:HasDeclaredFriendship(other))
            add(prefix.."allied",d:HasAllied(other))
        end
    end
end

local function detailCity(add,key,c,buildings)
    local b=c:GetBuildings()
    local found=0
    for row in buildings() do
        if b:HasBuilding(row.Index) then
            add(key.."building."..row.Index,b:IsPillaged(row.Index) and "pillaged" or "intact")
            found=found+1
        end
    end
    add(key.."buildings",found)
    for _,name in ipairs({"FOOD","PRODUCTION","GOLD","SCIENCE","CULTURE","FAITH"}) do
        add(key.."yield."..name,c:GetYield(assert(YieldTypes[name])))
    end
    local product=c:GetBuildQueue():CurrentlyBuilding()
    assert(type(product)=="string" and not product:find("[\r\n]"),"Unexpected production item")
    add(key.."producing",product)
    local r=c:GetReligion()
    add(key.."religion",r:GetMajorityReligion())
    add(key.."pantheon",r:GetActivePantheon())
end

-- Lossless rows. Values -1..62 occupy one byte, larger type IDs are escaped.
-- RLE restarts every 32 plots so a changed tile never hides the next block.
local alphabet="0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"
local function pack(value)
    if value>=-1 and value<=62 then return alphabet:sub(value+2,value+2) end
    return "~"..value..";"
end

local function detailPlots(add)
    local n=Map.GetPlotCount()
    add("detail.plots",n)
    for first=0,n-1,32 do
        local tokens={}
        local last,count=nil,0
        local function flush()
            tokens[#tokens+1]=count>1 and (count.."*"..last) or last
        end
        for i=first,math.min(first+31,n-1) do
            local a=Map.GetPlotByIndex(i)
            local row=pack(a:GetTerrainType())..pack(a:GetOwner())..pack(a:GetFeatureType())..
                pack(a:GetImprovementType())..pack(a:IsImprovementPillaged() and 1 or 0)..
                pack(a:GetRouteType())..pack(a:IsRoutePillaged() and 1 or 0)..
                pack(a:GetResourceType())..pack(a:GetResourceCount())..
                pack(a:GetDistrictType())..pack(a:GetWonderType())
            if last and last~=row then flush();count=0 end
            count=count+1
            last=row
        end
        flush()
        add("plot."..first,table.concat(tokens,","))
    end
end

-- Deliberately no local player, camera, visibility or UI fields.
function LabState(detail,buildings,paginate)
    if detail then
        assert(buildings,"Expected a Buildings projection")
        checkpoint()
    end
    local rows={}
    local function add(k,v)
        if detail and type(v)=="number" then v=string.format("%.17g",v) end
        rows[#rows+1]=k.."="..tostring(v)
    end
    if detail then
        add("detail.version",1)
        detailPlots(add)
    end
    add("turn",Game.GetCurrentGameTurn())
    for _,id in ipairs(PlayerManager.GetAliveIDs()) do
        local p=Players[id]
        local key="player."..id.."."
        add(key.."score",p:GetScore())
        add(key.."human",p:IsHuman())
        add(key.."active",p:IsTurnActive())
        if p:IsMajor() then
            if detail then detailPlayer(add,key,p,id) end
            add(key.."research",p:GetTechs():GetResearchingTech())
            add(key.."civic",p:GetCulture():GetProgressingCivic())
            add(key.."gold",p:GetTreasury():GetGoldBalance())
            for _,other in ipairs(PlayerManager.GetAliveMajorIDs()) do
                if id~=other then add(key.."met."..other,p:GetDiplomacy():HasMet(other)) end
            end
        end
        for _,c in p:GetCities():Members() do
            local city=key.."city."..c:GetID().."."
            if detail then detailCity(add,city,c,buildings) end
            add(city.."x",c:GetX());add(city.."y",c:GetY());add(city.."population",c:GetPopulation())
        end
        for _,u in p:GetUnits():Members() do
            local unit=key.."unit."..u:GetID().."."
            add(unit.."x",u:GetX());add(unit.."y",u:GetY());add(unit.."type",u:GetType())
            add(unit.."damage",u:GetDamage());add(unit.."moves",u:GetMovesRemaining())
        end
    end
    -- Make nested property drift readable without relying on Lua hash order.
    local budget=1024
    local function escape(s)
        return (s:gsub("[^%w_.-]",function(c) return string.format("%%%02X",string.byte(c)) end))
    end
    local function watch(path,value,depth)
        budget=budget-1
        assert(depth<12 and budget>=0,"property watch budget")
        local kind=type(value)
        if kind=="table" then
            add(path,"table")
            for k,v in pairs(value) do
                assert(type(k)=="string" or type(k)=="number","unexpected property key")
                local index=type(k)=="string" and '"'..escape(k)..'"' or tostring(k)
                watch(path.."["..index.."]",v,depth+1)
            end
        else
            assert(kind=="nil" or kind=="string" or kind=="number" or kind=="boolean")
            add(path,kind..":"..(kind=="string" and escape(value) or tostring(value)))
        end
    end
    for _,k in ipairs(LabWatch or {}) do watch("property."..k,Game:GetProperty(k),0) end
    table.sort(rows)
    local result=table.concat(rows,"\n")
    if paginate then
        assert(#result<=4096*1024,"LabState exceeds solo page budget")
        LabPage=function(i) return result:sub(60000*i+1,60000*(i+1)) end
        return math.ceil(#result/60000)
    end
    assert(#result<=65536,"LabState reply budget exceeded, narrow the map or property watch")
    return result
end
return true
