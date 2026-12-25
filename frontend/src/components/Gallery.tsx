import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type FileKind } from "../api";
import { count } from "../format";
import { linkTo } from "../route";
import { ErrorMessage, Thumbnail } from "./common";
import { Icon } from "./Icon";
import { Viewer } from "./Viewer";

const PAGE_SIZE = 60;

const FILTERS: [string, FileKind[]][] = [
  ["Everything", ["image", "video"]],
  ["Photos", ["image"]],
  ["Videos", ["video"]],
];

/** Loads thumbnails only; the full file is fetched when it is opened. */
export function Gallery({ openFile }: { openFile: string | null }) {
  const [filter, setFilter] = useState("Everything");
  const types = FILTERS.find(([label]) => label === filter)?.[1] ?? [];
  const pages = useInfiniteQuery({
    queryKey: ["files", "gallery", filter],
    queryFn: ({ pageParam }) => api.files({ types, offset: pageParam, limit: PAGE_SIZE }),
    initialPageParam: 0,
    getNextPageParam: (last, _all, offset) =>
      offset + PAGE_SIZE < last.total ? offset + PAGE_SIZE : undefined,
  });
  const total = pages.data?.pages[0]?.total;
  const files = pages.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Gallery</h1>
          {total !== undefined && (
            <p className="muted">{count(total, "photo or video", "photos and videos")}</p>
          )}
        </div>
        <div className="segmented" role="group" aria-label="Show">
          {FILTERS.map(([label]) => (
            <button
              key={label}
              aria-pressed={label === filter}
              onClick={() => {
                setFilter(label);
              }}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {pages.error && <ErrorMessage error={pages.error} />}
      {pages.isPending && <p className="muted">Loading…</p>}
      {pages.data && files.length === 0 && (
        <p className="empty">Nothing here yet. Drop photos or videos anywhere to upload them.</p>
      )}
      <ul className="gallery">
        {files.map((file) => (
          <li key={file.id}>
            <a href={linkTo("gallery", file.id)} aria-label={file.name} title={file.name}>
              <Thumbnail file={file} />
              {file.mime_type.startsWith("video/") && (
                <span className="play" aria-hidden="true">
                  <Icon name="play" />
                </span>
              )}
            </a>
          </li>
        ))}
      </ul>
      {pages.hasNextPage && (
        <div className="pager">
          <button
            disabled={pages.isFetchingNextPage}
            onClick={() => {
              void pages.fetchNextPage();
            }}
          >
            {pages.isFetchingNextPage ? "Loading…" : "Show more"}
          </button>
        </div>
      )}
      {openFile && <Viewer id={openFile} page="gallery" siblings={files.map((file) => file.id)} />}
    </>
  );
}
