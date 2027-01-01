import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from assistant import tracing
from assistant.config import VERSION


@dataclass
class Run:
    finished: bool
    cost: float
    seconds: float
    trace_id: str


def tool(name: str, description: str, **properties) -> dict:
    return {
        "type": "function", "name": name, "description": description, "strict": True,
        "parameters": {
            "type": "object", "properties": properties, "required": list(properties), "additionalProperties": False,
        },
    }


def respond(model, instructions: str, items: list, tools: list):
    with tracing.span(f"chat {model.name}", **{"gen_ai.operation.name": "chat", "gen_ai.request.model": model.name}) as span:
        turn = model.respond(instructions, items, tools)
        span.set_attributes({
            "gen_ai.usage.input_tokens": turn.input_tokens, "gen_ai.usage.cached_tokens": turn.cached_tokens,
            "gen_ai.usage.output_tokens": turn.output_tokens, "app.cost": turn.cost,
            "app.output": tracing.shorten([{"tool": c.name, "arguments": c.arguments} for c in turn.calls]),
        })
        return turn


def execute(call, handlers: dict[str, Callable]) -> tuple[dict, bool]:
    """Runs a tool. A handler returns what the model reads and whether the work is finished."""
    with tracing.span(f"execute_tool {call.name}", **{
        "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": call.name, "app.input": tracing.shorten(call.arguments),
    }) as span:
        if call.name not in handlers:
            output, finished = {"error": "Unknown tool."}, False
        else:
            output, finished = handlers[call.name](call.arguments)
        if "error" in output:
            tracing.fail(span, str(output["error"]))
        span.set_attribute("app.output", tracing.shorten(output))
        return output, finished


def run(name: str, instructions: str, message: str, tools: list, handlers: dict[str, Callable], model, max_turns: int) -> Run:
    """Lets the model use tools until a handler says that the work is finished or the turns run out."""
    started, cost, finished = time.perf_counter(), 0.0, False
    items: list = [{"role": "user", "content": message}]
    with tracing.span(name, **{"app.version": VERSION, "app.input": tracing.shorten(message)}) as root:
        for _ in range(max_turns):
            turn = respond(model, instructions, items, tools)
            cost += turn.cost
            items += turn.items
            if not turn.calls:
                items.append({"role": "user", "content": f"Use one of the tools. To finish, use {tools[-1]['name']}."})
            for call in turn.calls:
                output, done = execute(call, handlers)
                finished = finished or done
                items.append({"type": "function_call_output", "call_id": call.id, "output": json.dumps(output, default=str)})
            if finished:
                break
        root.set_attributes({"app.cost": cost, "app.finished": finished})
        id_ = tracing.trace_id(root)
    return Run(finished, round(cost, 6), round(time.perf_counter() - started, 2), id_)
