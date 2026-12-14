"""Provider adapters for the multimodal client.

The client speaks OpenAI-compatible ``/chat/completions`` with content parts:
``image_url`` for images, ``video_url`` for videos, ``input_audio`` for audio.
Every request carries ``Authorization: Bearer``, which gateways and most
providers (DeepSeek, OpenAI, OpenRouter...) require. MiMo's own hosts also get
its ``api-key`` header and ``max_completion_tokens``; elsewhere the standard
``max_tokens`` is sent.
"""

from __future__ import annotations

import json
import re
import time

import httpx

from taletoon import usage
from taletoon.multimodal.client import MultimodalError
from taletoon.multimodal.schemas import MultimodalAnalysisResult, MultimodalContentInput
from taletoon.provider_errors import classify_http, tag


def _http_error(response: httpx.Response) -> str:
    message = f"Multimodal provider returned {response.status_code}: {response.text[:500]}"
    return tag(message, "multimodal", classify_http(response.status_code, response.text))


class MimoMultimodalClient:
    """OpenAI-compatible MiMo multimodal adapter.

    Real calls never fall back to fixtures. Any provider/network/schema problem
    raises ``MultimodalError`` so the job persists a failed analysis row.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 120.0,
        retry_delay_scale: float = 1.0,
    ) -> None:
        self.retry_delay_scale = retry_delay_scale
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.http_client = http_client or httpx.Client(timeout=timeout_seconds)

    def analyze_content(self, inputs: MultimodalContentInput) -> MultimodalAnalysisResult:
        if not self.base_url:
            raise MultimodalError("Mimo multimodal base_url is not configured")
        if not self.api_key:
            raise MultimodalError("Mimo multimodal api_key is not configured")

        response = self._post_analysis(inputs, include_media=True)
        media_fallback_reason: str | None = None
        if response.status_code >= 400:
            if self._has_media(inputs) and self._is_media_download_error(response):
                media_fallback_reason = response.text[:500]
                response = self._post_analysis(
                    inputs,
                    include_media=False,
                    media_fallback_reason=media_fallback_reason,
                )
            else:
                raise MultimodalError(_http_error(response))

        if response.status_code >= 400:
            raise MultimodalError(_http_error(response))

        result_payload, raw = self._extract_result_payload_with_retry(
            response,
            inputs,
            include_media=media_fallback_reason is None,
            media_fallback_reason=media_fallback_reason,
        )
        if media_fallback_reason:
            self._mark_text_only_fallback(result_payload, media_fallback_reason)
        self._normalize_generation_assets(result_payload)
        result_payload.setdefault("raw_model_response", raw)
        try:
            return MultimodalAnalysisResult.model_validate(result_payload)
        except ValueError as exc:
            raise MultimodalError(f"Mimo response JSON failed schema validation: {exc}") from exc

    def _post_analysis(
        self,
        inputs: MultimodalContentInput,
        *,
        include_media: bool,
        media_fallback_reason: str | None = None,
        json_retry_reason: str | None = None,
    ) -> httpx.Response:
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": ("你是多模态内容分析助手。请严格输出 JSON，不要输出 Markdown。"),
                },
                {
                    "role": "user",
                    "content": self._build_content_parts(
                        inputs,
                        include_media=include_media,
                        media_fallback_reason=media_fallback_reason,
                        json_retry_reason=json_retry_reason,
                    ),
                },
            ],
            "temperature": 0.2,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if self._is_mimo_host():
            payload["max_completion_tokens"] = 4096
            headers["api-key"] = self.api_key
        else:
            payload["max_tokens"] = 4096
        last_error: Exception | None = None
        for attempt in range(3):  # transient network drops are retried here, before the node fails
            try:
                response = self.http_client.post(self._chat_completions_url(), headers=headers, json=payload)
            except httpx.TransportError as exc:
                last_error = exc
                time.sleep(2 * (attempt + 1) * self.retry_delay_scale)
                continue
            except httpx.TimeoutException as exc:
                raise MultimodalError(tag(f"Multimodal request failed: {exc}", "multimodal", "timeout")) from exc
            except httpx.HTTPError as exc:
                raise MultimodalError(tag(f"Multimodal request failed: {exc}", "multimodal", "network")) from exc
            if response.status_code in {429, 502, 503, 504} and attempt < 2:
                time.sleep(2 * (attempt + 1) * self.retry_delay_scale)
                continue
            if response.status_code < 400:
                usage.record("multimodal", "reviews", 1)
            return response
        raise MultimodalError(
            tag(f"Multimodal request failed after 3 attempts: {last_error}", "multimodal", "network")
        ) from last_error

    def _is_mimo_host(self) -> bool:
        return "xiaomimimo.com" in self.base_url.lower()

    def _extract_result_payload_with_retry(
        self,
        response: httpx.Response,
        inputs: MultimodalContentInput,
        *,
        include_media: bool,
        media_fallback_reason: str | None,
    ) -> tuple[dict, dict]:
        try:
            return self._extract_result_payload(response)
        except MultimodalError as exc:
            if "not valid JSON" not in str(exc) and "content is empty" not in str(exc):
                raise

            retry_response = self._post_analysis(
                inputs,
                include_media=include_media,
                media_fallback_reason=media_fallback_reason,
                json_retry_reason=str(exc)[:500],
            )
            if retry_response.status_code >= 400:
                raise MultimodalError(
                    f"Multimodal provider returned {retry_response.status_code}: {retry_response.text[:500]}"
                ) from exc
            return self._extract_result_payload(retry_response)

    def _extract_result_payload(self, response: httpx.Response) -> tuple[dict, dict]:
        try:
            raw = response.json()
            content = raw["choices"][0]["message"].get("content") or raw["choices"][0]["message"].get(
                "reasoning_content",
                "",
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise MultimodalError("Mimo response did not match chat-completions shape") from exc

        result_payload = self._parse_json_object(content)
        return result_payload, raw

    def _chat_completions_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def _build_content_parts(
        self,
        inputs: MultimodalContentInput,
        *,
        include_media: bool = True,
        media_fallback_reason: str | None = None,
        json_retry_reason: str | None = None,
    ) -> list[dict]:
        parts: list[dict] = []
        if include_media and "image" in inputs.modalities and inputs.cover_url:
            parts.append({"type": "image_url", "image_url": {"url": inputs.cover_url}})
        if include_media and "video" in inputs.modalities and inputs.video_url:
            parts.append(
                {
                    "type": "video_url",
                    "video_url": {"url": inputs.video_url},
                    "fps": 2,
                    "media_resolution": "default",
                }
            )
        if include_media and "audio" in inputs.modalities and inputs.audio_url:
            parts.append({"type": "input_audio", "input_audio": {"data": inputs.audio_url}})

        parts.append(
            {
                "type": "text",
                "text": self._analysis_prompt(
                    inputs,
                    media_fallback_reason=media_fallback_reason,
                    json_retry_reason=json_retry_reason,
                ),
            }
        )
        return parts

    def _analysis_prompt(
        self,
        inputs: MultimodalContentInput,
        media_fallback_reason: str | None = None,
        json_retry_reason: str | None = None,
    ) -> str:
        if inputs.description.startswith("FAIRY_TALE_PANEL_REVIEW_V2:"):
            return (
                """审查童话漫画中的【一格】画面里的角色是否与角色设定图一致。
