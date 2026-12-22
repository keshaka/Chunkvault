import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type FileKind, type FileSummary } from "../api";
import { count, formatBytes, formatDate } from "../format";
import { linkTo } from "../route";
import { DeleteDialog, ErrorMessage, Thumbnail } from "./common";
import { Viewer } from "./Viewer";

const PAGE_SIZE = 50;

const FILTERS: [string, FileKind[]][] = [
  ["All", []],
  ["Images", ["image"]],
  ["Videos", ["video"]],
  ["Audio", ["audio"]],
  ["Documents", ["text", "application"]],
];

export function Files({ openFile }: { openFile: string | null }) {
  const [text, setText] = useState("");
  const search = useDebounced(text.trim(), 250);
  const [filter, setFilter] = useState("All");
  const [page, setPage] = useState(0);
  const [deleting, setDeleting] = useState<FileSummary | null>(null);
  const types = FILTERS.find(([label]) => label === filter)?.[1] ?? [];
  const files = useQuery({
    queryKey: ["files", "list", search, filter, page],
    queryFn: () => api.files({ search, types, offset: page * PAGE_SIZE, limit: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  const { items = [], total = 0 } = files.data ?? {};
  const lastPage = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
  // Deleting the only file on the last page would otherwise leave an empty one.
  if (files.data && !files.isPlaceholderData && page > lastPage) setPage(lastPage);

  return (
    <>
      <div className="filters">
        <input
          type="search"
          placeholder="Search by name"
          aria-label="Search by name"
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setPage(0);
          }}
        />
        <div className="segmented" role="group" aria-label="File type">
          {FILTERS.map(([label]) => (
            <button
              key={label}
              aria-pressed={label === filter}
              onClick={() => {
                setFilter(label);
                setPage(0);
              }}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {files.error && <ErrorMessage error={files.error} />}
      {files.isPending && <p className="muted">Loading…</p>}
      {files.data && total === 0 && (
        <p className="empty">
          {search || filter !== "All"
            ? "No files match."
            : "No files yet. Drop some anywhere on this page to upload them."}
        </p>
      )}
      {items.length > 0 && (
        <table className="files">
          <thead>
            <tr>
              <th>Name</th>
              <th className="number">Size</th>
              <th className="wide">Added</th>
              <th className="wide">Copies</th>
              <th>
                <span className="hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((file) => (
              <tr key={file.id}>
                <td>
                  <a className="file-name" href={linkTo("files", file.id)}>
                    <Thumbnail file={file} />
                    <span>{file.name}</span>
                  </a>
                </td>
                <td className="number">{formatBytes(file.size)}</td>
                <td className="wide">{formatDate(file.created_at)}</td>
                <td className="wide">
                  <Copies file={file} />
                </td>
                <td className="row-actions">
                  <a
                    className="button"
                    href={api.downloadUrl(file.id)}
                    aria-label={`Download ${file.name}`}
                    download
                  >
                    Download
                  </a>
                  <button
                    aria-label={`Delete ${file.name}`}
                    onClick={() => {
                      setDeleting(file);
                    }}
                  >
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {total > PAGE_SIZE && (
        <div className="pager">
          <button
            disabled={page === 0}
            onClick={() => {
              setPage(page - 1);
            }}
          >
            Previous
          </button>
          <span className="muted">
            Page {page + 1} of {lastPage + 1} · {count(total, "file")}
          </span>
          <button
            disabled={page >= lastPage}
            onClick={() => {
              setPage(page + 1);
            }}
          >
            Next
          </button>
        </div>
      )}
      {deleting && (
        <DeleteDialog
          file={deleting}
          onClose={() => {
            setDeleting(null);
          }}
        />
      )}
      {openFile && <Viewer id={openFile} page="files" siblings={items.map((file) => file.id)} />}
    </>
  );
}

export function Copies({ file }: { file: FileSummary }) {
  const { copies, wanted_copies: wanted, accounts, encrypted } = file;
  return (
    <span title={`Stored in ${accounts.join(", ")}`}>
      {copies < wanted ? (
        <span className="warning">
          ⚠ {copies} of {wanted}
        </span>
      ) : (
        copies
      )}
      {encrypted && <span className="muted"> · encrypted</span>}
    </span>
  );
}

function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => {
      setSettled(value);
    }, ms);
    return () => {
      clearTimeout(timer);
    };
  }, [value, ms]);
  return settled;
}
