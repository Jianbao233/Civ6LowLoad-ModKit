-- Optional test probe. Bound to one trusted step by d_actions.guard.
-- Native player commands are separate from deterministic per-peer fixture edits.
assert(DScenarioActions == nil, "reserved DScenarioActions already defined")

local function integer(n, limit, what)
    assert(type(n) == "number" and n >= 0 and n < limit and n % 1 == 0, "invalid " .. what)
    return n
end

local function player(id)
    return assert(Players[integer(id, 64, "player")], "missing player " .. id)
end

local function index(rows, key)
    assert(type(key) == "string", "use a GameInfo type name, not a hash or index")
    return assert(rows[key], "unknown type " .. key).Index
end

local function expect(actual, wanted, label)
    assert(type(wanted) ~= "table", "compare a scalar property field")
    assert(actual == wanted, (label or "value") .. " expected " .. tostring(wanted)
        .. " (" .. type(wanted) .. "), got " .. tostring(actual) .. " (" .. type(actual) .. ")")
    return true
end

local function plot(x, y)
    local w, h = Map.GetGridSize()
    if y == nil then
        return assert(Map.GetPlotByIndex(integer(x, w*h, "plot index")), "missing plot")
    end
    return assert(Map.GetPlot(integer(x, w, "x"), integer(y, h, "y")), "missing plot")
end

local function unit(id, key)
    local units = player(id):GetUnits()
    if type(key) == "number" then
        return assert(units:FindID(integer(key, 2147483648, "unit ID")), "missing unit " .. key)
    end
    local kind, found = index(GameInfo.Units, key), nil
    for _, u in units:Members() do
        if u:GetType() == kind then
            assert(not found, "multiple " .. key .. " units, use the unit ID")
            found = u
        end
    end
    return assert(found, "missing " .. key)
end

local function capital(id)
    return assert(player(id):GetCities():GetCapitalCity(), "missing capital of " .. id)
end

local function property(key, ...)
    local value = Game:GetProperty(key)
    for i = 1, select("#", ...) do
        assert(type(value) == "table", "missing property path in " .. key)
        value = value[select(i, ...)]
    end
    return value
end

