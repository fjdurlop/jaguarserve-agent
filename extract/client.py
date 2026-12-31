"""Calls the model for extraction. Separate from the chat client: no streaming, no tools, fixed schema."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, NotFoundError
from pydantic import ValidationError

from agent.llm import strip_think
from extract.prompts import build_messages
from extract.schema import ProductSheet, response_format

MAX_SHEET_CHARS = 20_000


class ServerError(Exception):
    """The whole run cannot continue (server down, unknown model)."""


@dataclass
class Result:
    id: str
    product: ProductSheet | None = None
    error: str | None = None
    raw: str = ""


class Extractor:
    def __init__(
        self,
        base_url: str,
        model: str,
        prompt: str,
        api_key: str = "EMPTY",
        timeout: float = 60.0,
        max_tokens: int = 1024,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.model = model
        self.prompt = prompt
        self.max_tokens = max_tokens
        self.client = AsyncOpenAI(
            base_url=base_url.rstrip("/"),
            api_key=api_key or "EMPTY",
            timeout=timeout,
            max_retries=1,
            http_client=http_client,
        )

    async def extract(self, sheet_id: str, sheet: str) -> Result:
        if not sheet.strip():
            return Result(sheet_id, error="empty sheet")
        if len(sheet) > MAX_SHEET_CHARS:
            return Result(sheet_id, error=f"sheet longer than {MAX_SHEET_CHARS} characters")
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=build_messages(sheet, self.prompt),
                response_format=response_format(),
                temperature=0,
                max_tokens=self.max_tokens,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        except NotFoundError as exc:  # never fall back to another model silently
            raise ServerError(f"the server does not serve model {self.model!r}") from exc
        except APITimeoutError:  # subclass of APIConnectionError: must come first
            return Result(sheet_id, error="timeout")
        except APIConnectionError as exc:
            raise ServerError("cannot reach the model server") from exc
        except APIStatusError as exc:
            return Result(sheet_id, error=f"server returned {exc.status_code}")
        if not resp.choices:
            return Result(sheet_id, error="empty answer")
        raw = strip_think(resp.choices[0].message.content or "")
        if resp.choices[0].finish_reason == "length":
            return Result(sheet_id, error="answer cut at the token limit", raw=raw)
        try:
            return Result(sheet_id, product=ProductSheet.model_validate_json(raw), raw=raw)
        except ValidationError:
            return Result(sheet_id, error="answer is not valid product JSON", raw=raw)

    async def close(self) -> None:
        await self.client.close()


async def extract_many(
    extract: Callable[[str, str], Awaitable[Result]], sheets: Iterable[tuple[str, str]], concurrency: int
) -> list[Result]:
    """Run with at most `concurrency` requests in flight, results in input order."""
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(sheet_id: str, text: str) -> Result:
        async with gate:
            return await extract(sheet_id, text)

    tasks = [asyncio.create_task(one(i, t)) for i, t in sheets]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
