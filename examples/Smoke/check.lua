local function record()
    Game:SetProperty("CommunityTurn", Game.GetCurrentGameTurn())
end
GameEvents.OnGameTurnStarted.Add(record)
return true
