import { useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, ImagePlus, Trash2 } from "lucide-react";

import Modal from "../ui/Modal";
import { Button } from "../ui/Button";
import { useIsMobile } from "../../hooks/useMediaQuery";
import { debugContext } from "../../lib/debugContext";
import { feedbackApi, type FeedbackSourcePage } from "../../lib/feedbackApi";
import { handleApiError } from "../../lib/errorHandler";
import { toast } from "../../lib/toast";
import { SUPPORT_EMAIL, SUPPORT_MAILTO } from "../../config/support";

interface FeedbackDialogProps {
  open: boolean;
  onClose: () => void;
  sourcePage: FeedbackSourcePage;
  sourceRoute?: string;
}

const MAX_ISSUE_LENGTH = 2000;
const MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024;
const ACCEPTED_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

/** The project of a `/project/:projectId` page path (query string included). */
const projectIdFromRoute = (route?: string) => route?.match(/^\/project\/([^/?#]+)/)?.[1];

export function FeedbackDialog({
  open,
  onClose,
  sourcePage,
  sourceRoute,
}: FeedbackDialogProps) {
  const { t } = useTranslation("common");
  const isMobile = useIsMobile();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [issueText, setIssueText] = useState("");
  const [screenshotFile, setScreenshotFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);

  const issueTextLength = issueText.trim().length;
  const issueCharsLeft = MAX_ISSUE_LENGTH - issueTextLength;
  const canSubmit = issueTextLength > 0 && issueCharsLeft >= 0 && !isSubmitting;

  const screenshotMeta = useMemo(() => {
    if (!screenshotFile) return null;
    return `${(screenshotFile.size / 1024 / 1024).toFixed(2)}MB`;
  }, [screenshotFile]);

  const debugSnapshot = useMemo(() => {
    if (!open) return null;
    const snapshot = debugContext.get();
    if (!snapshot) return null;
    if (!snapshot.trace_id && !snapshot.request_id && !snapshot.agent_run_id) return null;
    return snapshot;
  }, [open]);

  useEffect(() => {
    return () => {
      if (previewUrl) {
        URL.revokeObjectURL(previewUrl);
      }
    };
  }, [previewUrl]);

  const resetForm = () => {
    setIssueText("");
    setScreenshotFile(null);
    setValidationError(null);
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
    setPreviewUrl(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const closeDialog = (force = false) => {
    if (isSubmitting && !force) return;
    resetForm();
    onClose();
  };

  const handleSelectFile = (file: File) => {
    if (!ACCEPTED_IMAGE_TYPES.includes(file.type)) {
      setValidationError(t("feedback.invalidImageType", "请上传 PNG/JPG/WEBP 图片"));
      return;
    }
    if (file.size > MAX_SCREENSHOT_BYTES) {
      setValidationError(t("feedback.invalidImageSize", "截图大小不能超过 5MB"));
      return;
    }

    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
    setScreenshotFile(file);
    setPreviewUrl(URL.createObjectURL(file));
    setValidationError(null);
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    handleSelectFile(file);
  };

  const handleRemoveScreenshot = () => {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
    setScreenshotFile(null);
    setPreviewUrl(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const handleSubmit = async () => {
    const normalizedIssue = issueText.trim();
    if (!normalizedIssue) {
      setValidationError(t("feedback.issueRequired", "请先填写问题描述"));
      return;
    }

    if (normalizedIssue.length > MAX_ISSUE_LENGTH) {
      setValidationError(t("feedback.issueTooLong", "问题描述不能超过 2000 字"));
      return;
    }

    setValidationError(null);
    setIsSubmitting(true);
    try {
      const submitPayload: Parameters<typeof feedbackApi.submit>[0] = {
        issueText: normalizedIssue,
        sourcePage,
        sourceRoute,
        screenshot: screenshotFile,
      };

      // The snapshot is the last AI round of this tab, possibly from another project. The page
      // decides the project; the run ID stays as a lead and resolves to its own project.
      const projectId = projectIdFromRoute(sourceRoute) ?? debugSnapshot?.project_id;
      if (debugSnapshot || projectId) {
        submitPayload.debugContext = {
          trace_id: debugSnapshot?.trace_id,
          request_id: debugSnapshot?.request_id,
          agent_run_id: debugSnapshot?.agent_run_id,
          project_id: projectId,
          agent_session_id: debugSnapshot?.agent_session_id ?? null,
        };
      }

      await feedbackApi.submit(submitPayload);
      toast.success(t("feedback.submitSuccess", "感谢反馈，我们已收到。"));
      closeDialog(true);
    } catch (error) {
      toast.error(handleApiError(error));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => closeDialog()}
      title={t("feedback.title", "反馈问题")}
      description={t(
        "feedback.description",
        "遇到问题或有改进建议？告诉我们。"
      )}
      size="lg"
      showCloseButton={!isSubmitting}
      closeOnBackdropClick={!isSubmitting}
      closeOnEscape={!isSubmitting}
      footer={
        <>
          <Button
            type="button"
            variant="ghost"
            size="touch"
            onClick={() => closeDialog()}
            disabled={isSubmitting}
          >
            {t("cancel", "取消")}
          </Button>
          <Button
            type="button"
            size="touch"
            onClick={() => {
              void handleSubmit();
            }}
            disabled={!canSubmit}
            title={
              !isSubmitting && issueTextLength === 0
                ? t("feedback.issueRequired", "请先填写问题描述")
                : !isSubmitting && issueCharsLeft < 0
                  ? t("feedback.issueTooLong", "问题描述不能超过 2000 字")
                  : undefined
            }
            isLoading={isSubmitting}
            loadingText={t("feedback.submitting", "提交中…")}
          >
            {t("feedback.submit", "提交反馈")}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label
            htmlFor="feedback-issue-text"
            className="mb-2 block text-sm font-medium text-[hsl(var(--text-primary))]"
          >
            {t("feedback.issueLabel", "问题描述")}
            <span className="ml-1 text-[hsl(var(--error-text))]">*</span>
          </label>
          <textarea
            id="feedback-issue-text"
            data-modal-autofocus
            className="input min-h-[140px] resize-y"
            placeholder={t(
              "feedback.issuePlaceholder",
              "说说遇到了什么，或者希望哪里更好用。一句话也可以。"
            )}
            value={issueText}
            maxLength={MAX_ISSUE_LENGTH}
            disabled={isSubmitting}
            onChange={(event) => {
              setIssueText(event.target.value);
              if (validationError) {
                setValidationError(null);
              }
            }}
          />
          <div className="mt-2 flex items-center justify-between text-xs text-[hsl(var(--text-secondary))]">
            <span>{t("feedback.issueHint", "最多 {{max}} 字", { max: MAX_ISSUE_LENGTH })}</span>
            <span
              className={
                issueCharsLeft < 0 ? "text-[hsl(var(--error-text))]" : "text-[hsl(var(--text-secondary))]"
              }
            >
              {issueTextLength}/{MAX_ISSUE_LENGTH}
            </span>
          </div>
        </div>

        <div>
          <p className="mb-2 text-sm font-medium text-[hsl(var(--text-primary))]">
            {t("feedback.screenshotLabel", "截图（可选）")}
          </p>
          <p className="mb-3 text-xs text-[hsl(var(--text-secondary))]">
            {t("feedback.screenshotHint", "支持 PNG / JPG / WEBP，最大 5MB")}
          </p>

          <input
            ref={fileInputRef}
            type="file"
            accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
            className="hidden"
            onChange={handleFileChange}
            disabled={isSubmitting}
          />

          {!screenshotFile && (
            <button
              type="button"
              className="w-full rounded-xl border border-dashed border-[hsl(var(--border-color))] bg-[hsl(var(--bg-tertiary)/0.45)] px-4 py-6 text-sm text-[hsl(var(--text-secondary))] transition-colors hover:border-[hsl(var(--accent-primary)/0.45)] hover:text-[hsl(var(--text-primary))]"
              onClick={() => fileInputRef.current?.click()}
              disabled={isSubmitting}
            >
              <span className="flex items-center justify-center gap-2">
                <ImagePlus size={16} />
                {t("feedback.uploadAction", "上传截图")}
              </span>
            </button>
          )}

          {screenshotFile && (
            <div className="rounded-xl border border-[hsl(var(--border-color))] bg-[hsl(var(--bg-tertiary)/0.35)] p-3">
              {previewUrl && (
                <img
                  src={previewUrl}
                  alt={t("feedback.previewAlt", "反馈截图预览")}
                  className="mb-3 max-h-64 w-full rounded-lg border border-[hsl(var(--border-color))] object-contain bg-[hsl(var(--bg-primary))]"
                />
              )}
              <div className="flex items-center justify-between gap-3 text-sm">
                <div className="min-w-0">
                  <p className="truncate text-[hsl(var(--text-primary))]">{screenshotFile.name}</p>
                  {screenshotMeta && (
                    <p className="text-xs text-[hsl(var(--text-secondary))]">{screenshotMeta}</p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="ghost"
                    size={isMobile ? "touch" : "sm"}
                    onClick={() => fileInputRef.current?.click()}
                    disabled={isSubmitting}
                  >
                    {t("feedback.replaceAction", "更换")}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size={isMobile ? "touch" : "sm"}
                    className="text-[hsl(var(--error-text))] hover:text-[hsl(var(--error-text))]"
                    onClick={handleRemoveScreenshot}
                    disabled={isSubmitting}
                    leftIcon={<Trash2 size={14} />}
                  >
                    {t("feedback.removeAction", "移除")}
                  </Button>
                </div>
              </div>
            </div>
          )}
        </div>

        {validationError && (
          <div role="alert" className="flex items-start gap-2 rounded-xl border border-[hsl(var(--error)/0.28)] bg-[hsl(var(--error)/0.10)] px-3 py-2 text-sm text-[hsl(var(--error-text))]">
            <AlertCircle size={16} className="mt-0.5 shrink-0" />
            <span>{validationError}</span>
          </div>
        )}

        <p className="text-xs text-[hsl(var(--text-secondary))]" data-testid="feedback-support-email">
          {t("feedback.emailHint", "订阅、退款等账户问题也可以直接发邮件给客服：")}
          <a
            href={SUPPORT_MAILTO}
            className="text-[hsl(var(--accent-primary))] underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[hsl(var(--accent-primary)/0.6)] rounded"
          >
            {SUPPORT_EMAIL}
          </a>
        </p>
      </div>
    </Modal>
  );
}

export default FeedbackDialog;
