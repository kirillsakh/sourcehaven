from collections.abc import AsyncIterator
from contextvars import Token

from opentelemetry import context as otel_context
from opentelemetry.context import Context


async def iterate_in_context[T](ctx: Context, stream: AsyncIterator[T]) -> AsyncIterator[T]:
    """Run each step of `stream` with `ctx` attached, and none of the consumer's code.

    A context attached in an async generator must never stay attached across a `yield`: the
    consumer resumes in its own context, and a later `detach` would fail or leak. So `ctx` is
    attached for exactly one `anext` at a time. Spans that `stream` creates while it runs, such
    as an HTTP client span, become children of the span in `ctx`.

    Closing this iterator does not close `stream`; its owner closes it.

    Args:
        ctx: The context to run each step in.
        stream: The iterator to step through.

    Yields:
        The items of `stream`, unchanged.
    """
    while True:
        token: Token[Context] = otel_context.attach(ctx)
        try:
            item: T = await anext(stream)
        except StopAsyncIteration:
            return
        finally:
            otel_context.detach(token)
        yield item
