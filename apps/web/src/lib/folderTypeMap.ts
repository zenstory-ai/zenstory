/**
 * Maps folder titles (zh/zh-TW/en) and deterministic folder ID suffixes
 * to their corresponding file types.
 * Used to determine what type of file to create inside a given folder.
 */
export const FOLDER_TYPE_MAP: Record<string, string> = {
  // Simplified & Traditional Chinese folder names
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

  // English folder names
  "Lore": "lore",
  "World Building": "lore",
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
};

const FOLDER_ID_SUFFIX_TO_TYPE: ReadonlyArray<readonly [string, string]> = [
  ["-lore-folder", "lore"],
  ["-character-folder", "character"],
  ["-outline-folder", "outline"],
  ["-material-folder", "snippet"],
  ["-draft-folder", "draft"],
  ["-script-folder", "script"],
];

export function inferFolderFileType(folderTitle: string, folderId?: string | null): string {
  if (folderId) {
    for (const [suffix, fileType] of FOLDER_ID_SUFFIX_TO_TYPE) {
      if (folderId.endsWith(suffix)) return fileType;
    }
  }
  return FOLDER_TYPE_MAP[folderTitle] || "draft";
}

/**
 * Folder names that represent material/attachment folders (both zh and en).
 * Used to determine which folders also expose .txt/.md upload controls.
 */
export const MATERIAL_FOLDER_NAMES = ["素材", "Materials", "Material"] as const;
