import type { FileKind } from "./api";

export type Filter = "All" | "Images" | "Videos" | "Audio" | "Documents";

export const FILTERS: Record<Filter, FileKind[]> = {
  All: [],
  Images: ["image"],
  Videos: ["video"],
  Audio: ["audio"],
  Documents: ["text", "application"],
};

export const FILTER_NAMES = Object.keys(FILTERS) as Filter[];
