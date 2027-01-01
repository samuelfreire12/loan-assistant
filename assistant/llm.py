import json
from dataclasses import dataclass, field

from assistant import budget
from assistant.config import EMBEDDING_MODEL, EMBEDDING_PRICE, MODEL, OPENAI_API_KEY, PRICES, REASONING


@dataclass
class Call:
    id: str
    name: str
    arguments: dict


@dataclass
class Turn:
    calls: list[Call]
    items: list = field(default_factory=list)
    cost: float = 0.0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0


def cost_of(model: str, fresh: int, cached: int, output: int) -> float:
    # A model without a known price counts as the most expensive one, so the budget still holds.
    price_in, price_cached, price_out = PRICES.get(model) or max(PRICES.values())
    return (fresh * price_in + cached * price_cached + output * price_out) / 1_000_000


class OpenAIModel:
    def __init__(self, model: str = MODEL):
        from openai import OpenAI

        self.name = model
        self.client = OpenAI(api_key=OPENAI_API_KEY, timeout=30, max_retries=2)

    def respond(self, instructions: str, items: list, tools: list) -> Turn:
        budget.check()
        options = {"reasoning": {"effort": REASONING}} if REASONING else {}
        response = self.client.responses.create(
            model=self.name, instructions=instructions, input=items, tools=tools,
            tool_choice="required", max_output_tokens=3000, **options,
        )
        calls = []
        for item in response.output:
            if item.type == "function_call":
                try:
                    arguments = json.loads(item.arguments)
                except ValueError:
                    arguments = {}
                calls.append(Call(item.call_id, item.name, arguments))
        usage = response.usage
        cached = usage.input_tokens_details.cached_tokens if usage.input_tokens_details else 0
        cost = cost_of(self.name, usage.input_tokens - cached, cached, usage.output_tokens)
        budget.add(cost)
        return Turn(calls, list(response.output), cost, usage.input_tokens, cached, usage.output_tokens)

    def embed(self, texts: list[str]) -> list[list[float]]:
        budget.check()
        response = self.client.embeddings.create(model=EMBEDDING_MODEL, input=texts)
        budget.add(response.usage.total_tokens * EMBEDDING_PRICE / 1_000_000)
        return [item.embedding for item in response.data]
