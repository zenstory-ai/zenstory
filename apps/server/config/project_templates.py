"""
Project templates configuration with i18n support.

Defines folder structures and file type mappings for different project types:
- novel: Long-form novel (5万字+)
- short: Short story (5000-20000字)
- screenplay: Short drama script

Supports all 9 canonical UI languages: zh, zh-TW, en, id, pt, es, ja, ko, vi.
"""

from collections.abc import Iterable
from typing import Any, cast

from core.i18n import canonical_language

# Project template definitions - Chinese (default)
PROJECT_TEMPLATES_ZH: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "长篇小说",
        "description": "适合 5 万字以上的连载小说",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "设定", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "角色", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "大纲", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "正文", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "设定": "lore",
            "角色": "character",
            "素材": "snippet",
            "大纲": "outline",
            "正文": "draft",
        },
        "default_project_name": "我的小说",
    },
    "short": {
        "name": "短篇小说",
        "description": "适合 5000-20000 字的独立短篇",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "人物", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "构思", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "正文", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "人物": "character",
            "构思": "outline",
            "素材": "snippet",
            "正文": "draft",
        },
        "default_project_name": "我的短篇",
    },
    "screenplay": {
        "name": "短剧剧本",
        "description": "适合短视频剧本、微短剧创作",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "角色", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "设定", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "分集大纲", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "剧本", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "角色": "character",
            "设定": "lore",
            "素材": "snippet",
            "分集大纲": "outline",
            "剧本": "script",
        },
        "default_project_name": "我的短剧",
    },
}

# Project template definitions - English
PROJECT_TEMPLATES_EN: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "Novel",
        "description": "Suitable for serialized novels over 50k words",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "Worldbuilding", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "Characters", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materials", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Outlines", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "Drafts", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Worldbuilding": "lore",
            "World Building": "lore",
            "Characters": "character",
            "Materials": "snippet",
            "Outlines": "outline",
            "Drafts": "draft",
        },
        "default_project_name": "My Novel",
    },
    "short": {
        "name": "Short Story",
        "description": "Suitable for standalone short stories of 5k-20k words",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "Characters", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "Concept", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materials", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "Drafts", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "Characters": "character",
            "Concept": "outline",
            "Materials": "snippet",
            "Drafts": "draft",
        },
        "default_project_name": "My Short Story",
    },
    "screenplay": {
        "name": "Short Drama Script",
        "description": "Suitable for short video scripts and mini-dramas",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "Characters", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "Worldbuilding", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materials", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Episode Outlines", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "Scripts", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Characters": "character",
            "Worldbuilding": "lore",
            "World Building": "lore",
            "Materials": "snippet",
            "Episode Outlines": "outline",
            "Scripts": "script",
        },
        "default_project_name": "My Drama",
    },
}

# Project template definitions - Traditional Chinese
PROJECT_TEMPLATES_ZH_TW: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "長篇小說",
        "description": "適合 5 萬字以上的連載小說",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "設定", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "角色", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "大綱", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "正文", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "設定": "lore",
            "角色": "character",
            "素材": "snippet",
            "大綱": "outline",
            "正文": "draft",
        },
        "default_project_name": "我的小說",
    },
    "short": {
        "name": "短篇小說",
        "description": "適合 5000-20000 字的獨立短篇",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "人物", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "構思", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "正文", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "人物": "character",
            "構思": "outline",
            "素材": "snippet",
            "正文": "draft",
        },
        "default_project_name": "我的短篇",
    },
    "screenplay": {
        "name": "短劇劇本",
        "description": "適合短影音劇本、微短劇創作",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "角色", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "設定", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "素材", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "分集大綱", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "劇本", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "角色": "character",
            "設定": "lore",
            "素材": "snippet",
            "分集大綱": "outline",
            "劇本": "script",
        },
        "default_project_name": "我的短劇",
    },
}

