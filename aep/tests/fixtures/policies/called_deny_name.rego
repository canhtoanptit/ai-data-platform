package aep.packs.p1

deny contains sprintf("channel_%s", [input.context.channel]) if input.context.channel == "teams"
