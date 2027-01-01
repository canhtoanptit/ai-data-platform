"""`testing.search`: a fixed list of people, filtered by `q`. A row tagged `restricted` is returned only to a
caller with the role `hr_staff` — the tool decides on the caller it is told about (`ctx.subject`), as a system
of record would (scenario S28)."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool

# (id, name, restricted)
PEOPLE: tuple[tuple[str, str, bool], ...] = (
    ("p-1", "Ann Lee", False),
    ("p-2", "Ann Marie", False),
    ("p-3", "Bob Stone", False),
    ("p-4", "Carla Reyes", False),
    ("p-5", "Hidden Harriet", True),
)


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str


class Person(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str


class SearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Person]


@tool(id="testing.search", version="1.0.0")
async def search(args: SearchInput, ctx: ToolContext) -> SearchOutput:
    wanted = args.q.strip().lower()
    may_see_restricted = "hr_staff" in ctx.subject.roles
    return SearchOutput(
        items=[
            Person(id=ident, name=name)
            for ident, name, restricted in PEOPLE
            if wanted in name.lower() and (may_see_restricted or not restricted)
        ]
    )
