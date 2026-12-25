import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type FileDetails } from "../api";
import { count, formatBytes, formatDate } from "../format";
import { linkTo, type Page } from "../route";
import { DeleteDialog, ErrorMessage } from "./common";
import { Dialog } from "./Dialog";
import { Icon } from "./Icon";

interface Props {
  id: string;
  page: Page;
  siblings: string[];
}

function open(page: Page, id?: string) {
  window.location.hash = linkTo(page, id);
}

export function Viewer({ id, page, siblings }: Props) {
  const file = useQuery({ queryKey: ["file", id], queryFn: () => api.file(id) });
  const [showDetails, setShowDetails] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const position = siblings.indexOf(id);
  const previous = position > 0 ? siblings[position - 1] : undefined;
  const next = position >= 0 ? siblings[position + 1] : undefined;
  const close = () => {
    open(page);
  };

  useEffect(() => {
    if (deleting) return;
    const step = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLMediaElement) return; // arrow keys seek there
      if (event.key === "ArrowLeft" && previous) open(page, previous);
      if (event.key === "ArrowRight" && next) open(page, next);
    };
    window.addEventListener("keydown", step);
    return () => {
      window.removeEventListener("keydown", step);
    };
  }, [deleting, page, previous, next]);

  return (
    <Dialog title={file.data?.name ?? "File"} className="viewer" onClose={close}>
      <div className="viewer-layout">
        <header>
          <h2>{file.data?.name}</h2>
          {file.data && (
            <>
              <button
                aria-expanded={showDetails}
                onClick={() => {
                  setShowDetails(!showDetails);
                }}
              >
                <Icon name="info" />
                Details
              </button>
              <a className="button" href={api.downloadUrl(id)} download>
                <Icon name="download" />
                Download
              </a>
              <button
                onClick={() => {
                  setDeleting(true);
                }}
              >
                <Icon name="trash" />
                Delete
              </button>
            </>
          )}
          <button autoFocus onClick={close}>
            <Icon name="close" />
            Close
          </button>
        </header>
        <div className="stage">
          {file.error && <ErrorMessage error={file.error} />}
          {file.data && <Content key={id} file={file.data} />}
          {previous && (
            <a className="step back" href={linkTo(page, previous)} aria-label="Previous">
              <Icon name="back" />
            </a>
          )}
          {next && (
            <a className="step forward" href={linkTo(page, next)} aria-label="Next">
              <Icon name="forward" />
            </a>
          )}
        </div>
        {showDetails && file.data && <Details file={file.data} />}
      </div>
      {deleting && file.data && (
        <DeleteDialog
          file={file.data}
          onClose={() => {
            setDeleting(false);
          }}
          onDeleted={close}
        />
      )}
    </Dialog>
  );
}

function Content({ file }: { file: FileDetails }) {
  const [failed, setFailed] = useState(false);
  const source = api.viewUrl(file.id);
  const onError = () => {
    setFailed(true);
  };
  const [kind] = file.mime_type.split("/");
  if (failed) {
    return <p>This file could not be shown here. Your browser may not support its format.</p>;
  }
  if (kind === "image") return <img src={source} alt={file.name} onError={onError} />;
  if (kind === "video") {
    return (
      <video
        src={source}
        poster={api.thumbUrl(file.id)}
        controls
        preload="metadata"
        aria-label={file.name}
        onError={onError}
      />
    );
  }
  if (kind === "audio") return <audio src={source} controls onError={onError} />;
  if (file.mime_type === "application/pdf" || file.mime_type === "text/plain") {
    return <iframe src={source} title={file.name} />;
  }
  return <p>There is no preview for this type of file. You can download it.</p>;
}

function Details({ file }: { file: FileDetails }) {
  const { layout } = file;
  return (
    <aside aria-label="Details">
      <dl>
        <dt>Size</dt>
        <dd>{formatBytes(file.size)}</dd>
        <dt>Type</dt>
        <dd>{file.mime_type}</dd>
        <dt>Added</dt>
        <dd>{formatDate(file.created_at)}</dd>
        <dt>Encrypted</dt>
        <dd>{file.encrypted ? "Yes" : "No"}</dd>
        <dt>Copies</dt>
        <dd>
          {file.copies} of {file.wanted_copies}
        </dd>
        <dt>Stored</dt>
        <dd>{layout.length === 1 ? "Whole" : `Split into ${count(layout.length, "part")}`}</dd>
        <dt>SHA-256</dt>
        <dd className="hash">{file.sha256}</dd>
      </dl>
      <table>
        <thead>
          <tr>
            <th>Part</th>
            <th className="number">Size</th>
            <th>Accounts</th>
          </tr>
        </thead>
        <tbody>
          {layout.map((part, index) => (
            <tr key={part.offset}>
              <td>{index + 1}</td>
              <td className="number">{formatBytes(part.size)}</td>
              <td>{part.accounts.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </aside>
  );
}