# Project template definitions - Indonesian
PROJECT_TEMPLATES_ID: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "Novel",
        "description": "Cocok untuk novel berseri di atas 50 ribu kata",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "Dunia Cerita", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "Karakter", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Referensi", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Kerangka", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "Naskah", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Dunia Cerita": "lore",
            "Karakter": "character",
            "Referensi": "snippet",
            "Bahan": "snippet",
            "Kerangka": "outline",
            "Naskah": "draft",
        },
        "default_project_name": "Novel Baru",
    },
    "short": {
        "name": "Cerita Pendek",
        "description": "Cocok untuk cerita pendek mandiri sepanjang 5–20 ribu kata",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "Karakter", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "Konsep", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Referensi", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "Naskah", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "Karakter": "character",
            "Konsep": "outline",
            "Referensi": "snippet",
            "Bahan": "snippet",
            "Naskah": "draft",
        },
        "default_project_name": "Cerpen Baru",
    },
    "screenplay": {
        "name": "Naskah Drama Pendek",
        "description": "Cocok untuk naskah video pendek dan drama mini",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "Karakter", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "Dunia Cerita", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Referensi", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Kerangka Episode", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "Skrip", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Karakter": "character",
            "Dunia Cerita": "lore",
            "Referensi": "snippet",
            "Bahan": "snippet",
            "Kerangka Episode": "outline",
            "Skrip": "script",
        },
        "default_project_name": "Drama Pendek Baru",
    },
}

# Project template definitions - Brazilian Portuguese
PROJECT_TEMPLATES_PT: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "Romance",
        "description": "Ideal para romances seriados com mais de 50 mil palavras",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "Construção de mundo", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "Personagens", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiais", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Esboços", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "Manuscritos", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Construção de mundo": "lore",
            "Personagens": "character",
            "Materiais": "snippet",
            "Esboços": "outline",
            "Manuscritos": "draft",
        },
        "default_project_name": "Novo romance",
    },
    "short": {
        "name": "Conto",
        "description": "Ideal para contos independentes de 5 a 20 mil palavras",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "Personagens", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "Conceito", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiais", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "Manuscritos", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "Personagens": "character",
            "Conceito": "outline",
            "Materiais": "snippet",
            "Manuscritos": "draft",
        },
        "default_project_name": "Novo conto",
    },
    "screenplay": {
        "name": "Roteiro de drama curto",
        "description": "Ideal para roteiros de vídeos curtos e minisséries",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "Personagens", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "Construção de mundo", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiais", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Esboços de episódios", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "Roteiros", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Personagens": "character",
            "Construção de mundo": "lore",
            "Materiais": "snippet",
            "Esboços de episódios": "outline",
            "Roteiros": "script",
        },
        "default_project_name": "Novo drama curto",
    },
}

# Project template definitions - Spanish (neutral LatAm)
PROJECT_TEMPLATES_ES: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "Novela",
        "description": "Ideal para novelas por entregas de más de 50 mil palabras",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "Construcción de mundo", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "Personajes", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiales", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Esquemas", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "Manuscritos", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Construcción de mundo": "lore",
            "Personajes": "character",
            "Materiales": "snippet",
            "Esquemas": "outline",
            "Manuscritos": "draft",
        },
        "default_project_name": "Nueva novela",
    },
    "short": {
        "name": "Relato corto",
        "description": "Ideal para relatos independientes de 5 a 20 mil palabras",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "Personajes", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "Concepto", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiales", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "Manuscritos", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "Personajes": "character",
            "Concepto": "outline",
            "Materiales": "snippet",
            "Manuscritos": "draft",
        },
        "default_project_name": "Nuevo relato corto",
    },
    "screenplay": {
        "name": "Guion de serie corta",
        "description": "Ideal para guiones de videos cortos y miniseries",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "Personajes", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "Construcción de mundo", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Materiales", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Esquemas de episodios", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "Guiones", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Personajes": "character",
            "Construcción de mundo": "lore",
            "Materiales": "snippet",
            "Esquemas de episodios": "outline",
            "Guiones": "script",
        },
        "default_project_name": "Nueva serie corta",
    },
}

