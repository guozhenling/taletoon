"""Video composition for fairy-tale deliveries.

Split into ``video_render`` (ffmpeg segments), ``video_timeline`` (timelines and
subtitles) and ``video_packaging`` (the production nodes). This module re-exports
their names so existing imports and test patches keep working: callers import the
node functions from here at call time, so a patch here applies.
"""

from __future__ import annotations

from taletoon.picturebook.video_packaging import (  # noqa: F401  (re-exported)
    compose_fairy_tale_packaging_video_node,
    compose_fairy_tale_video_node,
)
from taletoon.picturebook.video_render import (  # noqa: F401  (re-exported)
    _FAIRY_TALE_SUBTITLE_FONT,
    _FAIRY_TALE_SUBTITLE_FONT_PATHS,
    _FAIRY_TALE_SUBTITLE_FONT_SIZE,
    _FAIRY_TALE_SUBTITLE_LINE_GAP,
    _FAIRY_TALE_SUBTITLE_MARGIN_V,
    _FAIRY_TALE_SUBTITLE_MAX_WIDTH,
    _FAIRY_TALE_SUBTITLE_OUTLINE,
    _FAIRY_TALE_SUBTITLE_SHADOW,
    _FAIRY_TALE_SUBTITLE_STYLE_NAME,
    _PAGE_TURN_MIN_VISIBLE_HOLD_MS,
    SEGMENT_ENCODING,
    SEGMENT_RENDERER_VERSION,
    FfmpegRunner,
    PageTurnComposeSummary,
    PicturebookVideoError,
    SegmentRenderError,
    _decode_process_output,
    _page_turn_ffmpeg_command,
    _page_turn_filter_graph,
    _page_turn_segment_manifest,
    _page_turn_sound_filters,
    _page_turn_video_filters,
    _plan_page_turn_transitions,
    _render_channel_intro_segment,
    _run_ffmpeg,
    _segment_encoding_hash,
    _segment_signature,
    _srt_time,
    build_segment_manifest,
    compose_page_turn_video,
    concat_video_segments,
    render_video_segment,
    segment_ffmpeg_command,
    validate_segment_encoding,
    validate_segment_manifest,
)
from taletoon.picturebook.video_timeline import (  # noqa: F401  (re-exported)
    _SRT_RANGE,
    _ass_escape,
    _ass_time,
    _build_variant_srt,
    _coerce_variant_snapshot,
    _english_only_srt,
    _fairy_tale_burned_caption,
    _fairy_tale_subtitle_font,
    _format_srt_ms,
    _packaging_source_paths,
    _renumber_srt,
    _require_variant,
    _shift_srt,
    _srt_end_ms,
    _strip_srt_prefix,
    _variant_timeline,
    _wrap_fairy_tale_subtitle,
    build_fairy_tale_burned_subtitle_ass,
    build_fairy_tale_packaging_subtitle_node,
    build_fairy_tale_subtitle_timeline_node,
    burn_fairy_tale_subtitles,
    merge_persisted_fairy_tale_timeline,
    render_fairy_tale_subtitle_layer,
    write_fairy_tale_srt_subtitle_layers,
    write_fairy_tale_subtitle_layers,
)
