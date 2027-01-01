"""Plans the platform builds itself, not a model (05 §5.3): `compile_compound` — the plan of a compound
request — here; `compile_workflow` — a workflow manifest's — with WP-5.3.

**`compile_compound(parts, registry, ctx, *, goal)`** (02 §8.7 step 5): one task per part whose status is
`run`, in message order — `task_id = part_<index>`, the capability and version from the part's own
decision, its literal `input` built by `aep.common.arguments.arguments_of`, the function the direct path
uses (the intent's mapped entities, then their defaults; `inputDefaults` are filled by the invoker's
preflight, there and here alike), `optional = True` so a part that fails fails alone, no `depends_on` and no
bindings. A capability that takes the request's message (`$ctx.message`, 05 §4.1) gets the part's own text:
the task runner reads it from the stored routing decision for a `part_<n>` task (`RunSpec.part_messages`,
WP-4.2). The plan's mode is `compound`, its goal the message as the user typed it (at most
`MAX_GOAL_CHARACTERS`: a goal is prose for the record, never an argument). The request service validates it
with `source = "compound"` — check 12 holds it to reads — and a plan that fails is a platform defect, never a
question for the user.

Nothing here decides anything: which parts run, and with which values, was routing's, as the caller.
"""

from collections.abc import Sequence

from aep.common.arguments import arguments_of
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import MAX_GOAL_CHARACTERS, Plan, PlanTask, part_task_id
from aep.common.routing_types import PartRouting
from aep.common.types import RequestContext
from aep.registry.snapshot import RegistrySnapshot

__all__ = ["compile_compound"]


def compile_compound(
    parts: Sequence[PartRouting], registry: RegistrySnapshot, ctx: RequestContext, *, goal: str
) -> Plan:
    """The plan of a compound request's runnable parts (see the module). `registry` is the snapshot being
    served: a part's intent is read from it for the entities that name the capability's inputs."""
    intents = {intent.intent_id: intent for intent in registry.intents_for(ctx.tenant_id)}
    tasks: list[PlanTask] = []
    for part in parts:
        decision = part.decision
        if part.status != "run" or decision is None or decision.capability is None:
            continue
        intent = None if decision.intent is None else intents.get(decision.intent)
        tasks.append(
            PlanTask(
                task_id=part_task_id(part.index),
                capability_id=decision.capability,
                capability_version=decision.capability_version,
                input=arguments_of(decision, intent, None),
                optional=True,
            )
        )
    return Plan(
        plan_id=new_id(IdPrefix.PLAN),
        goal=goal[:MAX_GOAL_CHARACTERS],
        execution_mode="compound",
        tasks=tasks,
    )
