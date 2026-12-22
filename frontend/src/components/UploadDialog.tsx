import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type UploadDefaults } from "../api";
import { count, formatBytes } from "../format";
import type { UploadOptions } from "../uploads";
import { ErrorMessage } from "./common";
import { Dialog } from "./Dialog";

interface Props {
  files: File[];
  onClose: () => void;
  onConfirm: (options: UploadOptions) => void;
}

/** Asks whether to replicate and encrypt before anything is sent. */
export function UploadDialog({ files, onClose, onConfirm }: Props) {
  const defaults = useQuery({ queryKey: ["upload-defaults"], queryFn: api.uploadDefaults });
  const size = files.reduce((sum, file) => sum + file.size, 0);
  const [first] = files;
  const title = files.length === 1 && first ? first.name : count(files.length, "file");
  return (
    <Dialog title="Upload" onClose={onClose}>
      <h2>Upload {title}</h2>
      <p className="muted">{formatBytes(size)}</p>
      {defaults.error && <ErrorMessage error={defaults.error} />}
      {defaults.data && (
        <Options defaults={defaults.data} onClose={onClose} onConfirm={onConfirm} />
      )}
    </Dialog>
  );
}

function Options({
  defaults,
  onClose,
  onConfirm,
}: Omit<Props, "files"> & { defaults: UploadDefaults }) {
  const copies = Math.max(2, defaults.replication_factor);
  const [replicate, setReplicate] = useState(defaults.replication_factor > 1);
  const [encrypt, setEncrypt] = useState(defaults.encrypt && defaults.can_encrypt);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onConfirm({ replicas: replicate ? copies : 1, encrypt });
      }}
    >
      <label className="option">
        <input
          type="checkbox"
          checked={replicate}
          onChange={(event) => {
            setReplicate(event.target.checked);
          }}
        />
        <span>
          <strong>Replicate</strong>
          <small>
            Keep {copies} copies in different accounts, so a lost account does not lose the file.
          </small>
        </span>
      </label>
      <label className="option">
        <input
          type="checkbox"
          checked={encrypt}
          disabled={!defaults.can_encrypt}
          onChange={(event) => {
            setEncrypt(event.target.checked);
          }}
        />
        <span>
          <strong>Encrypt</strong>
          <small>
            {defaults.can_encrypt
              ? "Google sees neither the content nor the name."
              : "Not available: the server has no encryption key. Create one with chunkvault generate-key."}
          </small>
        </span>
      </label>
      <div className="actions">
        <button type="button" onClick={onClose}>
          Cancel
        </button>
        <button className="primary">Upload</button>
      </div>
    </form>
  );
}