图片最上方是待审的这一格画面（原始分辨率）；下方每张设定图左上角都写着 REFERENCE: 角色ID（名字）。
对每个必需角色判断：
- identity_issues（身份错误，会判不通过）：只包括 脸型或年龄、性别、肤色、发色或发型长短、体型、主服装的颜色或款式（例如裙子从蓝绿变成红色、长袍变成短衣）、标志性配饰或道具完全缺失或换成别的东西、物种不同、根本不是这个角色。
- minor_differences（小差异，不会判不通过）：因为动作、姿势、视角、透视、运动、光线、阴影、遮挡、画面裁切造成的变化；布料褶皱、头纱或头巾的垂落方式和松紧、衣角飘动、花边细节、饰物大小位置的轻微变化、画风笔触差异。
拿不准时归入 minor_differences。角色被部分遮挡但能认出时 present=true。
严格输出 JSON，不要 Markdown：
{"cover_style":{},"video_structure":{},"audio_style":{},"shot_storyboard":{},"creative_patterns":{"character_review":{"panel_no":1,"characters":[{"character_id":"c1","present":true,"identity_issues":[],"minor_differences":[]}],"wrong_character_ids":[]}}}
wrong_character_ids 只填 forbidden_character_ids 中确实出现在画面里的角色。
"""
                + inputs.description
            )
        if inputs.description.startswith("FAIRY_TALE_CHARACTER_REVIEW_V1:"):
            return (
                """审查童话漫画页与角色参考图是否一致。输入是一张纵向拼接的联系表：最上方区域是待审漫画页，下方依次是角色参考图。