# Project template definitions - Japanese
PROJECT_TEMPLATES_JA: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "長編小説",
        "description": "5万字以上の連載小説に適しています",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "世界観設定", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "キャラクター", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "資料", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "アウトライン", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "下書き", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "世界観設定": "lore",
            "キャラクター": "character",
            "資料": "snippet",
            "アウトライン": "outline",
            "下書き": "draft",
        },
        "default_project_name": "無題の小説",
    },
    "short": {
        "name": "短編小説",
        "description": "5,000〜20,000字の読み切り短編に適しています",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "キャラクター", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "構想", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "資料", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "下書き", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "キャラクター": "character",
            "構想": "outline",
            "資料": "snippet",
            "下書き": "draft",
        },
        "default_project_name": "無題の短編",
    },
    "screenplay": {
        "name": "ショートドラマ脚本",
        "description": "ショート動画や縦型ドラマの脚本制作に適しています",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "キャラクター", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "世界観設定", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "資料", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "各話構成", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "脚本", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "キャラクター": "character",
            "世界観設定": "lore",
            "資料": "snippet",
            "各話構成": "outline",
            "脚本": "script",
        },
        "default_project_name": "無題のショートドラマ",
    },
}

# Project template definitions - Korean
PROJECT_TEMPLATES_KO: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "장편 소설",
        "description": "5만 자 이상의 연재 소설 집필에 잘 맞아요",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "세계관", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "등장인물", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "자료", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "개요", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "초고", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "세계관": "lore",
            "등장인물": "character",
            "자료": "snippet",
            "개요": "outline",
            "초고": "draft",
        },
        "default_project_name": "새 장편 소설",
    },
    "short": {
        "name": "단편 소설",
        "description": "5,000~20,000자 분량의 단편 소설에 잘 맞아요",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "등장인물", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "구상", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "자료", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "초고", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "등장인물": "character",
            "구상": "outline",
            "자료": "snippet",
            "초고": "draft",
        },
        "default_project_name": "새 단편 소설",
    },
    "screenplay": {
        "name": "숏드라마 대본",
        "description": "숏폼 영상과 미니 드라마 대본 집필에 잘 맞아요",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "등장인물", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "세계관", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "자료", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "회차별 개요", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "대본", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "등장인물": "character",
            "세계관": "lore",
            "자료": "snippet",
            "회차별 개요": "outline",
            "대본": "script",
        },
        "default_project_name": "새 숏드라마",
    },
}

