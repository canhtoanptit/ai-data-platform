package aep.packs.p1

deny contains "no_teams" if input.context.channel == "teams"

default require_approval := false
