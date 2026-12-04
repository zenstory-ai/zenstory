/**
 * Shared lazy loader for `diffReview` and `rebaseLocalEdits` (which depend on
 * `diff-match-patch`, ~80 KB rendered / ~19 KB minified).
 *
 * Loading these modules on demand keeps `utils-vendor` (`diff-match-patch`) and
 * `diffReview` out of the initial `ProjectEditor` bundle for the 99.9% of
 * sessions that never enter 409 conflict resolution.
 */

export type DiffReviewModule = typeof import('./diffReview');
export type RebaseLocalEditsModule = typeof import('./rebaseLocalEdits');

let cachedDiffReviewModule: DiffReviewModule | null = null;
let diffReviewModulePromise: Promise<DiffReviewModule> | null = null;

let cachedRebaseModule: RebaseLocalEditsModule | null = null;
let rebaseModulePromise: Promise<RebaseLocalEditsModule> | null = null;

export function getCachedDiffReviewModule(): DiffReviewModule | null {
  return cachedDiffReviewModule;
}

export function getCachedRebaseLocalEditsModule(): RebaseLocalEditsModule | null {
  return cachedRebaseModule;
}

export function loadDiffReviewModule(): Promise<DiffReviewModule> {
  if (cachedDiffReviewModule) {
    return Promise.resolve(cachedDiffReviewModule);
  }
  if (!diffReviewModulePromise) {
    diffReviewModulePromise = import('./diffReview')
      .then((mod) => {
        cachedDiffReviewModule = mod;
        return mod;
      })
      .catch((err) => {
        diffReviewModulePromise = null;
        throw err;
      });
  }
  return diffReviewModulePromise;
}

export function loadRebaseLocalEditsModule(): Promise<RebaseLocalEditsModule> {
  if (cachedRebaseModule) {
    return Promise.resolve(cachedRebaseModule);
  }
  if (!rebaseModulePromise) {
    rebaseModulePromise = Promise.all([
      import('./rebaseLocalEdits'),
      loadDiffReviewModule(),
    ])
      .then(([rebaseMod]) => {
        cachedRebaseModule = rebaseMod;
        return rebaseMod;
      })
      .catch((err) => {
        rebaseModulePromise = null;
        throw err;
      });
  }
  return rebaseModulePromise;
}
