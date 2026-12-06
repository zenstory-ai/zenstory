import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EditorFolderState } from "../EditorEmptyStates";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}));

describe("EditorFolderState 9-locale folder inference", () => {
  it.each([
    ["proj-1-lore-folder", "Custom World", false, "lore", "editor:fileTree.newLore"],
    ["proj-1-character-folder", "Custom Cast", false, "character", "editor:fileTree.newCharacter"],
    ["proj-1-material-folder", "Custom Refs", false, "snippet", "editor:fileTree.newSnippet"],
    ["custom-id-1", "Worldbuilding", false, "lore", "editor:fileTree.newLore"],
    ["custom-id-2", "Referensi", false, "snippet", "editor:fileTree.newSnippet"],
    ["custom-id-3", "世界観設定", false, "lore", "editor:fileTree.newLore"],
    ["custom-id-4", "등장인물", false, "character", "editor:fileTree.newCharacter"],
    ["custom-id-5", "Tư liệu", false, "snippet", "editor:fileTree.newSnippet"],
    ["custom-id-6", "Roteiros", true, "script", "editor:fileTree.newScript"],
    ["custom-id-7", "Guiones", true, "script", "editor:fileTree.newScript"],
    ["custom-id-8", "Unknown Custom Folder", true, "script", "editor:fileTree.newScript"],
    ["custom-id-9", "Unknown Custom Folder", false, "draft", "editor:fileTree.newDraft"],
  ] as const)(
    "resolves folderId=%s title=%s (screenplay=%s) to %s",
    (folderId, folderTitle, isScreenplay, expectedType, expectedLabel) => {
      const onCreateInFolder = vi.fn();
      render(
        <EditorFolderState
          folderId={folderId}
          folderTitle={folderTitle}
          isScreenplay={isScreenplay}
          isMobile={false}
          isCreating={null}
          onCreateInFolder={onCreateInFolder}
        />,
      );

      const createBtn = screen.getByTestId("folder-empty-create-button");
      expect(createBtn).toHaveTextContent(expectedLabel);
      fireEvent.click(createBtn);
      expect(onCreateInFolder).toHaveBeenCalledWith(expectedType, folderId);
    },
  );
});