严格输出 JSON，不要 Markdown：
{"cover_style":{},"video_structure":{},"audio_style":{},"shot_storyboard":{},"creative_patterns":{"character_review":{"passed":true,"panels":[{"panel_no":1,"required_character_ids":[],"missing_character_ids":[],"wrong_character_ids":[],"identity_match":true,"reference_adherence":true,"reason":""}]}}}
规则：每个面板的 required_character_ids 必须出现；不得出现 forbidden_character_ids；人物脸部、发型、服装与参考图不一致时 identity_match=false；只要一格失败，passed=false。\n"""
                + inputs.description
            )
        if _is_cover_semantics_prompt(inputs.description):
            return _cover_semantics_prompt(
                inputs,
                media_fallback_reason=media_fallback_reason,
                json_retry_reason=json_retry_reason,
            )

        fallback_instruction = ""
        if media_fallback_reason:
            fallback_instruction = f"""

媒体访问状态：
- provider 无法下载媒体 URL，本次必须作为 text_only_fallback 处理。
- provider_error: {media_fallback_reason}
- 只能基于标题、描述、平台和账号上下文做低置信度分析。
- 必须在 cover_style、video_structure、audio_style 中标记 media_unavailable=true。
- video_structure.source 必须是 "text_only_fallback"。
- 不要编造任何具体画面、镜头、声音、BGM 或人物细节。
"""
        json_retry_instruction = ""
        if json_retry_reason:
            json_retry_instruction = f"""

JSON 修复要求：
- 上一次响应不是合法 JSON：{json_retry_reason}
- 本次只能输出一个完整、可被 json.loads 解析的 JSON object。
- 不要输出 Markdown 代码块、解释文字、尾随逗号、注释或省略号。
"""
        return f"""
请分析这条短视频/图文内容，并返回严格 JSON。不要使用 Markdown 代码块。

内容上下文：
- platform: {inputs.platform}
- creator_id: {inputs.creator_id}
- content_id: {inputs.content_id}
- title: {inputs.title}
- description: {inputs.description}
{fallback_instruction}
{json_retry_instruction}

需要输出的 JSON 顶层字段：
{{
  "cover_style": {{
    "composition": "...",
    "dominant_colors": ["..."],
    "text_density": "low|medium|high|unknown",
    "visual_hook": "...",
    "style_tags": ["..."]
  }},
  "video_structure": {{
    "opening_3s": "...",
    "segments": [{{"time": "0-3s", "role": "hook", "summary": "..."}}],
    "pace": "...",
    "retention_devices": ["..."]
  }},
  "audio_style": {{
    "bgm_mood": "...",
    "speech_ratio": null,
    "voice_style": "...",
    "tempo": "..."
  }},
  "shot_storyboard": {{
    "summary": "...",
    "shots": [
      {{
        "shot_no": 1,
        "time_range": "0-3s",
        "visual": "...",
        "camera": "...",
        "action": "...",
        "subtitle": "...",
        "purpose": "..."
      }}
    ]
  }},
  "creative_patterns": {{
    "replicable_template": "...",
    "new_account_advice": ["..."]
  }},
  "generation_assets": {{
    "shot_storyboard": [
      {{
        "shot_no": 1,
        "time_range": "0-3s",
        "visual_prompt": "...",
        "camera_prompt": "...",
        "action_prompt": "...",
        "subtitle": "...",
        "purpose": "..."
      }}
    ],
    "character_prompt": "原创出镜人/人物设定，不模仿任何具体真人。",
    "bgm_prompt": "...",
    "voice_prompt": "...",
    "cover_prompt": "...",
    "video_generation_prompt": "...",
    "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
    "adaptation_notes": ["..."]
  }}
}}

