"""Tests that ``claude_timeout_seconds`` reaches every Anthropic client.

The configured value is always read back from the config object; no test
hardcodes a timeout default.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import anthropic
import httpx2
import pytest

from visual_explainer.api_setup import validate_anthropic_key
from visual_explainer.claude_reply import CLAUDE_MAX_TOKENS
from visual_explainer.concept_analyzer import call_claude_for_analysis
from visual_explainer.config import InternalConfig
from visual_explainer.image_evaluator import ImageEvaluationError, ImageEvaluator
from visual_explainer.prompt_generator import PromptGenerationError, PromptGenerator


def _timeout_error() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com"))


class TestConfigDefaultAndEnv:
    def test_default_inside_bounds_and_covers_sdk_estimate(self):
        config = InternalConfig()
        assert 10.0 <= config.claude_timeout_seconds <= 300.0
        # The SDK's own estimate for a non-streaming reply is 60 min x max_tokens /
        # 128000; the default must exceed it for the max_tokens the tool sends.
        assert config.claude_timeout_seconds > 3600 * CLAUDE_MAX_TOKENS / 128_000

    def test_env_var_overrides_default(self, monkeypatch):
        monkeypatch.setenv("VISUAL_EXPLAINER_CLAUDE_TIMEOUT", "30")
        assert InternalConfig.from_env().claude_timeout_seconds == 30.0

    def test_env_unset_matches_field_default(self, monkeypatch):
        monkeypatch.delenv("VISUAL_EXPLAINER_CLAUDE_TIMEOUT", raising=False)
        assert (
            InternalConfig.from_env().claude_timeout_seconds
            == InternalConfig().claude_timeout_seconds
        )


class TestClientsReceiveTimeout:
    def test_timeout_error_is_connection_error_subclass(self):
        assert issubclass(anthropic.APITimeoutError, anthropic.APIError)
        assert issubclass(anthropic.APITimeoutError, anthropic.APIConnectionError)

    def test_prompt_generator(self):
        config = InternalConfig(claude_timeout_seconds=42.0)
        with patch("visual_explainer.prompt_generator.anthropic.Anthropic") as mock:
            PromptGenerator(api_key="k", internal_config=config)
        assert mock.call_args.kwargs["timeout"] == config.claude_timeout_seconds

    def test_image_evaluator(self):
        config = InternalConfig(claude_timeout_seconds=43.0)
        with patch("visual_explainer.image_evaluator.anthropic.Anthropic") as mock:
            ImageEvaluator(api_key="k", internal_config=config)
        assert mock.call_args.kwargs["timeout"] == config.claude_timeout_seconds

    def test_prompt_generator_from_env(self, monkeypatch):
        monkeypatch.setenv("VISUAL_EXPLAINER_CLAUDE_TIMEOUT", "30")
        with patch("visual_explainer.prompt_generator.anthropic.Anthropic") as mock:
            gen = PromptGenerator(api_key="k")
        assert mock.call_args.kwargs["timeout"] == gen.internal_config.claude_timeout_seconds
        assert gen.internal_config.claude_timeout_seconds == 30.0

    @pytest.mark.asyncio
    async def test_concept_analyzer(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        config = InternalConfig(claude_timeout_seconds=44.0)
        response = MagicMock()
        response.content = [MagicMock(type="text", text=json.dumps({"title": "t"}))]
        with patch("visual_explainer.concept_analyzer.anthropic.Anthropic") as mock:
            mock.return_value.messages.create.return_value = response
            await call_claude_for_analysis("content", config)
        assert mock.call_args.kwargs["timeout"] == config.claude_timeout_seconds

    def test_validate_key_uses_configured_timeout(self, monkeypatch):
        monkeypatch.setenv("VISUAL_EXPLAINER_CLAUDE_TIMEOUT", "30")
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as mock:
            validate_anthropic_key("sk-ant-test")
        assert mock.call_args.kwargs["timeout"] == InternalConfig.from_env().claude_timeout_seconds

    def test_validate_key_explicit_timeout(self):
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as mock:
            validate_anthropic_key("sk-ant-test", timeout=12.5)
        assert mock.call_args.kwargs["timeout"] == 12.5


class TestTimeoutErrorPath:
    def test_prompt_generator_reports_timeout(self, sample_concept_analysis, sample_style_config):
        with patch("visual_explainer.prompt_generator.anthropic.Anthropic") as mock:
            mock.return_value.messages.create.side_effect = _timeout_error()
            gen = PromptGenerator(api_key="k")
        with pytest.raises(PromptGenerationError, match="timed out"):
            gen.generate_prompts(sample_concept_analysis, sample_style_config)

    def test_image_evaluator_reports_timeout(self, sample_image_bytes):
        with patch("visual_explainer.image_evaluator.anthropic.Anthropic") as mock:
            mock.return_value.messages.create.side_effect = _timeout_error()
            ev = ImageEvaluator(api_key="k")
        with pytest.raises(ImageEvaluationError, match="timed out"):
            ev.evaluate_image(
                image_bytes=sample_image_bytes, intent="x", criteria=["c"], context={}
            )

    @pytest.mark.asyncio
    async def test_concept_analyzer_propagates_api_error(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        with patch("visual_explainer.concept_analyzer.anthropic.Anthropic") as mock:
            mock.return_value.messages.create.side_effect = _timeout_error()
            with pytest.raises(anthropic.APIError):
                await call_claude_for_analysis("content", InternalConfig())

    def test_validate_key_reports_timeout_not_connect(self):
        with patch("visual_explainer.api_setup.anthropic.Anthropic") as mock:
            mock.return_value.messages.create.side_effect = _timeout_error()
            valid, error = validate_anthropic_key("sk-ant-test")
        assert not valid
        assert error is not None and "timed out" in error