function DScenarioActions(actor)
    local T = {Expect=expect, Plot=plot, Unit=unit, Capital=capital, Property=property}

    function T.ExpectPosition(id, key, x, y)
        local u = unit(id, key)
        expect(u:GetX(), x, "unit x")
        return expect(u:GetY(), y, "unit y")
    end

    function T.ExpectResearch(id, tech, civic)
        local p = player(id)
        expect(p:GetTechs():GetResearchingTech(), index(GameInfo.Technologies, tech), "research")
        if civic then
            expect(p:GetCulture():GetProgressingCivic(), index(GameInfo.Civics, civic), "civic")
        end
        return true
    end

    function T.ExpectImprovement(site, kind, pillaged)
        local p = plot(site)
        expect(p:GetImprovementType(), index(GameInfo.Improvements, kind), "improvement")
        return expect(p:IsImprovementPillaged(), pillaged, "pillaged")
    end

    if actor ~= nil then
        expect(Game.GetLocalPlayer(), actor, "wrong local seat")
        local sent = false
        local function submit(kind, id, args)
            assert(not sent, "one action per actor step")
            sent = true
            XP2Wire.Submit(kind, id, args)
            return true
        end

        function T.CreateCity(settler)
            local u = unit(actor, settler or "UNIT_SETTLER")
            expect(u:GetType(), GameInfo.Units.UNIT_SETTLER.Index, "settler")
            return submit(UnitOperationTypes.FOUND_CITY, u:GetID(), {})
        end

        function T.Research(tech)
            local op = PlayerOperations
            return submit(op.RESEARCH, actor, {
                [op.PARAM_TECH_TYPE] = {index(GameInfo.Technologies, tech)},
                [op.PARAM_INSERT_MODE] = op.VALUE_EXCLUSIVE
            })
        end

        function T.Civic(civic)
            local op = PlayerOperations
            return submit(op.PROGRESS_CIVIC, actor, {
                [op.PARAM_CIVIC_TYPE] = {index(GameInfo.Civics, civic)},
                [op.PARAM_INSERT_MODE] = op.VALUE_EXCLUSIVE
            })
        end

        local function target(op, key, x, y)
            assert(y ~= nil, "target requires x,y")
            plot(x, y)
            local m = UnitOperationTypes
            return submit(op, unit(actor, key):GetID(), {[m.PARAM_X]=x, [m.PARAM_Y]=y})
        end
        function T.Move(key, x, y) return target(UnitOperationTypes.MOVE_TO, key, x, y) end
        function T.RangeAttack(key, x, y) return target(UnitOperationTypes.RANGE_ATTACK, key, x, y) end

        function T.Trade(key, x, y)
            assert(y ~= nil, "trade requires destination x,y")
            plot(x, y)
            local m, u = UnitOperationTypes, unit(actor, key)
            expect(u:GetType(), GameInfo.Units.UNIT_TRADER.Index, "trader")
            return submit(m.MAKE_TRADE_ROUTE, u:GetID(), {
                [m.PARAM_X0]=x, [m.PARAM_Y0]=y, [m.PARAM_X1]=u:GetX(), [m.PARAM_Y1]=u:GetY()
            })
        end
        return T
    end

    -- Every peer follows these same setup operations. No wire frame is sent.
    function T.SetProperty(key, value)
        assert(type(key) == "string" and #key > 0, "property key")
        Game:SetProperty(key, value)
        if type(value) == "table" then
            return expect(type(property(key)), "table", key)
        end
        return expect(property(key), value, key)
    end

    function T.SetPopulation(id, population)
        local city = capital(id)
        assert(integer(population, 1000, "population") > 0, "expected positive population")
        city:ChangePopulation(population - city:GetPopulation())
        XP2Host.Publish()
        return expect(capital(id):GetPopulation(), population, "population")
    end

    function T.CreateUnit(id, kind, x, y)
        local expected = index(GameInfo.Units, kind)
        player(id)
        assert(y ~= nil, "spawn requires x,y")
        plot(x, y)
        local key = assert(UnitManager.InitUnit(id, kind, x, y), "spawn failed"):GetID()
        XP2Host.Publish()
        expect(unit(id, key):GetType(), expected, "spawned type")
        T.ExpectPosition(id, key, x, y)
        return key
    end

    function T.SetDamage(id, key, damage)
        local u = unit(id, key)
        u:ChangeDamage(integer(damage, 100, "damage") - u:GetDamage())
        XP2Host.Publish()
        return expect(unit(id, key):GetDamage(), damage, "damage")
    end

    function T.PlaceImprovement(site, kind, owner)
        local p = plot(site)
        player(owner)
        expect(p:GetOwner(), owner, "plot owner")
        expect(p:GetImprovementType(), -1, "vacant improvement")
        expect(p:GetDistrictType(), -1, "vacant district")
        ImprovementBuilder.SetImprovementType(p, index(GameInfo.Improvements, kind), owner)
        XP2Host.Publish()
        return T.ExpectImprovement(site, kind, false)
    end

    function T.RemoveImprovement(site, kind)
        local p = plot(site)
        expect(p:GetImprovementType(), index(GameInfo.Improvements, kind), "existing improvement")
        ImprovementBuilder.SetImprovementType(p, -1, -1)
        XP2Host.Publish()
        return expect(p:GetImprovementType(), -1, "removed improvement")
    end

    local function change(site, flag)
        local p = plot(site)
        local before = p:GetImprovementType()
        assert(before >= 0, "missing improvement")
        expect(p:IsImprovementPillaged(), not flag, "prior pillaged")
        ImprovementBuilder.SetImprovementPillaged(p, flag)
        XP2Host.Publish()
        expect(p:GetImprovementType(), before, "improvement changed")
        return expect(p:IsImprovementPillaged(), flag, "pillaged")
    end
    function T.Pillage(site) return change(site, true) end
    function T.Repair(site) return change(site, false) end
    return T
end
return true
