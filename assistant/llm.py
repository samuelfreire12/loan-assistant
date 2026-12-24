"""The language model. This is the only file that knows about OpenAI."""

import json
from dataclasses import dataclass, field

from assistant.config import EMBEDDING_MODEL, MODEL, OPENAI_API_KEY, PRICES, REASONING


@dataclass
class Call:
    """A tool the model wants to use."""

    id: str
    name: str
    arguments: dict


@dataclass
class Turn:
    calls: list[Call]
    items: list = field(default_factory=list)  # what the model said, to send back in the next turn
    text: str = ""
    cost: float = 0.0


def cost_of(model: str, usage) -> float:
    price_in, price_cached, price_out = PRICES.get(model, (0, 0, 0))
    cached = usage.input_tokens_details.cached_tokens if usage.input_tokens_details else 0
    fresh = usage.input_tokens - cached
    return (fresh * price_in + cached * price_cached + usage.output_tokens * price_out) / 1_000_000


class OpenAIModel:
    def __init__(self, model: str = MODEL):
        from openai import OpenAI

        self.name = model
        self.client = OpenAI(api_key=OPENAI_API_KEY, timeout=30, max_retries=2)

    def respond(self, instructions: str, items: list, tools: list) -> Turn:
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
                except ValueError:  # the answer was cut in the middle
                    arguments = {}
                calls.append(Call(item.call_id, item.name, arguments))
        return Turn(calls, list(response.output), response.output_text, cost_of(self.name, response.usage))

    def embed(self, texts: list[str]) -> list[list[float]]:
        response = self.client.embeddings.create(model=EMBEDDING_MODEL, input=texts)
        return [item.embedding for item in response.data]
