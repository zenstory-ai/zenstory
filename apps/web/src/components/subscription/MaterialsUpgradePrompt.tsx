import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { UpgradePromptModal } from "./UpgradePromptModal";
import { RedeemCodeModal } from "./RedeemCodeModal";
import { Button } from "../ui/Button";
import { useIsMobile } from "../../hooks/useMediaQuery";
import { getUpgradePromptDefinition } from "../../config/upgradeExperience";
import { useProMaterialDecompositionsLimit } from "../../hooks/useProMaterialDecompositionsLimit";
import { useMaterialsCheckoutUnavailableText, useMaterialsProEntry } from "../../hooks/useMaterialsProEntry";
import { subscriptionApi, subscriptionQueryKeys } from "../../lib/subscriptionApi";
import { formatBeijingPeriodDate } from "../../lib/dateUtils";

const materialUploadUpgradePrompt = getUpgradePromptDefinition("material_upload_quota_blocked");

/** Paywall body copy; the monthly number comes from the Pro plan catalog, never a constant. */
function useMaterialsUploadDescription(enabled = true): string {
  const { t } = useTranslation(["materials"]);
  const limit = useProMaterialDecompositionsLimit(enabled);
  return limit === null
    ? t("materials:quota.uploadDescriptionNoLimit", {
        defaultValue: "免费版不含素材库，开通 Pro 后即可使用。",
      })
    : t("materials:quota.uploadDescription", {
        defaultValue: "免费版不含素材库。开通 Pro 后，每月可拆解 {{limit}} 次。",
        limit,
      });
}

/**
 * What a paid author can do when the materials paywall still shows up for them: once
 * this month's breakdowns are used up, say when they come back (Beijing month start).
 * Without that fact the generic paid sentence of UpgradePromptModal stays.
 */
function useMaterialsPaidDescription(enabled: boolean): string | undefined {
  const { t } = useTranslation(["materials"]);
  const { data: quota } = useQuery({
    queryKey: subscriptionQueryKeys.quota(),
    queryFn: () => subscriptionApi.getQuota(),
    enabled,
  });
  const decompositions = quota?.material_decompositions;
  if (!decompositions || decompositions.limit <= 0 || decompositions.used < decompositions.limit) {
    return undefined;
  }
  return t("materials:quotaExhausted", {
    defaultValue: "本月 {{limit}} 次拆解已用完，将于 {{resetAt}} 恢复。已拆好的内容仍可查看和引用。",
    limit: decompositions.limit,
    resetAt: decompositions.reset_at
      ? formatBeijingPeriodDate(decompositions.reset_at)
      : t("materials:quotaResetFallback", { defaultValue: "下月 1 日" }),
  });
}

interface MaterialsUpgradePromptModalProps {
  open: boolean;
  onClose: () => void;
  source?: string;
}

/** The materials-library paywall modal (shared by the materials page, sidebar and detail page). */
export function MaterialsUpgradePromptModal({
  open,
  onClose,
  source = materialUploadUpgradePrompt.source,
}: MaterialsUpgradePromptModalProps) {
  const { t, i18n } = useTranslation(["materials"]);
  const [redeemOpen, setRedeemOpen] = useState(false);
  const description = useMaterialsUploadDescription(open);
  const paidDescription = useMaterialsPaidDescription(open);
  const { checkoutOff, label } = useMaterialsProEntry(open);
  const checkoutUnavailable = useMaterialsCheckoutUnavailableText();

  return (
    <>
      <UpgradePromptModal
        open={open}
        onClose={onClose}
        promptId="material_upload_quota_blocked"
        source={source}
        primaryDestination={checkoutOff ? "redeem" : "billing"}
        title={t("materials:quota.uploadTitle", { defaultValue: "素材库是 Pro 功能" })}
        description={
          checkoutOff
            ? // CJK sentences join without a space; space-delimited scripts need one.
              [description, checkoutUnavailable].join(
                /^(?:zh|ja)/i.test(i18n?.language ?? "") ? "" : " ",
              )
            : description
        }
        paidDescription={paidDescription}
        primaryLabel={label}
        onPrimary={checkoutOff ? () => setRedeemOpen(true) : undefined}
        secondaryLabel={t("materials:quota.upgradeSecondary", { defaultValue: "查看套餐对比" })}
      />
      <RedeemCodeModal isOpen={redeemOpen} onClose={() => setRedeemOpen(false)} source={source} />
    </>
  );
}

interface MaterialsUpgradeNoticeProps {
  /** Analytics source for the upgrade funnel. */
  source: string;
  className?: string;
}

/**
 * Inline notice shown where paid materials would appear for a plan without
 * the materials library (instead of a "failed to load" error).
 */
export function MaterialsUpgradeNotice({ source, className = "" }: MaterialsUpgradeNoticeProps) {
  const { t } = useTranslation(["materials"]);
  const actionSize = useIsMobile() ? "touch" : "md";
  const [open, setOpen] = useState(false);
  const description = useMaterialsUploadDescription();
  const { label } = useMaterialsProEntry();

  return (
    <div className={`space-y-2 ${className}`} data-testid="materials-upgrade-notice">
      <p className="text-sm font-medium text-[hsl(var(--text-primary))]">
        {t("materials:quota.uploadTitle", { defaultValue: "素材库是 Pro 功能" })}
      </p>
      <p className="text-xs leading-5 text-[hsl(var(--text-secondary))]">{description}</p>
      <Button type="button" size={actionSize} onClick={() => setOpen(true)}>
        {label}
      </Button>
      <MaterialsUpgradePromptModal open={open} onClose={() => setOpen(false)} source={source} />
    </div>
  );
}
