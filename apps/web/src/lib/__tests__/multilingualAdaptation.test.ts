import { describe, expect, it } from 'vitest';
import i18n from 'i18next';
import {
  getBcp47Locale,
  isZhLocale,
  LOCALE_LANGUAGES,
  resolveSupportedLocale,
} from '../localeNamespaces';
import { FOLDER_TYPE_MAP, inferFolderFileType, MATERIAL_FOLDER_NAMES } from '../folderTypeMap';
import { truncateNovelText } from '../novelChapterSplit';
import { sanitizeThinkingForDisplay } from '../thinkingDisplay';

describe('multilingual adaptation regressions', () => {
  it('resolves all 9 supported locales (without ru) and preserves Traditional Chinese variants', () => {
    expect(LOCALE_LANGUAGES).toHaveLength(9);
    expect(LOCALE_LANGUAGES).not.toContain('ru');
    for (const code of LOCALE_LANGUAGES) {
      expect(resolveSupportedLocale(code)).toBe(code);
    }
    expect(resolveSupportedLocale('zh-TW')).toBe('zh-TW');
    expect(resolveSupportedLocale('zh-HK')).toBe('zh-TW');
    expect(resolveSupportedLocale('zh-Hant-TW')).toBe('zh-TW');
    expect(resolveSupportedLocale('zh-CN')).toBe('zh');
    expect(resolveSupportedLocale('id-ID')).toBe('id');
    expect(resolveSupportedLocale('pt-BR')).toBe('pt');
    expect(resolveSupportedLocale('ru')).toBeNull();
    expect(resolveSupportedLocale('ru-RU')).toBeNull();
    expect(resolveSupportedLocale('de-DE')).toBeNull();
    expect(isZhLocale('zh')).toBe(true);
    expect(isZhLocale('zh-TW')).toBe(true);
    expect(isZhLocale('ja')).toBe(false);
    expect(getBcp47Locale('zh-TW')).toBe('zh-TW');
    expect(getBcp47Locale('id')).toBe('id-ID');
    expect(getBcp47Locale('ru')).toBe('en-US');
  });

  it('infers folder file types from deterministic ID suffixes and all 9 locales folder titles', () => {
    expect(inferFolderFileType('Bab & Naskah', 'proj-123-draft-folder')).toBe('draft');
    expect(inferFolderFileType('Skenario', 'proj-123-script-folder')).toBe('script');
    expect(inferFolderFileType('Bahan', 'proj-123-material-folder')).toBe('snippet');
    expect(inferFolderFileType('Custom Folder', 'custom-id', 'script')).toBe('script');

    const titleCases: ReadonlyArray<readonly [string, string]> = [
      // zh / zh-TW
      ['设定', 'lore'], ['設定', 'lore'], ['角色', 'character'], ['人物', 'character'],
      ['大纲', 'outline'], ['大綱', 'outline'], ['构思', 'outline'], ['構思', 'outline'],
      ['分集大纲', 'outline'], ['分集大綱', 'outline'], ['素材', 'snippet'],
      ['正文', 'draft'], ['剧本', 'script'], ['劇本', 'script'],
      // en (both World Building and Worldbuilding)
      ['World Building', 'lore'], ['Worldbuilding', 'lore'], ['Characters', 'character'],
      ['Outlines', 'outline'], ['Concept', 'outline'], ['Episode Outlines', 'outline'],
      ['Materials', 'snippet'], ['Drafts', 'draft'], ['Scripts', 'script'],
      // id (both Bahan and Referensi)
      ['Dunia Cerita', 'lore'], ['Karakter', 'character'], ['Kerangka', 'outline'],
      ['Konsep', 'outline'], ['Kerangka Episode', 'outline'], ['Bahan', 'snippet'],
      ['Referensi', 'snippet'], ['Naskah', 'draft'], ['Skrip', 'script'],
      // pt
      ['Construção de mundo', 'lore'], ['Personagens', 'character'], ['Esboços', 'outline'],
      ['Conceito', 'outline'], ['Esboços de episódios', 'outline'], ['Materiais', 'snippet'],
      ['Manuscritos', 'draft'], ['Roteiros', 'script'],
      // es
      ['Construcción de mundo', 'lore'], ['Personajes', 'character'], ['Esquemas', 'outline'],
      ['Concepto', 'outline'], ['Esquemas de episodios', 'outline'], ['Materiales', 'snippet'],
      ['Guiones', 'script'],
      // ja
      ['世界観設定', 'lore'], ['キャラクター', 'character'], ['アウトライン', 'outline'],
      ['構想', 'outline'], ['各話構成', 'outline'], ['資料', 'snippet'],
      ['下書き', 'draft'], ['脚本', 'script'],
      // ko
      ['세계관', 'lore'], ['등장인물', 'character'], ['개요', 'outline'],
      ['구상', 'outline'], ['회차별 개요', 'outline'], ['자료', 'snippet'],
      ['초고', 'draft'], ['대본', 'script'],
      // vi
      ['Thiết lập thế giới', 'lore'], ['Nhân vật', 'character'], ['Dàn ý', 'outline'],
      ['Ý tưởng', 'outline'], ['Dàn ý từng tập', 'outline'], ['Tư liệu', 'snippet'],
      ['Bản thảo', 'draft'], ['Kịch bản', 'script'],
    ];

    for (const [title, expectedType] of titleCases) {
      expect(FOLDER_TYPE_MAP[title], `FOLDER_TYPE_MAP["${title}"]`).toBe(expectedType);
      expect(inferFolderFileType(title), `inferFolderFileType("${title}")`).toBe(expectedType);
    }

    for (const materialFolder of ['素材', 'Materials', 'Material', 'Bahan', 'Referensi', 'Materiais', 'Materiales', '資料', '자료', 'Tư liệu']) {
      expect(MATERIAL_FOLDER_NAMES).toContain(materialFolder);
    }
  });

  it('splits multilingual chapters (Indonesian, Spanish, Russian, Korean, Japanese, Bengali)', () => {
    const body = 'Lorem ipsum dolor sit amet, consectetur adipiscing elit. '.repeat(4);
    const idText = `Bab 1: Awal\n${body}\n\nBab 2: Hujan\n${body}`;
    expect(truncateNovelText(idText, 1).totalChapters).toBe(2);

    const esText = `Capítulo 1: El comienzo\n${body}\n\nCapítulo 2: El regreso\n${body}`;
    expect(truncateNovelText(esText, 1).totalChapters).toBe(2);

    const koText = `제1장 첫날\n${body}\n\n제2장 비밀\n${body}`;
    expect(truncateNovelText(koText, 1).totalChapters).toBe(2);

    const jaText = `第1話 始まりの朝\n${body}\n\n第2話 約束\n${body}`;
    expect(truncateNovelText(jaText, 1).totalChapters).toBe(2);

    const bnText = `পর্ব ১: প্রথম দিন\n${body}\n\nপর্ব ২: দ্বিতীয় দিন\n${body}`;
    expect(truncateNovelText(bnText, 1).totalChapters).toBe(2);

    const ruText = `Глава 1: Начало\n${body}\n\nГлава 2: Продолжение\n${body}`;
    expect(truncateNovelText(ruText, 1).totalChapters).toBe(2);
  });

  it('localizes legacy Chinese persisted thinking truncation markers on non-Chinese UI', () => {
    const prevLang = i18n.language;
    try {
      Object.defineProperty(i18n, 'language', { value: 'id', configurable: true });
      Object.defineProperty(i18n, 'resolvedLanguage', { value: 'id', configurable: true });
      const cleaned = sanitizeThinkingForDisplay(
        'Checking plot continuity.\n…（思考过程过长，已截断保存）',
        (k) => k,
      );
      expect(cleaned).toContain('proses berpikir dipersingkat untuk penyimpanan');
      expect(cleaned).not.toContain('思考过程过长');
    } finally {
      Object.defineProperty(i18n, 'language', { value: prevLang, configurable: true });
      Object.defineProperty(i18n, 'resolvedLanguage', { value: prevLang, configurable: true });
    }
  });
});
