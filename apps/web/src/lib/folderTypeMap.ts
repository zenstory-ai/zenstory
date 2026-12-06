/**
 * Maps folder titles (all 9 locales: zh, zh-TW, en, id, pt, es, ja, ko, vi)
 * and deterministic folder ID suffixes to their corresponding file types.
 * Used to determine what type of file to create inside a given folder.
 */
export const FOLDER_TYPE_MAP: Record<string, string> = {
  // Simplified & Traditional Chinese folder names (zh / zh-TW)
  "设定": "lore",
  "設定": "lore",
  "场景": "lore",
  "場景": "lore",
  "角色": "character",
  "人物": "character",
  "大纲": "outline",
  "大綱": "outline",
  "构思": "outline",
  "構思": "outline",
  "分集大纲": "outline",
  "分集大綱": "outline",
  "素材": "snippet",
  "正文": "draft",
  "草稿": "draft",
  "剧本": "script",
  "劇本": "script",

  // English folder names (en)
  "Lore": "lore",
  "World Building": "lore",
  "Worldbuilding": "lore",
  "Scene": "lore",
  "Scenes": "lore",
  "Characters": "character",
  "Character": "character",
  "Outline": "outline",
  "Outlines": "outline",
  "Ideas": "outline",
  "Concept": "outline",
  "Episode Outline": "outline",
  "Episode Outlines": "outline",
  "Materials": "snippet",
  "Material": "snippet",
  "Draft": "draft",
  "Drafts": "draft",
  "Script": "script",
  "Scripts": "script",

  // Indonesian folder names (id)
  "Dunia Cerita": "lore",
  "Karakter": "character",
  "Kerangka": "outline",
  "Konsep": "outline",
  "Kerangka Episode": "outline",
  "Bahan": "snippet",
  "Referensi": "snippet",
  "Naskah": "draft",
  "Skrip": "script",

  // Portuguese folder names (pt)
  "Construção de mundo": "lore",
  "Personagens": "character",
  "Esboços": "outline",
  "Conceito": "outline",
  "Esboços de episódios": "outline",
  "Materiais": "snippet",
  "Manuscritos": "draft",
  "Roteiros": "script",

  // Spanish folder names (es)
  "Construcción de mundo": "lore",
  "Personajes": "character",
  "Esquemas": "outline",
  "Concepto": "outline",
  "Esquemas de episodios": "outline",
  "Materiales": "snippet",
  "Guiones": "script",

  // Japanese folder names (ja)
  "世界観設定": "lore",
  "キャラクター": "character",
  "アウトライン": "outline",
  "構想": "outline",
  "各話構成": "outline",
  "資料": "snippet",
  "下書き": "draft",
  "脚本": "script",

  // Korean folder names (ko)
  "세계관": "lore",
  "등장인물": "character",
  "개요": "outline",
  "구상": "outline",
  "회차별 개요": "outline",
  "자료": "snippet",
  "초고": "draft",
  "대본": "script",

  // Vietnamese folder names (vi)
  "Thiết lập thế giới": "lore",
  "Nhân vật": "character",
  "Dàn ý": "outline",
  "Ý tưởng": "outline",
  "Dàn ý từng tập": "outline",
  "Tư liệu": "snippet",
  "Bản thảo": "draft",
  "Kịch bản": "script",
};

const FOLDER_ID_SUFFIX_TO_TYPE: ReadonlyArray<readonly [string, string]> = [
  ["-lore-folder", "lore"],
  ["-character-folder", "character"],
  ["-outline-folder", "outline"],
  ["-material-folder", "snippet"],
  ["-draft-folder", "draft"],
  ["-script-folder", "script"],
];

export function inferFolderFileType(
  folderTitle: string,
  folderId?: string | null,
  fallback = "draft",
): string {
  if (folderId) {
    for (const [suffix, fileType] of FOLDER_ID_SUFFIX_TO_TYPE) {
      if (folderId.endsWith(suffix)) return fileType;
    }
  }
  return FOLDER_TYPE_MAP[folderTitle] || fallback;
}

/**
 * Folder names that represent material/attachment folders across all 9 locales.
 * Used to determine which folders also expose .txt/.md upload controls.
 */
export const MATERIAL_FOLDER_NAMES = [
  "素材",
  "Materials",
  "Material",
  "Bahan",
  "Referensi",
  "Materiais",
  "Materiales",
  "資料",
  "자료",
  "Tư liệu",
] as const;
