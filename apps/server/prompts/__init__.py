"""Material-ingestion Jinja2 prompt templates and loader API."""

from .prompt_loader import (
    PromptLoader as PromptLoader,
)
from .prompt_loader import (
    __all__ as __all__,
)
from .prompt_loader import (
    create_chapter_summary_prompt as create_chapter_summary_prompt,
)
from .prompt_loader import (
    create_character_consolidation_prompt as create_character_consolidation_prompt,
)
from .prompt_loader import (
    create_character_mention_prompt as create_character_mention_prompt,
)
from .prompt_loader import (
    create_cross_chunk_merge_judgment_prompt as create_cross_chunk_merge_judgment_prompt,
)
from .prompt_loader import (
    create_intelligent_chunking_prompt as create_intelligent_chunking_prompt,
)
from .prompt_loader import (
    create_meta_extraction_prompt as create_meta_extraction_prompt,
)
from .prompt_loader import (
    create_novel_classification_prompt as create_novel_classification_prompt,
)
from .prompt_loader import (
    create_novel_synopsis_prompt as create_novel_synopsis_prompt,
)
from .prompt_loader import (
    create_orphan_assignment_prompt as create_orphan_assignment_prompt,
)
from .prompt_loader import (
    create_plot_aggregation_prompt as create_plot_aggregation_prompt,
)
from .prompt_loader import (
    create_plot_extraction_prompt as create_plot_extraction_prompt,
)
from .prompt_loader import (
    create_relationship_extraction_prompt as create_relationship_extraction_prompt,
)
from .prompt_loader import (
    create_short_novel_core_prompt as create_short_novel_core_prompt,
)
from .prompt_loader import (
    create_short_novel_structure_prompt as create_short_novel_structure_prompt,
)
from .prompt_loader import (
    create_story_framework_identification_prompt as create_story_framework_identification_prompt,
)
from .prompt_loader import (
    create_storyline_extraction_prompt as create_storyline_extraction_prompt,
)
from .prompt_loader import (
    format_character_consolidation_user_message as format_character_consolidation_user_message,
)
from .prompt_loader import (
    format_cross_chunk_merge_user_message as format_cross_chunk_merge_user_message,
)
from .prompt_loader import (
    get_prompt as get_prompt,
)
