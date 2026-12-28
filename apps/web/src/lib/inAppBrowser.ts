import { toast } from "./toast";

// Product tokens that apps add to the user agent of the pages they embed, plus
// Android WebView's own "; wv" marker. Standalone browsers send none of these
// (QQ Browser sends "MQQBrowser/", not "QQ/").
const IN_APP_USER_AGENT =
  /MicroMessenger|\bQQ\/|Weibo|AlipayClient|DingTalk|\bLark\/|Feishu|aweme|BytedanceWebview|NewsArticle|xhsdiscover|\bFBA[NV]\/|Instagram|\bLine\/|KAKAOTALK|\bZalo\b|; wv\)/i;

/** Whether the page runs in a browser embedded in another app, judged by its user agent. */
export function isInAppBrowser(userAgent: string = navigator.userAgent): boolean {
  return IN_APP_USER_AGENT.test(userAgent);
}

/**
 * Tell the author what happened after an export was handed to the browser.
 *
 * Browsers embedded in other apps often drop or blank the file, and the page
 * cannot see that. There the author gets the way out instead of a success claim.
 */
export function notifyExportStarted(
  t: (key: string) => string,
  successMessage?: string,
): void {
  if (isInAppBrowser()) {
    toast.info(t("common:exportInAppBrowserHint"), { long: true });
  } else if (successMessage) {
    toast.success(successMessage);
  }
}
