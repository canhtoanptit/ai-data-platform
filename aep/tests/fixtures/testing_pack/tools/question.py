"""`testing.question`: answers with the question it was given — what shows that `$ctx.message` reached the
tool as the user's own words."""

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, tool


class QuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str


class QuestionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    echo: str


@tool(id="testing.question", version="1.0.0")
async def question(args: QuestionInput, ctx: ToolContext) -> QuestionOutput:
    return QuestionOutput(echo=args.question)
