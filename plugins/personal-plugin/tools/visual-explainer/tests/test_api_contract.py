"""Contract tests: what the tool actually sends to Claude and Gemini, and how it reads replies.

Every Claude call site is driven with a reply built from the SDK's own types,
whose FIRST block is a thinking block (current models think by default). Code
that reads ``response.content[0].text`` fails these tests, because a
``ThinkingBlock`` has no ``text`` attribute.

Expected values are read from the code's own constants (``CLAUDE_MAX_TOKENS``,
``InternalConfig`` defaults), never restated.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
import pytest
from anthropic.types import Message, TextBlock, ThinkingBlock, Usage

from visual_explainer import image_evaluator, prompt_generator, prompt_refiner
from visual_explainer.api_setup import validate_anthropic_key
from visual_explainer.claude_reply import CLAUDE_MAX_TOKENS, ClaudeReplyError, reply_text
from visual_explainer.concept_analyzer import call_claude_for_analysis
from visual_explainer.config import InternalConfig
from visual_explainer.image_evaluator import ImageEvaluationError, ImageEvaluator
from visual_explainer.image_generator import GeminiImageGenerator
from visual_explainer.models import PageType
from visual_explainer.prompt_generator import PromptGenerationError, PromptGenerator
from visual_explainer.prompt_refiner import PromptRefiner

# Parameters the tool must not send: API version 2026-10-21 rejects the
# sampling ones, and thinking/effort are deliberately left at model defaults.
FORBIDDEN_PARAMS = ("temperature", "top_p", "top_k", "thinking", "output_config")

# Every stop_reason the Messages API documents, plus one it does not.
ALL_STOP_REASONS = (
    "end_turn",
    "max_tokens",
    "stop_sequence",
    "tool_use",
    "pause_turn",
    "refusal",
    "model_context_window_exceeded",
    "some_future_reason",
)
INCOMPLETE_STOPS = {"refusal", "max_tokens", "model_context_window_exceeded"}


def make_message(*blocks: Any, stop_reason: str = "end_turn") -> Message:
    """Build a real SDK Message (constructed without validation of open enums)."""
    return Message.model_construct(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-test",
        content=list(blocks),
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=Usage.model_construct(input_tokens=1, output_tokens=1),
    )


def thinking() -> ThinkingBlock:
    return ThinkingBlock(type="thinking", thinking="", signature="sig")


def text(value: str) -> TextBlock:
    return TextBlock(type="text", text=value, citations=None)


def thinking_then_json(payload: Any) -> Message:
    return make_message(thinking(), text(json.dumps(payload)))


def assert_contract(kwargs: dict[str, Any], model: str) -> None:
    assert kwargs["model"] == model
    assert kwargs["max_tokens"] == CLAUDE_MAX_TOKENS
    for name in FORBIDDEN_PARAMS:
        assert name not in kwargs, f"{name} must not be sent"


# ---------------------------------------------------------------------------
# reply_text helper
# ---------------------------------------------------------------------------


class TestReplyText:
    def test_thinking_block_first_text_still_found(self):
        assert reply_text(make_message(thinking(), text("answer"))) == "answer"

    def test_text_blocks_joined_in_order(self):
        reply = make_message(text("a"), thinking(), text("b"))
        assert reply_text(reply) == "ab"

    @pytest.mark.parametrize("stop_reason", ALL_STOP_REASONS)
    def test_stop_reasons(self, stop_reason):
        reply = make_message(thinking(), text("{}"), stop_reason=stop_reason)
        if stop_reason in INCOMPLETE_STOPS:
            with pytest.raises(ClaudeReplyError) as exc_info:
                reply_text(reply)
            assert exc_info.value.stop_reason == stop_reason
            assert stop_reason in str(exc_info.value)
        else:
            assert reply_text(reply) == "{}"

    def test_refusal_raises_even_with_text(self):
        reply = make_message(text("I can't help with that."), stop_reason="refusal")
        with pytest.raises(ClaudeReplyError, match="declined"):
            reply_text(reply)

    def test_max_tokens_raises(self):
        reply = make_message(thinking(), text('{"partial": '), stop_reason="max_tokens")
        with pytest.raises(ClaudeReplyError, match="max_tokens"):
            reply_text(reply)

    @pytest.mark.parametrize(
        "blocks",
        [(), (thinking(),), (thinking(), text("   "))],
        ids=["empty", "thinking-only", "blank-text"],
    )
    def test_no_text_raises(self, blocks):
        with pytest.raises(ClaudeReplyError, match="no text"):
            reply_text(make_message(*blocks))

    def test_is_value_error(self):
        assert issubclass(ClaudeReplyError, ValueError)

    def test_non_string_stop_reason_ignored(self):
        reply = MagicMock()
        reply.content = [MagicMock(type="text", text="ok")]
        assert reply_text(reply) == "ok"


# ---------------------------------------------------------------------------
# Claude call sites: arguments sent and reply handling
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_anthropic_cls():
    """Patch the Anthropic client class wherever the tool constructs one."""
    with (
        patch.object(prompt_generator.anthropic, "Anthropic") as cls,
        patch.object(image_evaluator.anthropic, "Anthropic", cls),
    ):
        yield cls


class TestDefaultModels:
    def test_claude_default_is_current_sonnet(self):
        assert InternalConfig().claude_model == "claude-sonnet-5-5"

    def test_gemini_default_is_ga_nano_banana_pro(self):
        assert InternalConfig().gemini_model == "gemini-3-pro-image"
        assert GeminiImageGenerator.MODEL_ID == InternalConfig().gemini_model

    @pytest.mark.parametrize("module", [prompt_generator, image_evaluator, prompt_refiner])
    def test_module_defaults_match_config(self, module):
        assert module.DEFAULT_MODEL == InternalConfig().claude_model

    def test_from_env_default_matches_field_default(self, monkeypatch):
        for var in ("VISUAL_EXPLAINER_CLAUDE_MODEL", "VISUAL_EXPLAINER_GEMINI_MODEL"):
            monkeypatch.delenv(var, raising=False)
        env, field = InternalConfig.from_env(), InternalConfig()
        assert (env.claude_model, env.gemini_model) == (field.claude_model, field.gemini_model)


class TestConceptAnalysisCall:
    @pytest.mark.asyncio
    async def test_sends_model_and_max_tokens(
        self, monkeypatch, mock_claude_concept_analysis_response
    ):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        config = InternalConfig(claude_model="claude-model-under-test")
        with patch("visual_explainer.concept_analyzer.anthropic.Anthropic") as cls:
            create = cls.return_value.messages.create
            create.return_value = thinking_then_json(mock_claude_concept_analysis_response)
            result = await call_claude_for_analysis("content", config)
        assert result["title"] == mock_claude_concept_analysis_response["title"]
        assert_contract(create.call_args.kwargs, "claude-model-under-test")

    @pytest.mark.asyncio
    async def test_refusal_is_reported(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        with patch("visual_explainer.concept_analyzer.anthropic.Anthropic") as cls:
            cls.return_value.messages.create.return_value = make_message(
                text("no"), stop_reason="refusal"
            )
            with pytest.raises(ValueError, match="declined"):
                await call_claude_for_analysis("content", InternalConfig())


class TestPromptGenerationCall:
    def test_sends_model_and_max_tokens(
        self,
        mock_anthropic_cls,
        sample_concept_analysis,
        sample_style_config,
        mock_claude_prompt_generation_response,
    ):
        create = mock_anthropic_cls.return_value.messages.create
        create.return_value = thinking_then_json(mock_claude_prompt_generation_response)
        gen = PromptGenerator(api_key="k", model="claude-model-under-test")
        prompts = gen.generate_prompts(sample_concept_analysis, sample_style_config)
        assert len(prompts) == len(mock_claude_prompt_generation_response)
        assert_contract(create.call_args.kwargs, "claude-model-under-test")

    @pytest.mark.parametrize("stop_reason", sorted(INCOMPLETE_STOPS))
    def test_incomplete_reply_is_reported(
        self, mock_anthropic_cls, sample_concept_analysis, sample_style_config, stop_reason
    ):
        mock_anthropic_cls.return_value.messages.create.return_value = make_message(
            thinking(), text("[{"), stop_reason=stop_reason
        )
        gen = PromptGenerator(api_key="k")
        with pytest.raises(PromptGenerationError, match=stop_reason):
            gen.generate_prompts(sample_concept_analysis, sample_style_config)

    def test_infographic_call(self, mock_anthropic_cls, sample_style_config):
        create = mock_anthropic_cls.return_value.messages.create
        create.return_value = make_message(thinking(), text("page prompt"))
        gen = PromptGenerator(api_key="k", model="claude-model-under-test")
        gen.infographic_builder = MagicMock()
        gen.infographic_builder.build_infographic_page_prompt.return_value = "ask"
        analysis = MagicMock()
        analysis.page_recommendation.page_count = 1
        analysis.page_recommendation.pages = [
            MagicMock(page_type=PageType.HERO_SUMMARY, page_number=1)
        ]
        prompts = gen.generate_infographic_prompts(analysis, sample_style_config)
        assert len(prompts) == 1
        gen.infographic_builder.parse_infographic_response.assert_called_once_with("page prompt")
        assert_contract(create.call_args.kwargs, "claude-model-under-test")


class TestRefinementCall:
    def test_sends_model_and_max_tokens(
        self, sample_image_prompt, sample_evaluation_result, sample_style_config
    ):
        client = MagicMock()
        client.messages.create.return_value = thinking_then_json({"main_prompt": "Refined"})
        refiner = PromptRefiner(client=client, model="claude-model-under-test")
        result = refiner.refine_prompt(
            original=sample_image_prompt,
            feedback=sample_evaluation_result,
            attempt=2,
            style=sample_style_config,
        )
        assert result.prompt.main_prompt == "Refined"
        assert_contract(client.messages.create.call_args.kwargs, "claude-model-under-test")

    def test_refusal_is_reported(
        self, sample_image_prompt, sample_evaluation_result, sample_style_config
    ):
        client = MagicMock()
        client.messages.create.return_value = make_message(text("no"), stop_reason="refusal")
        with pytest.raises(PromptGenerationError, match="declined"):
            PromptRefiner(client=client).refine_prompt(
                original=sample_image_prompt,
                feedback=sample_evaluation_result,
                attempt=2,
                style=sample_style_config,
            )


class TestEvaluationCall:
    def test_sends_model_max_tokens_and_image_block(
        self, mock_anthropic_cls, sample_image_bytes, mock_claude_passing_evaluation_response
    ):
        create = mock_anthropic_cls.return_value.messages.create
        create.return_value = thinking_then_json(mock_claude_passing_evaluation_response)
        evaluator = ImageEvaluator(
            api_key="k",
            model="claude-model-under-test",
            internal_config=InternalConfig(claude_loop_model=None),
        )
        result = evaluator.evaluate_image(
            image_bytes=sample_image_bytes, intent="x", criteria=["c"], context={}
        )
        assert result.overall_score == mock_claude_passing_evaluation_response["overall_score"]

        kwargs = create.call_args.kwargs
        assert_contract(kwargs, "claude-model-under-test")
        (message,) = kwargs["messages"]
        assert message["role"] == "user"
        image_block, text_block = message["content"]
        assert image_block["type"] == "image"
        source = image_block["source"]
        assert source["type"] == "base64"
        assert source["media_type"] in {"image/jpeg", "image/png", "image/gif", "image/webp"}
        assert isinstance(source["data"], str) and source["data"]
        assert text_block["type"] == "text" and text_block["text"]

    def test_max_tokens_is_reported(self, mock_anthropic_cls, sample_image_bytes):
        mock_anthropic_cls.return_value.messages.create.return_value = make_message(
            thinking(), stop_reason="max_tokens"
        )
        evaluator = ImageEvaluator(api_key="k")
        with pytest.raises(ImageEvaluationError, match="max_tokens"):
            evaluator.evaluate_image(
                image_bytes=sample_image_bytes, intent="x", criteria=["c"], context={}
            )


# ---------------------------------------------------------------------------
# Key-check ping
# ---------------------------------------------------------------------------


class TestKeyCheckPing:
    def test_uses_configured_model(self, monkeypatch):
        monkeypatch.setenv("VISUAL_EXPLAINER_CLAUDE_MODEL", "claude-model-from-env")
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as cls:
            valid, error = validate_anthropic_key("sk-ant-test")
        assert (valid, error) == (True, None)
        kwargs = cls.return_value.messages.create.call_args.kwargs
        assert kwargs["model"] == "claude-model-from-env"
        assert kwargs["max_tokens"] == 1
        for name in FORBIDDEN_PARAMS:
            assert name not in kwargs

    def test_defaults_to_config_model(self, monkeypatch):
        monkeypatch.delenv("VISUAL_EXPLAINER_CLAUDE_MODEL", raising=False)
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as cls:
            validate_anthropic_key("sk-ant-test")
        sent = cls.return_value.messages.create.call_args.kwargs["model"]
        assert sent == InternalConfig().claude_model

    def test_explicit_model_wins(self):
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as cls:
            validate_anthropic_key("sk-ant-test", model="claude-explicit")
        assert cls.return_value.messages.create.call_args.kwargs["model"] == "claude-explicit"

    def test_bad_request_means_key_valid(self):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        response = httpx2.Response(400, request=request)
        error = anthropic.BadRequestError("invalid_request_error", response=response, body=None)
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as cls:
            cls.return_value.messages.create.side_effect = error
            assert validate_anthropic_key("sk-ant-test") == (True, None)

    def test_unknown_model_reported(self):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        response = httpx2.Response(404, request=request)
        error = anthropic.NotFoundError("not_found_error", response=response, body=None)
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as cls:
            cls.return_value.messages.create.side_effect = error
            valid, message = validate_anthropic_key("sk-ant-test", model="claude-nope")
        assert not valid
        assert message is not None and "claude-nope" in message


# ---------------------------------------------------------------------------
# Gemini call
# ---------------------------------------------------------------------------


def _gemini_call(generator: GeminiImageGenerator, image_size: str | None) -> Any:
    client = MagicMock()
    part = MagicMock()
    part.inline_data.data = b"img"
    client.models.generate_content.return_value = MagicMock(parts=[part])
    generator._client = client
    generator._generate_sync("prompt", "16:9", image_size)
    return client.models.generate_content.call_args.kwargs


class TestGeminiCall:
    def test_sends_configured_model_and_config(self, mock_env_with_api_keys):
        from google.genai import types

        config = InternalConfig(gemini_model="gemini-model-under-test")
        kwargs = _gemini_call(GeminiImageGenerator(internal_config=config), "4K")
        assert kwargs["model"] == "gemini-model-under-test"
        assert kwargs["contents"] == "prompt"
        gen_config = kwargs["config"]
        assert isinstance(gen_config, types.GenerateContentConfig)
        assert gen_config.response_modalities == ["IMAGE"]
        assert isinstance(gen_config.image_config, types.ImageConfig)
        assert gen_config.image_config.aspect_ratio == "16:9"
        assert gen_config.image_config.image_size == "4K"

    def test_env_var_selects_model(self, mock_env_with_api_keys, monkeypatch):
        monkeypatch.setenv("VISUAL_EXPLAINER_GEMINI_MODEL", "gemini-model-from-env")
        kwargs = _gemini_call(GeminiImageGenerator(), None)
        assert kwargs["model"] == "gemini-model-from-env"

    def test_default_model_sent(self, mock_env_with_api_keys, monkeypatch):
        monkeypatch.delenv("VISUAL_EXPLAINER_GEMINI_MODEL", raising=False)
        kwargs = _gemini_call(GeminiImageGenerator(), None)
        assert kwargs["model"] == InternalConfig().gemini_model