# Project template definitions - Vietnamese
PROJECT_TEMPLATES_VI: dict[str, dict[str, Any]] = {
    "novel": {
        "name": "Tiểu thuyết",
        "description": "Phù hợp cho tiểu thuyết dài kỳ trên 50 nghìn từ",
        "icon": "book",
        "folders": [
            {"id": "lore-folder", "title": "Thiết lập thế giới", "file_type": "folder", "order": 0},
            {"id": "character-folder", "title": "Nhân vật", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Tư liệu", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Dàn ý", "file_type": "folder", "order": 3},
            {"id": "draft-folder", "title": "Bản thảo", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Thiết lập thế giới": "lore",
            "Nhân vật": "character",
            "Tư liệu": "snippet",
            "Dàn ý": "outline",
            "Bản thảo": "draft",
        },
        "default_project_name": "Tiểu thuyết mới",
    },
    "short": {
        "name": "Truyện ngắn",
        "description": "Phù hợp cho truyện ngắn độc lập từ 5 đến 20 nghìn từ",
        "icon": "file-text",
        "folders": [
            {"id": "character-folder", "title": "Nhân vật", "file_type": "folder", "order": 0},
            {"id": "outline-folder", "title": "Ý tưởng", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Tư liệu", "file_type": "folder", "order": 2},
            {"id": "draft-folder", "title": "Bản thảo", "file_type": "folder", "order": 3},
        ],
        "file_type_mapping": {
            "Nhân vật": "character",
            "Ý tưởng": "outline",
            "Tư liệu": "snippet",
            "Bản thảo": "draft",
        },
        "default_project_name": "Truyện ngắn mới",
    },
    "screenplay": {
        "name": "Kịch bản phim ngắn",
        "description": "Phù hợp cho kịch bản video ngắn và phim ngắn nhiều tập",
        "icon": "clapperboard",
        "folders": [
            {"id": "character-folder", "title": "Nhân vật", "file_type": "folder", "order": 0},
            {"id": "lore-folder", "title": "Thiết lập thế giới", "file_type": "folder", "order": 1},
            {"id": "material-folder", "title": "Tư liệu", "file_type": "folder", "order": 2},
            {"id": "outline-folder", "title": "Dàn ý từng tập", "file_type": "folder", "order": 3},
            {"id": "script-folder", "title": "Kịch bản", "file_type": "folder", "order": 4},
        ],
        "file_type_mapping": {
            "Nhân vật": "character",
            "Thiết lập thế giới": "lore",
            "Tư liệu": "snippet",
            "Dàn ý từng tập": "outline",
            "Kịch bản": "script",
        },
        "default_project_name": "Phim ngắn mới",
    },
}

# All language templates
PROJECT_TEMPLATES_BY_LANG: dict[str, dict[str, dict[str, Any]]] = {
    "zh": PROJECT_TEMPLATES_ZH,
    "zh-TW": PROJECT_TEMPLATES_ZH_TW,
    "en": PROJECT_TEMPLATES_EN,
    "id": PROJECT_TEMPLATES_ID,
    "pt": PROJECT_TEMPLATES_PT,
    "es": PROJECT_TEMPLATES_ES,
    "ja": PROJECT_TEMPLATES_JA,
    "ko": PROJECT_TEMPLATES_KO,
    "vi": PROJECT_TEMPLATES_VI,
}

# Default templates (Chinese)
PROJECT_TEMPLATES = PROJECT_TEMPLATES_ZH


def _resolve_templates_for_lang(lang: str | None) -> dict[str, dict[str, Any]]:
    """Return matching templates across all 9 locales, falling back to zh when empty and en for unsupported locales."""
    if not lang or not lang.strip():
        return PROJECT_TEMPLATES_ZH
    resolved = canonical_language(lang)
    if resolved is not None and resolved in PROJECT_TEMPLATES_BY_LANG:
        return PROJECT_TEMPLATES_BY_LANG[resolved]
    return PROJECT_TEMPLATES_EN


def get_template_by_type(project_type: str, lang: str = "zh") -> dict[str, Any]:
    """
    Get template configuration for a project type.

    Args:
        project_type: Type of project (novel, short, screenplay)
        lang: Language code (defaults to 'zh'; non-Chinese locales use English templates)

    Returns:
        Template configuration dict, defaults to novel if type not found
    """
    templates = _resolve_templates_for_lang(lang)
    return templates.get(project_type, templates["novel"])


def get_folders_for_type(project_type: str, lang: str = "zh") -> list[dict[str, Any]]:
    """
    Get folder configurations for a project type.

    Args:
        project_type: Type of project
        lang: Language code (zh, en), defaults to 'zh'

    Returns:
        List of folder configuration dicts
    """
    template = get_template_by_type(project_type, lang)
    return cast("list[dict[str, Any]]", template.get("folders", []))


def get_file_type_mapping(project_type: str, lang: str = "zh") -> dict[str, str]:
    """
    Get file type mapping for a project type.

    Maps folder titles to file types for that folder.

    Args:
        project_type: Type of project
        lang: Language code (zh, en), defaults to 'zh'

    Returns:
        Dict mapping folder title to file type
    """
    template = get_template_by_type(project_type, lang)
    return cast("dict[str, str]", template.get("file_type_mapping", {}))


def get_default_project_name(project_type: str, lang: str = "zh") -> str:
    """
    Get default project name for a project type.

    Args:
        project_type: Type of project
        lang: Language code (zh, en), defaults to 'zh'

    Returns:
        Default project name string
    """
    template = get_template_by_type(project_type, lang)
    return cast("str", template.get("default_project_name", "我的项目"))


def get_project_templates(lang: str | None = None) -> dict[str, dict[str, Any]]:
    """
    Get all available project templates in a specific language.

    Args:
        lang: Language code, returns default templates if None

    Returns:
        Dict of project type -> template configuration
    """
    if lang:
        return _resolve_templates_for_lang(lang)
    return PROJECT_TEMPLATES


_LEGACY_ROOT_FOLDER_MARKERS_BY_LANG: dict[str, set[str]] = {
    "en": {"Scenes", "World Building"},
    "id": {"Bahan"},
}


def detect_project_language_from_folders(
    folder_titles: Iterable[str],
    *,
    project_type: str | None = None,
    fallback_lang: str | None = None,
) -> str | None:
    """Infer a project's canonical UI locale from existing root folder titles across all 9 locales.

    Prefers locale-unique folder titles (e.g. "設定"/"大綱" over shared "角色" for zh-TW,
    or "Personajes" over shared "Manuscritos" for es). Ties break toward ``fallback_lang``
    when present among the highest-scoring locales. Returns ``None`` when no root folder
    title matches any known template.
    """
    cleaned_titles = {t.strip() for t in folder_titles if isinstance(t, str) and t.strip()}
    if not cleaned_titles:
        return None

    types_to_check = (
        (project_type,)
        if project_type and project_type in PROJECT_TEMPLATES_ZH
        else tuple(PROJECT_TEMPLATES_ZH.keys())
    )

    def _build_title_sets(types: tuple[str, ...]) -> dict[str, set[str]]:
        sets: dict[str, set[str]] = {}
        for lang, templates in PROJECT_TEMPLATES_BY_LANG.items():
            titles: set[str] = set(_LEGACY_ROOT_FOLDER_MARKERS_BY_LANG.get(lang, ()))
            for ptype in types:
                tpl = templates.get(ptype)
                if not tpl:
                    continue
                for folder in tpl.get("folders", ()):
                    ft = folder.get("title")
                    if isinstance(ft, str) and ft.strip():
                        titles.add(ft.strip())
                for mapped_title in tpl.get("file_type_mapping", {}):
                    if isinstance(mapped_title, str) and mapped_title.strip():
                        titles.add(mapped_title.strip())
            sets[lang] = titles
        return sets

    title_sets = _build_title_sets(types_to_check)
    # If project-type-specific titles had zero matches (e.g. a legacy screenplay with novel folders),
    # widen to all project types before giving up.
    if not any(cleaned_titles & titles for titles in title_sets.values()) and len(types_to_check) == 1:
        title_sets = _build_title_sets(tuple(PROJECT_TEMPLATES_ZH.keys()))

    title_lang_counts: dict[str, int] = {}
    for titles in title_sets.values():
        for title in titles:
            title_lang_counts[title] = title_lang_counts.get(title, 0) + 1

    best_score: tuple[int, int] = (0, 0)
    best_langs: list[str] = []
    for lang, titles in title_sets.items():
        matched = cleaned_titles & titles
        if not matched:
            continue
        unique_hits = sum(1 for title in matched if title_lang_counts.get(title, 0) == 1)
        score = (unique_hits, len(matched))
        if score > best_score:
            best_score = score
            best_langs = [lang]
        elif score == best_score:
            best_langs.append(lang)

    if not best_langs:
        return None
    if len(best_langs) == 1:
        return best_langs[0]

    resolved_fallback = canonical_language(fallback_lang) if fallback_lang else None
    if resolved_fallback in best_langs:
        return resolved_fallback
    return best_langs[0]


def get_template_folder_title(
    folder_id: str,
    *,
    project_type: str | None = None,
    lang: str = "zh",
) -> str:
    """Return the localized folder title for a canonical template folder suffix (e.g. ``material-folder``)."""
    effective_type = project_type if project_type in PROJECT_TEMPLATES_ZH else "novel"
    for cfg in get_folders_for_type(effective_type, lang):
        if cfg.get("id") == folder_id and isinstance(cfg.get("title"), str):
            return cfg["title"]
    for cfg in get_folders_for_type("novel", lang):
        if cfg.get("id") == folder_id and isinstance(cfg.get("title"), str):
            return cfg["title"]
    return "folder"
