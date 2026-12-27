import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type FileSummary } from "../api";
import { count, formatBytes, formatDate } from "../format";
import { FILTER_NAMES, FILTERS, type Filter } from "../kinds";
import { linkTo } from "../route";
import { DeleteDialog, ErrorMessage, Thumbnail } from "./common";
import { Icon } from "./Icon";
import { Viewer } from "./Viewer";

const PAGE_SIZE = 50;

export interface FilesQuery {
  text: string;
  filter: Filter;
  page: number;
}

interface Props {
  openFile: string | null;
  query: FilesQuery;
  onQuery: (query: FilesQuery) => void;
}

export function Files({ openFile, query, onQuery }: Props) {
  const { text, filter, page } = query;
  const search = useDebounced(text.trim(), 250);
  const setPage = (page: number) => {
    onQuery({ ...query, page });
  };
  const [deleting, setDeleting] = useState<FileSummary | null>(null);
  const files = useQuery({
    queryKey: ["files", "list", search, filter, page],
    queryFn: () =>
      api.files({ search, types: FILTERS[filter], offset: page * PAGE_SIZE, limit: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  const { items = [], total = 0 } = files.data ?? {};
  const lastPage = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
  // Deleting the only file on the last page would otherwise leave an empty one.
  const pastEnd = files.data && !files.isPlaceholderData && page > lastPage;
  useEffect(() => {
    if (pastEnd) onQuery({ ...query, page: lastPage });
  }, [pastEnd, lastPage, query, onQuery]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Files</h1>
          {files.data && <p className="muted">{count(total, "file")}</p>}
        </div>
        <div className="segmented" role="group" aria-label="File type">
          {FILTER_NAMES.map((label) => (
            <button
              key={label}
              aria-pressed={label === filter}
              onClick={() => {
                onQuery({ ...query, filter: label, page: 0 });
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
              <th className="wide number">Size</th>
              <th className="wide">Added</th>
              <th className="wide">Stored in</th>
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
                    <span>
                      {file.name}
                      <small>{formatBytes(file.size)}</small>
                    </span>
                  </a>
                </td>
                <td className="wide number">{formatBytes(file.size)}</td>
                <td className="wide">{formatDate(file.created_at)}</td>
                <td className="wide">
                  <Copies file={file} />
                </td>
                <td className="row-actions">
                  <a
                    className="button round"
                    href={api.downloadUrl(file.id)}
                    aria-label={`Download ${file.name}`}
                    download
                  >
                    <Icon name="download" />
                  </a>
                  <button
                    className="round"
                    aria-label={`Delete ${file.name}`}
                    onClick={() => {
                      setDeleting(file);
                    }}
                  >
                    <Icon name="trash" />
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

function Copies({ file }: { file: FileSummary }) {
  const { copies, wanted_copies: wanted, accounts, encrypted } = file;
  return (
    <div className="copies">
      {accounts.map((name) => (
        <span key={name} className="chip">
          {name}
        </span>
      ))}
      {encrypted && (
        <span className="chip dark">
          <Icon name="lock" />
          Encrypted
        </span>
      )}
      {copies < wanted && (
        <span className="warning">
          ⚠ {copies} of {wanted} copies
        </span>
      )}
    </div>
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