要求：
- 如果某种模态缺失，请用 unknown/null/空数组，不要编造。
- generation_assets 必须面向“改编复刻结构”，不要复制具体创作者的脸、声音、水印、房间、服装或完整镜头序列。
- negative_prompt 必须明确禁止复制具体真人、声音、水印、logo、房间、服装和完整镜头。
""".strip()

    def _parse_json_object(self, content: str) -> dict:
        text = content.strip()
        if not text:
            raise MultimodalError("Mimo response content is empty")

        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fenced:
            text = fenced.group(1)
        else:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                text = text[start : end + 1]

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise MultimodalError(f"Mimo response was not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise MultimodalError("Mimo response JSON root must be an object")
        return parsed

    def _has_media(self, inputs: MultimodalContentInput) -> bool:
        return bool(
            ("image" in inputs.modalities and inputs.cover_url)
            or ("video" in inputs.modalities and inputs.video_url)
            or ("audio" in inputs.modalities and inputs.audio_url)
        )

    def _is_media_download_error(self, response: httpx.Response) -> bool:
        body = response.text.lower()
        return (
            response.status_code == 400
            and "failed to download" in body
            and ("url" in body or "media" in body or "data" in body)
        )

    def _mark_text_only_fallback(self, payload: dict, reason: str) -> None:
        for field in ("cover_style", "video_structure", "audio_style"):
            if isinstance(payload.get(field), dict):
                payload[field]["media_unavailable"] = True

        if isinstance(payload.get("video_structure"), dict):
            payload["video_structure"]["source"] = "text_only_fallback"

        if isinstance(payload.get("creative_patterns"), dict):
            warnings = payload["creative_patterns"].setdefault("media_warnings", [])
            if isinstance(warnings, list):
                warnings.append("provider_failed_to_download_media_url")
            payload["creative_patterns"]["media_fallback_reason"] = reason

    def _normalize_generation_assets(self, payload: dict) -> None:
        assets = payload.get("generation_assets")
        if not isinstance(assets, dict):
            return

        for field in (
            "character_prompt",
            "bgm_prompt",
            "voice_prompt",
            "cover_prompt",
            "video_generation_prompt",
        ):
            if assets.get(field) is None:
                assets[field] = ""


def _is_cover_semantics_prompt(description: str) -> bool:
    return "cover_style 中必须包含 cover_archetype" in description and "production_assets" in description


def _cover_semantics_prompt(
    inputs: MultimodalContentInput,
    *,
    media_fallback_reason: str | None,
    json_retry_reason: str | None,
) -> str:
    fallback_instruction = ""
    if media_fallback_reason:
        fallback_instruction = f"""

媒体访问状态：
- provider 无法下载封面 URL，本次必须标记 media_unavailable=true。
- provider_error: {media_fallback_reason}
- 不要编造具体画面细节；如果无法直接看图，请返回 media_unavailable。
"""
    json_retry_instruction = ""
    if json_retry_reason:
        json_retry_instruction = f"""

JSON 修复要求：
- 上一次响应不是合法 JSON：{json_retry_reason}
- 本次只能输出一个完整、可被 json.loads 解析的 JSON object。
- 不要输出 Markdown 代码块、解释文字、尾随逗号、注释或省略号。
"""
    return f"""
{inputs.description}

调用上下文：
- platform: {inputs.platform}
- creator_id: {inputs.creator_id}
- content_id: {inputs.content_id}
- title: {inputs.title}
{fallback_instruction}
{json_retry_instruction}
""".strip()
