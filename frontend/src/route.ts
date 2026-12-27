import { useSyncExternalStore } from "react";

const PAGES = ["dashboard", "files", "gallery", "accounts"] as const;

export type Page = (typeof PAGES)[number];

function subscribe(listener: () => void) {
  window.addEventListener("hashchange", listener);
  return () => {
    window.removeEventListener("hashchange", listener);
  };
}

/** The address looks like #/gallery/<open file>, so the back button closes the viewer. */
export function useRoute(): { page: Page; openFile: string | null } {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  const [, page, openFile] = hash.split("/");
  return {
    page: PAGES.find((known) => known === page) ?? "dashboard",
    openFile: openFile ?? null,
  };
}

export function linkTo(page: Page, file?: string): string {
  return file ? `#/${page}/${file}` : `#/${page}`;
}
