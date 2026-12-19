"""
解析任务模块
"""

from .novel_classification_tasks import (
    SHORT_DIRECT_MAX_CHARACTERS,
    classify_novel_format_task,
    should_use_short_direct_pipeline,
)
from .plot_tasks import (
    extract_chapter_plots_task,
    save_plots_task,
)

__all__ = [
    "SHORT_DIRECT_MAX_CHARACTERS",
    "classify_novel_format_task",
    "extract_chapter_plots_task",
    "save_plots_task",
    "should_use_short_direct_pipeline",
]
