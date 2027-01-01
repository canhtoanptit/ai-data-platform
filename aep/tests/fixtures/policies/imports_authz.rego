package aep.packs.p1

import data.aep.authz

deny contains "never" if authz.allow == false
