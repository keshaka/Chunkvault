import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type FileSummary } from "../api";
import { Dialog } from "./Dialog";
import { Icon, type IconName } from "./Icon";

export function ErrorMessage({ error }: { error: Error }) {
  return (
    <p className="error" role="alert">
      {error.message}
    </p>
  );
}

export function Meter({ value, max, label }: { value: number; max: number; label: string }) {
  const percent = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div
      className="meter"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(percent)}
    >
      <div style={{ width: `${percent}%` }} />
    </div>
  );
}

const KINDS: Record<string, IconName> = {
  image: "image",
  video: "video",
  audio: "audio",
  text: "document",
};

function iconFor(type: string): IconName {
  if (type === "application/pdf") return "document";
  return KINDS[type.split("/")[0] ?? ""] ?? "box";
}

/** The preview of an image or video, or a symbol for anything without one. */
export function Thumbnail({ file }: { file: FileSummary }) {
  const kind = file.mime_type.split("/")[0] ?? "";
  const [failed, setFailed] = useState(false);
  if (failed || (kind !== "image" && kind !== "video")) {
    return (
      <span className="symbol" aria-hidden="true">
        <Icon name={iconFor(file.mime_type)} />
      </span>
    );
  }
  return (
    <img
      src={api.thumbUrl(file.id)}
      alt=""
      loading="lazy"
      onError={() => {
        setFailed(true);
      }}
    />
  );
}

export function DeleteDialog({
  file,
  onClose,
  onDeleted,
}: {
  file: FileSummary;
  onClose: () => void;
  onDeleted?: () => void;
}) {
  const client = useQueryClient();
  const remove = useMutation({
    mutationFn: () => api.deleteFile(file.id),
    onSuccess: () => {
      onClose();
      onDeleted?.();
      client.removeQueries({ queryKey: ["file", file.id] });
      void client.invalidateQueries();
    },
  });
  return (
    <Dialog title="Delete file" onClose={onClose}>
      <h2>Delete {file.name}?</h2>
      <p>This removes all copies from your Google accounts. It cannot be undone.</p>
      {remove.error && <ErrorMessage error={remove.error} />}
      <div className="actions">
        <button onClick={onClose}>Cancel</button>
        <button
          className="danger"
          disabled={remove.isPending}
          onClick={() => {
            remove.mutate();
          }}
        >
          {remove.isPending ? "Deleting…" : "Delete"}
        </button>
      </div>
    </Dialog>
  );
}
