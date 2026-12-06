"""One-click plain-text export for extracted material breakdown results."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select as sa_select
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from models.material_models import (
    Chapter,
    Character,
    CharacterRelationship,
    GoldenFinger,
    Novel,
    Plot,
    Story,
    StoryLine,
    WorldView,
)
from services.material.stories_service import story_in_novel

_UNSAFE_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# Enum value -> localized labels across all 9 canonical locales.
# Mirrors apps/web/public/locales/*/materials.json ("enums").
ENUM_LABELS: dict[str, dict[str, dict[str, str]]] = {
    "plot_type": {
        "action": {
            "zh": "动作", "zh-TW": "動作", "en": "Action",
            "id": "Aksi", "pt": "Ação", "es": "Acción",
            "ja": "アクション", "ko": "액션", "vi": "Hành động",
        },
        "reveal": {
            "zh": "揭示", "zh-TW": "揭示", "en": "Reveal",
            "id": "Pengungkapan", "pt": "Revelação", "es": "Revelación",
            "ja": "真相解明", "ko": "진실 공개", "vi": "Tiết lộ",
        },
        "dialogue": {
            "zh": "对话", "zh-TW": "對話", "en": "Dialogue",
            "id": "Dialog", "pt": "Diálogo", "es": "Diálogo",
            "ja": "会話", "ko": "대화", "vi": "Đối thoại",
        },
        "setup": {
            "zh": "铺垫", "zh-TW": "鋪陳", "en": "Setup",
            "id": "Pengantar", "pt": "Preparação", "es": "Preparación",
            "ja": "伏線・導入", "ko": "복선", "vi": "Gieo phục bút",
        },
        "conflict": {
            "zh": "冲突", "zh-TW": "衝突", "en": "Conflict",
            "id": "Konflik", "pt": "Conflito", "es": "Conflicto",
            "ja": "対立", "ko": "갈등", "vi": "Xung đột",
        },
        "turning_point": {
            "zh": "转折", "zh-TW": "轉折", "en": "Turning point",
            "id": "Titik balik", "pt": "Ponto de virada", "es": "Punto de giro",
            "ja": "転機", "ko": "전환점", "vi": "Bước ngoặt",
        },
        "resolution": {
            "zh": "收束", "zh-TW": "收束", "en": "Resolution",
            "id": "Penyelesaian", "pt": "Resolução", "es": "Resolución",
            "ja": "収束", "ko": "해결", "vi": "Giải quyết",
        },
        "other": {
            "zh": "其他", "zh-TW": "其他", "en": "Other",
            "id": "Lainnya", "pt": "Outro", "es": "Otro",
            "ja": "その他", "ko": "기타", "vi": "Khác",
        },
    },
    "story_type": {
        "main": {
            "zh": "主线", "zh-TW": "主線", "en": "Main plot",
            "id": "Alur utama", "pt": "Trama principal", "es": "Trama principal",
            "ja": "メインプロット", "ko": "메인 플롯", "vi": "Tuyến chính",
        },
        "romance": {
            "zh": "感情线", "zh-TW": "感情線", "en": "Romance",
            "id": "Romansa", "pt": "Romântico", "es": "Romance",
            "ja": "恋愛", "ko": "로맨스", "vi": "Tình cảm",
        },
        "growth": {
            "zh": "成长线", "zh-TW": "成長線", "en": "Growth",
            "id": "Pertumbuhan", "pt": "Crescimento", "es": "Crecimiento",
            "ja": "成長", "ko": "성장", "vi": "Trưởng thành",
        },
        "revenge": {
            "zh": "复仇线", "zh-TW": "復仇線", "en": "Revenge",
            "id": "Balas dendam", "pt": "Vingança", "es": "Venganza",
            "ja": "復讐", "ko": "복수", "vi": "Báo thù",
        },
        "treasure": {
            "zh": "夺宝线", "zh-TW": "奪寶線", "en": "Treasure hunt",
            "id": "Berburu harta", "pt": "Caça ao tesouro", "es": "Búsqueda de tesoros",
            "ja": "宝探し", "ko": "보물 탐색", "vi": "Tầm bảo",
        },
        "conflict": {
            "zh": "冲突线", "zh-TW": "衝突線", "en": "Conflict",
            "id": "Konflik", "pt": "Conflito", "es": "Conflicto",
            "ja": "対立", "ko": "갈등", "vi": "Xung đột",
        },
        "mystery": {
            "zh": "悬疑线", "zh-TW": "懸疑線", "en": "Mystery",
            "id": "Misteri", "pt": "Mistério", "es": "Misterio",
            "ja": "ミステリー", "ko": "미스터리", "vi": "Bí ẩn",
        },
        "cultivation": {
            "zh": "修炼线", "zh-TW": "修煉線", "en": "Cultivation",
            "id": "Kultivasi", "pt": "Cultivo", "es": "Cultivo",
            "ja": "修行", "ko": "수련", "vi": "Tu luyện",
        },
        "daily": {
            "zh": "日常线", "zh-TW": "日常線", "en": "Daily life",
            "id": "Keseharian", "pt": "Cotidiano", "es": "Vida cotidiana",
            "ja": "日常", "ko": "일상", "vi": "Đời thường",
        },
        "crisis": {
            "zh": "危机线", "zh-TW": "危機線", "en": "Crisis",
            "id": "Krisis", "pt": "Crise", "es": "Crisis",
            "ja": "危機", "ko": "위기", "vi": "Khủng hoảng",
        },
        "battle": {
            "zh": "战斗线", "zh-TW": "戰鬥線", "en": "Battle",
            "id": "Pertarungan", "pt": "Batalha", "es": "Batalla",
            "ja": "戦闘", "ko": "전투", "vi": "Chiến đấu",
        },
        "exploration": {
            "zh": "探索线", "zh-TW": "探索線", "en": "Exploration",
            "id": "Eksplorasi", "pt": "Exploração", "es": "Exploración",
            "ja": "探索", "ko": "탐험", "vi": "Thám hiểm",
        },
        "other": {
            "zh": "其他", "zh-TW": "其他", "en": "Other",
            "id": "Lainnya", "pt": "Outro", "es": "Otro",
            "ja": "その他", "ko": "기타", "vi": "Khác",
        },
    },
    "relationship_type": {
        "family": {
            "zh": "亲人", "zh-TW": "親人", "en": "Family",
            "id": "Keluarga", "pt": "Família", "es": "Familia",
            "ja": "家族", "ko": "가족", "vi": "Gia đình",
        },
        "master_disciple": {
            "zh": "师徒", "zh-TW": "師徒", "en": "Mentor & disciple",
            "id": "Guru & murid", "pt": "Mestre e discípulo", "es": "Maestro y discípulo",
            "ja": "師弟", "ko": "사제", "vi": "Sư đồ",
        },
        "friend": {
            "zh": "朋友", "zh-TW": "朋友", "en": "Friends",
            "id": "Sahabat", "pt": "Amigos", "es": "Amigos",
            "ja": "友人", "ko": "친구", "vi": "Bạn bè",
        },
        "enemy": {
            "zh": "敌对", "zh-TW": "敵對", "en": "Enemies",
            "id": "Musuh", "pt": "Inimigos", "es": "Enemigos",
            "ja": "敵対", "ko": "적대", "vi": "Kẻ thù",
        },
        "lover": {
            "zh": "恋人", "zh-TW": "戀人", "en": "Lovers",
            "id": "Kekasih", "pt": "Amantes", "es": "Amantes",
            "ja": "恋人", "ko": "연인", "vi": "Người yêu",
        },
        "colleague": {
            "zh": "同事", "zh-TW": "同事", "en": "Colleagues",
            "id": "Rekan kerja", "pt": "Colegas", "es": "Colegas",
            "ja": "同僚", "ko": "동료", "vi": "Đồng nghiệp",
        },
        "superior_subordinate": {
            "zh": "上下级", "zh-TW": "上下級", "en": "Superior & subordinate",
            "id": "Atasan & bawahan", "pt": "Superior e subordinado", "es": "Superior y subordinado",
            "ja": "上司・部下", "ko": "상하 관계", "vi": "Cấp trên & cấp dưới",
        },
        "business": {
            "zh": "合作", "zh-TW": "合作", "en": "Business",
            "id": "Bisnis", "pt": "Negócios", "es": "Negocios",
            "ja": "ビジネス", "ko": "협력", "vi": "Làm ăn",
        },
        "mentor": {
            "zh": "师徒", "zh-TW": "師徒", "en": "Mentor & disciple",
            "id": "Guru & murid", "pt": "Mestre e discípulo", "es": "Maestro y discípulo",
            "ja": "師弟", "ko": "사제", "vi": "Sư đồ",
        },
        "ally": {
            "zh": "盟友", "zh-TW": "盟友", "en": "Allies",
            "id": "Sekutu", "pt": "Aliados", "es": "Aliados",
            "ja": "味方・同盟", "ko": "동맹", "vi": "Đồng minh",
        },
        "other": {
            "zh": "其他", "zh-TW": "其他", "en": "Other",
            "id": "Lainnya", "pt": "Outro", "es": "Otro",
            "ja": "その他", "ko": "기타", "vi": "Khác",
        },
    },
    "golden_finger_type": {
        "system": {
            "zh": "系统", "zh-TW": "系統", "en": "System",
            "id": "Sistem", "pt": "Sistema", "es": "Sistema",
            "ja": "システム", "ko": "시스템", "vi": "Hệ thống",
        },
        "space": {
            "zh": "随身空间", "zh-TW": "隨身空間", "en": "Pocket space",
            "id": "Ruang dimensi", "pt": "Espaço portátil", "es": "Espacio portátil",
            "ja": "異空間収納", "ko": "이공간", "vi": "Không gian tùy thân",
        },
        "rebirth": {
            "zh": "重生", "zh-TW": "重生", "en": "Rebirth",
            "id": "Kelahiran kembali", "pt": "Renascimento", "es": "Renacimiento",
            "ja": "転生・やり直し", "ko": "회귀", "vi": "Trọng sinh",
        },
        "transmigration": {
            "zh": "穿越", "zh-TW": "穿越", "en": "Transmigration",
            "id": "Transmigrasi", "pt": "Transmigração", "es": "Transmigración",
            "ja": "異世界転移", "ko": "빙의·차원이동", "vi": "Xuyên không",
        },
        "special_physique": {
            "zh": "特殊体质", "zh-TW": "特殊體質", "en": "Special physique",
            "id": "Tubuh istimewa", "pt": "Físico especial", "es": "Físico especial",
            "ja": "特殊体質", "ko": "특수 체질", "vi": "Thể chất đặc biệt",
        },
        "special_ability": {
            "zh": "特殊能力", "zh-TW": "特殊能力", "en": "Special ability",
            "id": "Kemampuan khusus", "pt": "Habilidade especial", "es": "Habilidad especial",
            "ja": "特殊能力", "ko": "특수 능력", "vi": "Dị năng",
        },
        "artifact": {
            "zh": "法宝", "zh-TW": "法寶", "en": "Artifact",
            "id": "Artefak", "pt": "Artefato", "es": "Artefacto",
            "ja": "秘宝・アーティファクト", "ko": "영물·아티팩트", "vi": "Pháp bảo / Thần khí",
        },
        "bloodline": {
            "zh": "血脉", "zh-TW": "血脈", "en": "Bloodline",
            "id": "Garis keturunan", "pt": "Linhagem", "es": "Linaje",
            "ja": "血統", "ko": "혈통", "vi": "Huyết mạch",
        },
        "other": {
            "zh": "其他", "zh-TW": "其他", "en": "Other",
            "id": "Lainnya", "pt": "Outro", "es": "Otro",
            "ja": "その他", "ko": "기타", "vi": "Khác",
        },
    },
    "archetype": {
        "protagonist": {
            "zh": "主角", "zh-TW": "主角", "en": "Protagonist",
            "id": "Protagonis", "pt": "Protagonista", "es": "Protagonista",
            "ja": "主人公", "ko": "주인공", "vi": "Nhân vật chính",
        },
        "antagonist": {
            "zh": "反派", "zh-TW": "反派", "en": "Antagonist",
            "id": "Antagonis", "pt": "Antagonista", "es": "Antagonista",
            "ja": "敵役", "ko": "적대자", "vi": "Phản diện",
        },
        "supporting": {
            "zh": "配角", "zh-TW": "配角", "en": "Supporting",
            "id": "Pendukung", "pt": "Coadjuvante", "es": "Secundario",
            "ja": "主要脇役", "ko": "조연", "vi": "Nhân vật phụ",
        },
        "minor": {
            "zh": "次要角色", "zh-TW": "次要角色", "en": "Minor",
            "id": "Piguran", "pt": "Secundário", "es": "Menor",
            "ja": "脇役", "ko": "단역", "vi": "Nhân vật quần chúng",
        },
    },
    "sentiment": {
        "positive": {
            "zh": "正面", "zh-TW": "正面", "en": "Positive",
            "id": "Positif", "pt": "Positivo", "es": "Positivo",
            "ja": "ポジティブ", "ko": "긍정적", "vi": "Tích cực",
        },
        "negative": {
            "zh": "负面", "zh-TW": "負面", "en": "Negative",
            "id": "Negatif", "pt": "Negativo", "es": "Negativo",
            "ja": "ネガティブ", "ko": "부정적", "vi": "Tiêu cực",
        },
        "neutral": {
            "zh": "中立", "zh-TW": "中立", "en": "Neutral",
            "id": "Netral", "pt": "Neutro", "es": "Neutral",
            "ja": "中立", "ko": "중립적", "vi": "Trung tính",
        },
        "complex": {
            "zh": "复杂", "zh-TW": "複雜", "en": "Complex",
            "id": "Kompleks", "pt": "Complexo", "es": "Complejo",
            "ja": "複雑", "ko": "복합적", "vi": "Phức tạp",
        },
    },
}

_EXPORT_TEXT: dict[str, dict[str, str]] = {
    "zh": {
        "fallback_title": "素材",
        "filename_suffix": "拆解",
        "author": "作者",
        "synopsis": "素材梗概",
        "chapter_summaries": "章节梗概",
        "characters": "角色",
        "archetype": "角色定位",
        "aliases": "别名",
        "first_appearance": "首次出现",
        "worldview": "世界观",
        "power_system": "力量体系",
        "world_structure": "世界结构",
        "factions": "关键势力",
        "leader": "领袖",
        "territory": "领地",
        "special_rules": "特殊规则",
        "golden_fingers": "金手指",
        "type": "类型",
        "evolution": "进化历史",
        "storylines": "故事线",
        "main_characters": "主要角色",
        "themes": "主题",
        "stories": "剧情",
        "story_type": "剧情类型",
        "chapter_range": "章节范围",
        "core_objective": "核心目标",
        "core_conflict": "核心冲突",
        "relationships": "角色关系",
        "relationship": "关系",
        "sentiment": "情感倾向",
        "plots": "情节点",
        "involved_characters": "涉及角色",
        "unknown": "未知",
        "other": "其他",
        "list_sep": "、",
    },
    "zh-TW": {
        "fallback_title": "素材",
        "filename_suffix": "拆解",
        "author": "作者",
        "synopsis": "素材梗概",
        "chapter_summaries": "章節梗概",
        "characters": "角色",
        "archetype": "角色定位",
        "aliases": "別名",
        "first_appearance": "首次登場",
        "worldview": "世界觀",
        "power_system": "力量體系",
        "world_structure": "世界結構",
        "factions": "關鍵勢力",
        "leader": "領袖",
        "territory": "領地",
        "special_rules": "特殊規則",
        "golden_fingers": "金手指",
        "type": "類型",
        "evolution": "進化歷程",
        "storylines": "故事線",
        "main_characters": "主要角色",
        "themes": "主題",
        "stories": "劇情",
        "story_type": "劇情類型",
        "chapter_range": "章節範圍",
        "core_objective": "核心目標",
        "core_conflict": "核心衝突",
        "relationships": "角色關係",
        "relationship": "關係",
        "sentiment": "情感傾向",
        "plots": "情節點",
        "involved_characters": "涉及角色",
        "unknown": "未知",
        "other": "其他",
        "list_sep": "、",
    },
    "en": {
        "fallback_title": "material",
        "filename_suffix": "breakdown",
        "author": "Author",
        "synopsis": "Material Synopsis",
        "chapter_summaries": "Chapter Summaries",
        "characters": "Characters",
        "archetype": "Role",
        "aliases": "Aliases",
        "first_appearance": "First appearance",
        "worldview": "Worldbuilding",
        "power_system": "Power System",
        "world_structure": "World Structure",
        "factions": "Key Factions",
        "leader": "Leader",
        "territory": "Territory",
        "special_rules": "Special Rules",
        "golden_fingers": "Special Powers",
        "type": "Type",
        "evolution": "Evolution",
        "storylines": "Storylines",
        "main_characters": "Main characters",
        "themes": "Themes",
        "stories": "Plotlines",
        "story_type": "Story type",
        "chapter_range": "Chapter range",
        "core_objective": "Core objective",
        "core_conflict": "Core conflict",
        "relationships": "Relationships",
        "relationship": "Relationship",
        "sentiment": "Sentiment",
        "plots": "Plots",
        "involved_characters": "Characters",
        "unknown": "Unknown",
        "other": "Other",
        "list_sep": ", ",
    },
    "id": {
        "fallback_title": "referensi",
        "filename_suffix": "bedah",
        "author": "Penulis",
        "synopsis": "Sinopsis Referensi",
        "chapter_summaries": "Ringkasan Bab",
        "characters": "Karakter",
        "archetype": "Peran",
        "aliases": "Alias",
        "first_appearance": "Kemunculan pertama",
        "worldview": "Dunia Cerita",
        "power_system": "Sistem Kekuatan",
        "world_structure": "Struktur Dunia",
        "factions": "Faksi Utama",
        "leader": "Pemimpin",
        "territory": "Wilayah",
        "special_rules": "Aturan Khusus",
        "golden_fingers": "Kekuatan Khusus",
        "type": "Jenis",
        "evolution": "Perkembangan",
        "storylines": "Jalur Cerita",
        "main_characters": "Karakter utama",
        "themes": "Tema",
        "stories": "Alur Cerita",
        "story_type": "Jenis alur",
        "chapter_range": "Rentang bab",
        "core_objective": "Tujuan utama",
        "core_conflict": "Konflik utama",
        "relationships": "Hubungan Karakter",
        "relationship": "Hubungan",
        "sentiment": "Sentimen",
        "plots": "Plot",
        "involved_characters": "Karakter terlibat",
        "unknown": "Tidak diketahui",
        "other": "Lainnya",
        "list_sep": ", ",
    },
    "pt": {
        "fallback_title": "material",
        "filename_suffix": "analise",
        "author": "Autor",
        "synopsis": "Sinopse do Material",
        "chapter_summaries": "Resumos dos Capítulos",
        "characters": "Personagens",
        "archetype": "Papel",
        "aliases": "Apelidos",
        "first_appearance": "Primeira aparição",
        "worldview": "Construção de Mundo",
        "power_system": "Sistema de Poder",
        "world_structure": "Estrutura do Mundo",
        "factions": "Facções Principais",
        "leader": "Líder",
        "territory": "Território",
        "special_rules": "Regras Especiais",
        "golden_fingers": "Poderes Especiais",
        "type": "Tipo",
        "evolution": "Evolução",
        "storylines": "Arcos Narrativos",
        "main_characters": "Personagens principais",
        "themes": "Temas",
        "stories": "Tramas",
        "story_type": "Tipo de trama",
        "chapter_range": "Faixa de capítulos",
        "core_objective": "Objetivo central",
        "core_conflict": "Conflito central",
        "relationships": "Relacionamentos",
        "relationship": "Relação",
        "sentiment": "Sentimento",
        "plots": "Pontos de Enredo",
        "involved_characters": "Personagens",
        "unknown": "Desconhecido",
        "other": "Outro",
        "list_sep": ", ",
    },
    "es": {
        "fallback_title": "material",
        "filename_suffix": "analisis",
        "author": "Autor",
        "synopsis": "Sinopsis del Material",
        "chapter_summaries": "Resúmenes de Capítulos",
        "characters": "Personajes",
        "archetype": "Rol",
        "aliases": "Alias",
        "first_appearance": "Primera aparición",
        "worldview": "Construcción de Mundo",
        "power_system": "Sistema de Poder",
        "world_structure": "Estructura del Mundo",
        "factions": "Facciones Clave",
        "leader": "Líder",
        "territory": "Territorio",
        "special_rules": "Reglas Especiales",
        "golden_fingers": "Poderes Especiales",
        "type": "Tipo",
        "evolution": "Evolución",
        "storylines": "Arcos Narrativos",
        "main_characters": "Personajes principales",
        "themes": "Temas",
        "stories": "Tramas",
        "story_type": "Tipo de trama",
        "chapter_range": "Rango de capítulos",
        "core_objective": "Objetivo principal",
        "core_conflict": "Conflicto principal",
        "relationships": "Relaciones",
        "relationship": "Relación",
        "sentiment": "Sentimiento",
        "plots": "Puntos de Trama",
        "involved_characters": "Personajes",
        "unknown": "Desconocido",
        "other": "Otro",
        "list_sep": ", ",
    },
    "ja": {
        "fallback_title": "資料",
        "filename_suffix": "分析",
        "author": "著者",
        "synopsis": "作品のあらすじ",
        "chapter_summaries": "各章の要約",
        "characters": "キャラクター",
        "archetype": "役割",
        "aliases": "別名",
        "first_appearance": "初登場",
        "worldview": "世界観設定",
        "power_system": "能力・戦力体系",
        "world_structure": "世界構造",
        "factions": "主要勢力",
        "leader": "指導者",
        "territory": "勢力圏",
        "special_rules": "特殊ルール",
        "golden_fingers": "特殊能力",
        "type": "タイプ",
        "evolution": "進化の過程",
        "storylines": "ストーリーライン",
        "main_characters": "主要キャラクター",
        "themes": "テーマ",
        "stories": "プロットライン",
        "story_type": "プロット種別",
        "chapter_range": "対象章",
        "core_objective": "主な目的",
        "core_conflict": "中心となる対立",
        "relationships": "キャラクター関係",
        "relationship": "関係性",
        "sentiment": "感情傾向",
        "plots": "プロット要素",
        "involved_characters": "登場キャラクター",
        "unknown": "不明",
        "other": "その他",
        "list_sep": "、",
    },
    "ko": {
        "fallback_title": "자료",
        "filename_suffix": "분석",
        "author": "작가",
        "synopsis": "작품 줄거리",
        "chapter_summaries": "회차별 요약",
        "characters": "등장인물",
        "archetype": "역할",
        "aliases": "별칭",
        "first_appearance": "첫 등장",
        "worldview": "세계관",
        "power_system": "힘의 체계",
        "world_structure": "세계 구조",
        "factions": "주요 세력",
        "leader": "지도자",
        "territory": "세력권",
        "special_rules": "특수 규칙",
        "golden_fingers": "특수 능력",
        "type": "유형",
        "evolution": "변화 이력",
        "storylines": "스토리라인",
        "main_characters": "주요 인물",
        "themes": "주제",
        "stories": "플롯라인",
        "story_type": "전개 유형",
        "chapter_range": "회차 범위",
        "core_objective": "핵심 목표",
        "core_conflict": "핵심 갈등",
        "relationships": "인물 관계",
        "relationship": "관계",
        "sentiment": "감정 성향",
        "plots": "사건",
        "involved_characters": "관련 인물",
        "unknown": "미상",
        "other": "기타",
        "list_sep": ", ",
    },
    "vi": {
        "fallback_title": "tu-lieu",
        "filename_suffix": "phan-tich",
        "author": "Tác giả",
        "synopsis": "Giới thiệu tư liệu",
        "chapter_summaries": "Tóm tắt chương",
        "characters": "Nhân vật",
        "archetype": "Vai trò",
        "aliases": "Biệt danh",
        "first_appearance": "Xuất hiện lần đầu",
        "worldview": "Thiết lập thế giới",
        "power_system": "Hệ thống sức mạnh",
        "world_structure": "Cấu trúc thế giới",
        "factions": "Thế lực chính",
        "leader": "Thủ lĩnh",
        "territory": "Lãnh thổ",
        "special_rules": "Quy tắc đặc biệt",
        "golden_fingers": "Bàn tay vàng",
        "type": "Loại",
        "evolution": "Quá trình tiến hóa",
        "storylines": "Tuyến truyện",
        "main_characters": "Nhân vật chính",
        "themes": "Chủ đề",
        "stories": "Mạch tình tiết",
        "story_type": "Loại tình tiết",
        "chapter_range": "Phạm vi chương",
        "core_objective": "Mục tiêu cốt lõi",
        "core_conflict": "Xung đột cốt lõi",
        "relationships": "Quan hệ nhân vật",
        "relationship": "Quan hệ",
        "sentiment": "Sắc thái cảm xúc",
        "plots": "Tình tiết",
        "involved_characters": "Nhân vật liên quan",
        "unknown": "Không rõ",
        "other": "Khác",
        "list_sep": ", ",
    },
}


def _resolve_export_lang(lang: str | None) -> str:
    from core.i18n import canonical_language

    if not isinstance(lang, str) or not lang.strip():
        return "zh"
    return canonical_language(lang) or "en"


def enum_label(kind: str, value: str | None, lang: str = "zh") -> str:
    """Resolve localized label for an extracted enum value across all 9 locales."""
    resolved_lang = _resolve_export_lang(lang)
    labels_text = _EXPORT_TEXT.get(resolved_lang, _EXPORT_TEXT["en"])
    if not value or not value.strip():
        return labels_text["unknown"]
    labels = ENUM_LABELS[kind].get(value.strip().lower())
    if labels:
        return labels.get(resolved_lang, labels["en"])
    if value.isascii():
        return labels_text["other"]
    return value


def parse_json_list(json_str: str | None) -> list[Any]:
    """Parse a JSON array column, returning an empty list on null or non-list JSON."""
    if not json_str:
        return []
    try:
        parsed = json.loads(json_str)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _parse_themes(raw: str | None) -> list[str]:
    if not raw:
        return []
    parsed = parse_json_list(raw)
    if parsed:
        return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in raw.split(",") if part.strip()]


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _chapter_label(number: int, lang: str) -> str:
    resolved = _resolve_export_lang(lang)
    if resolved in {"zh", "zh-TW"}:
        return f"第 {number} 章"
    if resolved == "ja":
        return f"第{number}章"
    if resolved == "ko":
        return f"{number}화"
    if resolved == "id":
        return f"Bab {number}"
    if resolved in {"pt", "es"}:
        return f"Capítulo {number}"
    if resolved == "vi":
        return f"Chương {number}"
    return f"Chapter {number}"


def _chapter_heading(number: int, title: str | None, lang: str) -> str:
    cleaned = (title or "").strip()
    if not cleaned:
        return _chapter_label(number, lang)
    lowered = cleaned.lower()
    if (
        "第" in cleaned
        or "chapter" in lowered
        or "bab " in lowered
        or "capítulo" in lowered
        or "capitulo" in lowered
        or "chương" in lowered
        or "chuong" in lowered
        or str(number) in cleaned
    ):
        return cleaned
    return f"{_chapter_label(number, lang)} · {cleaned}"


def _trial_coverage_note(source_meta_raw: str | None, lang: str) -> str | None:
    if not source_meta_raw:
        return None
    try:
        meta = json.loads(source_meta_raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(meta, dict):
        return None

    included = _positive_int(meta.get("chapter_count"))
    source = _positive_int(meta.get("source_chapter_count"))
    limit = _positive_int(meta.get("trial_chapter_limit"))
    is_known_complete = included is not None and source is not None and included == source

    resolved = _resolve_export_lang(lang)
    if included is not None and source is not None and included < source:
        if resolved == "zh":
            return f"这份试读素材仅纳入原文前 {included}/{source} 章；素材梗概和分类仅基于该范围。"
        if resolved == "zh-TW":
            return f"這份試讀素材僅納入原文前 {included}/{source} 章；素材梗概與分類僅依據該範圍。"
        if resolved == "id":
            return (
                f"Referensi uji coba ini hanya mencakup {included} dari {source} bab pertama; "
                "sinopsis dan kategorinya hanya berdasarkan bagian tersebut."
            )
        if resolved == "pt":
            if included == 1:
                return (
                    f"Este material de teste inclui apenas o capítulo 1 de {source}; "
                    "a sinopse e as categorias cobrem somente esse capítulo."
                )
            return (
                f"Este material de teste inclui apenas os primeiros {included} de {source} capítulos; "
                "a sinopse e as categorias cobrem somente esses capítulos."
            )
        if resolved == "es":
            if included == 1:
                return (
                    f"Este material de prueba incluye solo el capítulo 1 de {source}; "
                    "la sinopsis y las categorías cubren únicamente ese capítulo."
                )
            return (
                f"Este material de prueba incluye solo los primeros {included} de {source} capítulos; "
                "la sinopsis y las categorías cubren únicamente esos capítulos."
            )
        if resolved == "ja":
            return f"このお試し資料は原文の冒頭{included}/{source}章のみを対象としており、あらすじと分類はその範囲に基づいています。"
        if resolved == "ko":
            return f"이 체험 자료에는 원문 앞부분 {included}/{source}화만 포함되어 있으며, 줄거리와 분류도 해당 범위를 기준으로 작성되었어요."
        if resolved == "vi":
            return (
                f"Tư liệu dùng thử này chỉ bao gồm {included}/{source} chương đầu của bản gốc; "
                "phần tóm tắt và phân loại chỉ dựa trên phạm vi này."
            )
        if included == 1:
            return (
                f"This trial material includes only chapter 1 of {source}; "
                "its synopsis and categories cover only that chapter."
            )
        return (
            f"This trial material includes only the first {included} of {source} chapters; "
            "its synopsis and categories cover only those chapters."
        )

    if limit is not None and not is_known_complete:
        if resolved == "zh":
            return f"这份试读素材最多纳入前 {limit} 章；素材梗概和分类仅基于实际纳入范围。"
        if resolved == "zh-TW":
            return f"這份試讀素材最多納入前 {limit} 章；素材梗概與分類僅依據實際納入範圍。"
        if resolved == "id":
            return (
                f"Referensi uji coba ini mencakup paling banyak {limit} bab; "
                "sinopsis dan kategorinya hanya berdasarkan konten yang benar-benar disertakan."
            )
        if resolved == "pt":
            noun = "capítulo" if limit == 1 else "capítulos"
            return (
                f"Este material de teste inclui no máximo {limit} {noun}; "
                "a sinopse e as categorias cobrem somente o conteúdo efetivamente incluído."
            )
        if resolved == "es":
            noun = "capítulo" if limit == 1 else "capítulos"
            return (
                f"Este material de prueba incluye como máximo {limit} {noun}; "
                "la sinopsis y las categorías cubren únicamente el contenido incluido."
            )
        if resolved == "ja":
            return f"このお試し資料は最大で冒頭{limit}章までを対象としており、あらすじと分類は実際に含まれた範囲に基づいています。"
        if resolved == "ko":
            return f"이 체험 자료는 최대 앞부분 {limit}화까지 포함하며, 줄거리와 분류도 실제 포함된 내용을 기준으로 작성되었어요."
        if resolved == "vi":
            return (
                f"Tư liệu dùng thử này bao gồm tối đa {limit} chương đầu; "
                "phần tóm tắt và phân loại chỉ dựa trên nội dung thực tế được đưa vào."
            )
        noun = "chapter" if limit == 1 else "chapters"
        return (
            f"This trial material includes at most {limit} {noun}; "
            "its synopsis and categories cover only the content actually included."
        )

    return None


def sanitize_export_filename_stem(title: str | None, fallback: str) -> str:
    """Replace path separators and OS-reserved filename characters with spaces."""
    cleaned = _UNSAFE_FILENAME_CHARS.sub(" ", title or "")
    normalized = " ".join(cleaned.split()).strip(" .")
    return normalized or fallback


def build_material_export_filename(title: str | None, *, lang: str = "zh") -> str:
    """Build safe `.txt` download filename for a material breakdown."""
    resolved = _resolve_export_lang(lang)
    text = _EXPORT_TEXT.get(resolved, _EXPORT_TEXT["en"])
    stem = sanitize_export_filename_stem(title, text["fallback_title"])
    return f"{stem}_{text['filename_suffix']}.txt"


def export_material_breakdown_to_txt(
    session: Session,
    novel: Novel,
    *,
    lang: str = "zh",
) -> str:
    """
    Format all extracted breakdown results of ``novel`` as plain text.

    Never selects or outputs ``Chapter.original_content`` or internal storage paths.
    Returns ``""`` when the novel has zero extracted breakdown content yet.
    """
    if novel.id is None:
        return ""

    novel_id = novel.id
    resolved = _resolve_export_lang(lang)
    text = _EXPORT_TEXT.get(resolved, _EXPORT_TEXT["en"])
    sep = text["list_sep"]

    chapters = session.execute(
        sa_select(
            col(Chapter.id),
            col(Chapter.chapter_number),
            col(Chapter.title),
            col(Chapter.summary),
        )
        .where(col(Chapter.novel_id) == novel_id)
        .order_by(col(Chapter.chapter_number).asc())
    ).all()
    chapter_num_by_id: dict[int, int] = {
        row.id: row.chapter_number for row in chapters if row.id is not None
    }
    summarized_chapters = [
        row for row in chapters if row.summary and row.summary.strip()
    ]

    characters = session.exec(
        select(Character)
        .where(Character.novel_id == novel_id)
        .order_by(col(Character.id).asc())
    ).all()
    world_view = session.exec(
        select(WorldView).where(WorldView.novel_id == novel_id)
    ).first()
    golden_fingers = session.exec(
        select(GoldenFinger)
        .where(GoldenFinger.novel_id == novel_id)
        .order_by(col(GoldenFinger.id).asc())
    ).all()
    storylines = session.exec(
        select(StoryLine)
        .where(StoryLine.novel_id == novel_id)
        .order_by(col(StoryLine.id).asc())
    ).all()
    stories = session.exec(
        select(Story)
        .where(story_in_novel(novel_id))
        .order_by(col(Story.id).asc())
    ).all()

    char_a = aliased(Character, name="character_a")
    char_b = aliased(Character, name="character_b")
    relationships = session.exec(
        select(
            CharacterRelationship,
            col(char_a.name).label("character_a_name"),
            col(char_b.name).label("character_b_name"),
        )
        .join(char_a, CharacterRelationship.character_a_id == char_a.id)
        .join(char_b, CharacterRelationship.character_b_id == char_b.id)
        .where(CharacterRelationship.novel_id == novel_id)
        .order_by(col(CharacterRelationship.id).asc())
    ).all()

    plots = session.exec(
        select(Plot, col(Chapter.chapter_number), col(Chapter.title))
        .join(Chapter, Plot.chapter_id == Chapter.id)
        .where(Chapter.novel_id == novel_id)
        .order_by(col(Chapter.chapter_number).asc(), col(Plot.index).asc())
    ).all()

    world_factions = parse_json_list(world_view.key_factions) if world_view else []
    has_world_view = bool(
        world_view
        and (
            (world_view.power_system and world_view.power_system.strip())
            or (world_view.world_structure and world_view.world_structure.strip())
            or world_factions
            or (world_view.special_rules and world_view.special_rules.strip())
        )
    )
    synopsis = (novel.synopsis or "").strip()

    if not any(
        (
            synopsis,
            summarized_chapters,
            characters,
            has_world_view,
            golden_fingers,
            storylines,
            stories,
            relationships,
            plots,
        )
    ):
        return ""

    blocks: list[str] = []

    header_lines = [f"# {novel.title}"]
    if novel.author and novel.author.strip():
        header_lines.append(f"{text['author']}: {novel.author.strip()}")
    coverage_note = _trial_coverage_note(novel.source_meta, lang)
    if coverage_note:
        header_lines.append(coverage_note)
    blocks.append("\n".join(header_lines))

    if synopsis:
        blocks.append(f"## {text['synopsis']}\n\n{synopsis}")

    if summarized_chapters:
        chapter_blocks = [
            f"### {_chapter_heading(ch.chapter_number, ch.title, lang)}\n{ch.summary.strip()}"
            for ch in summarized_chapters
        ]
        blocks.append(f"## {text['chapter_summaries']}\n\n" + "\n\n".join(chapter_blocks))

    if characters:
        char_blocks: list[str] = []
        for character in characters:
            lines = [f"### {character.name}"]
            if character.archetype and character.archetype.strip():
                lines.append(
                    f"- {text['archetype']}: {enum_label('archetype', character.archetype, lang)}"
                )
            aliases = [str(a).strip() for a in parse_json_list(character.aliases) if str(a).strip()]
            if aliases:
                lines.append(f"- {text['aliases']}: {sep.join(aliases)}")
            if (
                character.first_appearance_chapter_id is not None
                and character.first_appearance_chapter_id in chapter_num_by_id
            ):
                lines.append(
                    f"- {text['first_appearance']}: "
                    f"{_chapter_label(chapter_num_by_id[character.first_appearance_chapter_id], lang)}"
                )
            if character.description and character.description.strip():
                lines.append(character.description.strip())
            char_blocks.append("\n".join(lines))
        blocks.append(f"## {text['characters']}\n\n" + "\n\n".join(char_blocks))

    if has_world_view and world_view is not None:
        wv_blocks: list[str] = []
        if world_view.power_system and world_view.power_system.strip():
            wv_blocks.append(f"### {text['power_system']}\n{world_view.power_system.strip()}")
        if world_view.world_structure and world_view.world_structure.strip():
            wv_blocks.append(f"### {text['world_structure']}\n{world_view.world_structure.strip()}")
        if world_factions:
            faction_lines: list[str] = []
            for faction in world_factions:
                if isinstance(faction, dict):
                    name = str(faction.get("name") or text["unknown"]).strip()
                    meta_parts: list[str] = []
                    leader = str(faction.get("leader") or "").strip()
                    territory = str(faction.get("territory") or "").strip()
                    if leader:
                        meta_parts.append(f"{text['leader']}: {leader}")
                    if territory:
                        meta_parts.append(f"{text['territory']}: {territory}")
                    suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""
                    desc = str(faction.get("description") or "").strip()
                    detail = f" — {desc}" if desc else ""
                    faction_lines.append(f"- {name}{suffix}{detail}")
                elif str(faction).strip():
                    faction_lines.append(f"- {str(faction).strip()}")
            if faction_lines:
                wv_blocks.append(f"### {text['factions']}\n" + "\n".join(faction_lines))
        if world_view.special_rules and world_view.special_rules.strip():
            wv_blocks.append(f"### {text['special_rules']}\n{world_view.special_rules.strip()}")
        if wv_blocks:
            blocks.append(f"## {text['worldview']}\n\n" + "\n\n".join(wv_blocks))

    if golden_fingers:
        gf_blocks: list[str] = []
        for gf in golden_fingers:
            lines = [f"### {gf.name}"]
            if gf.type and gf.type.strip():
                lines.append(
                    f"- {text['type']}: {enum_label('golden_finger_type', gf.type, lang)}"
                )
            if (
                gf.first_appearance_chapter_id is not None
                and gf.first_appearance_chapter_id in chapter_num_by_id
            ):
                lines.append(
                    f"- {text['first_appearance']}: "
                    f"{_chapter_label(chapter_num_by_id[gf.first_appearance_chapter_id], lang)}"
                )
            if gf.description and gf.description.strip():
                lines.append(gf.description.strip())
            evolution_stages = parse_json_list(gf.evolution_history)
            if evolution_stages:
                lines.append(f"- {text['evolution']}:")
                for idx, stage in enumerate(evolution_stages, 1):
                    if isinstance(stage, dict):
                        stage_parts: list[str] = []
                        stage_name = str(stage.get("stage") or "").strip()
                        if stage_name:
                            stage_parts.append(stage_name)
                        ch_num = _positive_int(stage.get("chapter"))
                        if ch_num is not None:
                            stage_parts.append(_chapter_label(ch_num, lang))
                        timestamp = str(stage.get("timestamp") or "").strip()
                        if timestamp:
                            stage_parts.append(timestamp)
                        desc = str(stage.get("description") or "").strip()
                        prefix = f"[{' · '.join(stage_parts)}] " if stage_parts else ""
                        lines.append(f"  {idx}. {prefix}{desc or text['unknown']}")
                    elif str(stage).strip():
                        lines.append(f"  {idx}. {str(stage).strip()}")
            gf_blocks.append("\n".join(lines))
        blocks.append(f"## {text['golden_fingers']}\n\n" + "\n\n".join(gf_blocks))

    if storylines:
        sl_blocks: list[str] = []
        for sl in storylines:
            lines = [f"### {sl.title}"]
            main_chars = [str(c).strip() for c in parse_json_list(sl.main_characters) if str(c).strip()]
            if main_chars:
                lines.append(f"- {text['main_characters']}: {sep.join(main_chars)}")
            themes = _parse_themes(sl.themes)
            if themes:
                lines.append(f"- {text['themes']}: {sep.join(themes)}")
            if sl.description and sl.description.strip():
                lines.append(sl.description.strip())
            sl_blocks.append("\n".join(lines))
        blocks.append(f"## {text['storylines']}\n\n" + "\n\n".join(sl_blocks))

    if stories:
        st_blocks: list[str] = []
        for story in stories:
            lines = [f"### {story.title}"]
            if story.story_type and story.story_type.strip():
                lines.append(
                    f"- {text['story_type']}: {enum_label('story_type', story.story_type, lang)}"
                )
            if story.chapter_range and story.chapter_range.strip():
                lines.append(f"- {text['chapter_range']}: {story.chapter_range.strip()}")
            themes = _parse_themes(story.themes)
            if themes:
                lines.append(f"- {text['themes']}: {sep.join(themes)}")
            if story.core_objective and story.core_objective.strip():
                lines.append(f"- {text['core_objective']}: {story.core_objective.strip()}")
            if story.core_conflict and story.core_conflict.strip():
                lines.append(f"- {text['core_conflict']}: {story.core_conflict.strip()}")
            if story.synopsis and story.synopsis.strip():
                lines.append(story.synopsis.strip())
            st_blocks.append("\n".join(lines))
        blocks.append(f"## {text['stories']}\n\n" + "\n\n".join(st_blocks))

    if relationships:
        rel_blocks: list[str] = []
        for rel, char_a_name, char_b_name in relationships:
            lines = [
                f"### {char_a_name} ↔ {char_b_name}",
                f"- {text['relationship']}: {enum_label('relationship_type', rel.relationship_type, lang)}",
            ]
            if rel.sentiment and rel.sentiment.strip():
                lines.append(
                    f"- {text['sentiment']}: {enum_label('sentiment', rel.sentiment, lang)}"
                )
            if rel.description and rel.description.strip():
                lines.append(f"- {rel.description.strip()}")
            rel_blocks.append("\n".join(lines))
        blocks.append(f"## {text['relationships']}\n\n" + "\n\n".join(rel_blocks))

    if plots:
        plot_groups: dict[tuple[int, str], list[str]] = {}
        for plot, ch_number, ch_title in plots:
            group_key = (ch_number, ch_title)
            group_lines = plot_groups.setdefault(group_key, [])
            plot_label = enum_label("plot_type", plot.plot_type, lang)
            involved = [str(c).strip() for c in parse_json_list(plot.characters) if str(c).strip()]
            involved_suffix = (
                f" ({text['involved_characters']}: {sep.join(involved)})" if involved else ""
            )
            group_lines.append(
                f"{len(group_lines) + 1}. [{plot_label}] {plot.description.strip()}{involved_suffix}"
            )
        plot_blocks = [
            f"### {_chapter_heading(ch_num, ch_title, lang)}\n" + "\n".join(lines)
            for (ch_num, ch_title), lines in plot_groups.items()
        ]
        blocks.append(f"## {text['plots']}\n\n" + "\n\n".join(plot_blocks))

    return "\n\n".join(blocks) + "\n"
