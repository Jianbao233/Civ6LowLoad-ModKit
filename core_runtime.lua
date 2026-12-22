-- The engine owns all Gameplay objects. This file supplies the app-side event lists.
MapModData, GameCoreState, ExposedMembers = {}, {}, {}
io, os, package, require, dofile, loadfile, debug = nil, nil, nil, nil, nil, nil, nil
local calls = 0
function LLQACallbacks() return calls end
local bridged = {PlayerTurnActivated=true, PlayerTurnDeactivated=true,
                 TurnBegin=true, TurnEnd=true, PreTurnBegin=true,
                 FeatureAddedToMap=true, FeatureRemovedFromMap=true, FeatureChanged=true,
                 CityAddedToMap=true, CityInitialized=true, CityTileOwnershipChanged=true,
                 CityTransfered=true, CityProjectCompleted=true, Combat=true,
                 UnitAddedToMap=true, UnitRemovedFromMap=true, UnitUpgraded=true,
                 UnitGreatPersonCreated=true, UnitMoved=true, UnitMoveComplete=true,
                 UnitMovementPointsChanged=true, UnitMovementPointsCleared=true,
                 UnitMovementPointsRestored=true, UnitTeleported=true,
                 ImprovementChanged=true, ImprovementAddedToMap=true,
                 ImprovementRemovedFromMap=true, GameCoreEventPublishComplete=true}
for _,name in ipairs({"CityPopulationChanged","CapitalCityChanged","UnitDamageChanged",
    "UnitChargesChanged","UnitActivityChanged","UnitKilledInCombat","UnitEnterFormation",
    "UnitExitFormation","ResearchChanged","CivicChanged","RemotePlayerTurnBegin","RemotePlayerTurnEnd"}) do
    bridged[name]=true
end
local unbridged = {}
function LLQAUnbridged()
    local names = {}
    for name, count in pairs(unbridged) do
        if count > 0 then names[#names + 1] = name end
    end
    table.sort(names)
    return table.concat(names,",")
end
local function makeList(name, queued)
    local track = queued and not bridged[name]
    local subscriptions = {}
    local function add(fn)
        assert(type(fn) == "function", "callback expected")
        if track then unbridged[name] = (unbridged[name] or 0) + 1 end
        subscriptions[#subscriptions + 1] = fn
    end
    local function remove(fn)
        for i = #subscriptions, 1, -1 do
            if subscriptions[i] == fn then
                if track then unbridged[name] = unbridged[name] - 1 end
                table.remove(subscriptions, i)
            end
        end
    end
    local function send(mode, ...)
        local copy = {}
        for i, fn in ipairs(subscriptions) do copy[i] = fn end
        local value
        for _, fn in ipairs(copy) do
            calls = calls + 1
            local out = fn(...)
            if out ~= nil then value = out end
            if mode == "all" and out == false then return false end
            if mode == "any" and out then return true end
        end
        return value
    end
    local ev = {
        Add = add, Remove = remove,
        Call = function(...) return send("call", ...) end,
        TestAll = function(...) return send("all", ...) end,
        TestAny = function(...) return send("any", ...) end
    }
    return setmetatable(ev, {__call = function(_, ...) return ev.Call(...) end})
end
local function bus(queued)
    return setmetatable({}, {__index = function(t,k)
        local ev = makeList(k,queued)
        rawset(t,k,ev)
        return ev
    end})
end
Events, GameEvents, LuaEvents = bus(true), bus(false), bus(false)
function LLQAEvent(name, method, unsupported, ...)
    local ev = rawget(GameEvents,name)
    if not ev then return 0 end
    assert(not unsupported, 'unsupported event argument in ' .. name)
    local answer = ev[method](...)
    if answer == nil then return 0 end
    return answer and 2 or 1
end
function LLQAQueued(name, ...)
    local ev = rawget(Events,name)
    if ev then ev.Call(...) end
    return 0
end
function LLQAPublish()
    Events.GameCoreEventPublishComplete.Call()
    return 0
end

function LLQAFilter(name, unsupported, ...)
    local ev = rawget(GameEvents,name)
    if not ev then return nil end
    assert(not unsupported, 'unsupported event argument in ' .. name)
    ev.Call(...)
    return select(select('#',...),...)
end
