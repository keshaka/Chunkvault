import { useQueries, useQuery } from "@tanstack/react-query";
import { api, type Account } from "../api";
import { count, formatBytes } from "../format";
import { FILTERS, type Filter } from "../kinds";
import { linkTo } from "../route";
import { ErrorMessage, Meter, Thumbnail } from "./common";
import { DriveRack } from "./DriveRack";
import { Icon } from "./Icon";
import { NoAccounts } from "./NoAccounts";
import { useAccounts } from "./useAccounts";

interface Props {
  onUpload: () => void;
  onShowKind: (filter: Filter) => void;
}

export function Dashboard({ onUpload, onShowKind }: Props) {
  const accounts = useAccounts();
  if (accounts.error) return <ErrorMessage error={accounts.error} />;
  if (!accounts.data) return <p className="muted">Loading…</p>;
  if (accounts.data.length === 0) return <NoAccounts />;
  return (
    <>
      <Hero accounts={accounts.data} onUpload={onUpload} />
      <Folders onShowKind={onShowKind} />
    </>
  );
}

function Hero({ accounts, onUpload }: { accounts: Account[]; onUpload: () => void }) {
  const usable = accounts.filter((account) => account.healthy && account.connected);
  const sum = (key: "total_bytes" | "used_bytes" | "free_bytes") =>
    usable.reduce((total, account) => total + account[key], 0);
  const failing = accounts.length - usable.length;
  return (
    <section className="hero">
      <div className="hero-text">
        <h1>{formatBytes(sum("free_bytes"))} free</h1>
        <p className="lead">of {formatBytes(sum("total_bytes"))} in total</p>
        <p className="muted">
          {formatBytes(sum("used_bytes"))} used, including Gmail and Google Photos.
        </p>
        {failing > 0 && (
          <p className="warning" role="status">
            ⚠ {count(failing, "account is", "accounts are")} unavailable and not counted here.{" "}
            <a href={linkTo("accounts")}>Check accounts</a>
          </p>
        )}
        <a className="button primary with-arrow" href={linkTo("files")}>
          View all files
          <span>
            <Icon name="arrow" />
          </span>
        </a>
      </div>
      <div className="hero-extra">
        <LatestFile />
        <button className="upload-ring" aria-label="Upload files" onClick={onUpload}>
          <svg viewBox="0 0 160 160" aria-hidden="true">
            <path id="ring" d="M80 80m-66 0a66 66 0 1 1 132 0a66 66 0 1 1-132 0" fill="none" />
            <text>
              <textPath href="#ring" textLength="408">
                DROP FILES HERE - DROP FILES HERE - DROP FILES HERE -{" "}
              </textPath>
            </text>
          </svg>
          <span>
            <Icon name="upload" />
            Upload
          </span>
        </button>
      </div>
      <div className="hero-drives">
        <DriveRack used={sum("total_bytes") ? sum("used_bytes") / sum("total_bytes") : 0} />
        <Meter value={sum("used_bytes")} max={sum("total_bytes")} label="Used space in the pool" />
      </div>
    </section>
  );
}

function LatestFile() {
  const files = useQuery({ queryKey: ["files", "latest"], queryFn: () => api.files({ limit: 1 }) });
  const [file] = files.data?.items ?? [];
  if (!file) {
    return (
      <div className="latest">
        <span className="symbol">
          <Icon name="box" />
        </span>
        <strong>{files.data ? "No files yet" : "Latest file"}</strong>
        <small>{files.data && "Drop some anywhere on this page."}</small>
      </div>
    );
  }
  return (
    <a className="latest" href={linkTo("files", file.id)}>
      <Thumbnail key={file.id} file={file} />
      <strong>{file.name}</strong>
      <small>
        Latest file. {formatBytes(file.size)}, {count(file.copies, "copy", "copies")}.
      </small>
    </a>
  );
}

const FOLDERS = [
  ["Images", "image"],
  ["Videos", "video"],
  ["Audio", "audio"],
  ["Documents", "document"],
] as const;

function Folders({ onShowKind }: Pick<Props, "onShowKind">) {
  const totals = useQueries({
    queries: FOLDERS.map(([filter]) => ({
      queryKey: ["files", "count", filter],
      queryFn: () => api.files({ types: FILTERS[filter], limit: 1 }),
    })),
  });
  return (
    <section>
      <div className="section-title">
        <h2>Folders by type</h2>
      </div>
      <ul className="folders">
        {FOLDERS.map(([filter, icon], index) => (
          <li key={filter}>
            <a
              href={linkTo("files")}
              onClick={() => {
                onShowKind(filter);
              }}
            >
              <Icon name={icon} />
              <strong>{filter}</strong>
              <small>{count(totals[index]?.data?.total ?? 0, "file")}</small>
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}
