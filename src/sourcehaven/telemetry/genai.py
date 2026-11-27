"""OpenTelemetry GenAI semantic-convention attribute names.

The conventions are still in Development status, and the Python constants live in a private,
deprecated module of `opentelemetry-semantic-conventions`, so the names are defined here.
"""

from typing import Final

GEN_AI_PROVIDER_NAME: Final[str] = "gen_ai.provider.name"
GEN_AI_OPERATION_NAME: Final[str] = "gen_ai.operation.name"
GEN_AI_REQUEST_MODEL: Final[str] = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL: Final[str] = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS: Final[str] = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS: Final[str] = "gen_ai.usage.output_tokens"
GEN_AI_RESPONSE_FINISH_REASONS: Final[str] = "gen_ai.response.finish_reasons"
GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK: Final[str] = "gen_ai.response.time_to_first_chunk"
