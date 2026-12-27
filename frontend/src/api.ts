export interface FileSummary {
  id: string;
  name: string;
  size: number;
  mime_type: string;
  encrypted: boolean;
  created_at: string;
  copies: number;
  wanted_copies: number;
  parts: number;
  accounts: string[];
}

export interface FileDetails extends FileSummary {
  sha256: string;
  layout: { offset: number; size: number; accounts: string[] }[];
}

export interface FilePage {
  items: FileSummary[];
  total: number;
}

export interface Account {
  name: string;
  email: string | null;
  connected: boolean;
  healthy: boolean;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
}

export interface UploadDefaults {
  replication_factor: number;
  encrypt: boolean;
  can_encrypt: boolean;
}

export interface UploadPlan {
  fits: boolean;
  possible_replicas: number;
}

export interface UploadStatus {
  state: "storing" | "done" | "failed";
  done: number;
  total: number;
  error: string | null;
  possible_replicas: number | null;
}

export interface RepairStatus {
  state: "idle" | "running" | "done" | "failed";
  progress: { done: number; total: number } | null;
  copies_created: number;
  incomplete: string[];
  unreadable: string[];
}

export type FileKind = "image" | "video" | "audio" | "text" | "application";

export interface FileQuery {
  search?: string;
  types?: FileKind[];
  offset?: number;
  limit?: number;
}

type Params = Record<string, string | number | boolean>;

export class ApiError extends Error {}

function url(path: string, params: Params = {}): string {
  const query = new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)]));
  return `/api${path}${query.size ? `?${query}` : ""}`;
}

/** The server explains errors as {"detail": "..."}; proxies in front of it do not. */
function errorFrom(status: number, body: string): ApiError {
  try {
    const { detail } = JSON.parse(body) as { detail?: unknown };
    if (typeof detail === "string") return new ApiError(detail);
  } catch {
    // Not JSON.
  }
  return new ApiError(
    status >= 500 ? "The server is not reachable." : `The server refused this (${status}).`,
  );
}

async function request(address: string, method = "GET"): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(address, { method });
  } catch {
    throw new ApiError("The server is not reachable.");
  }
  if (!response.ok) throw errorFrom(response.status, await response.text());
  return response;
}

async function get<T>(address: string): Promise<T> {
  return (await (await request(address)).json()) as T;
}

export const api = {
  files({ search = "", types = [], offset = 0, limit = 50 }: FileQuery): Promise<FilePage> {
    const kinds = types.map((type) => `&type=${type}`).join("");
    return get(url("/files", { search, offset, limit }) + kinds);
  },
  file: (id: string) => get<FileDetails>(url(`/files/${id}`)),
  deleteFile: (id: string) => request(url(`/files/${id}`), "DELETE"),
  /** Returns Google's address, which sends the browser back to this server afterwards. */
  signIn: async (name: string) => {
    const address = url(`/accounts/${encodeURIComponent(name)}/sign-in`, {
      origin: window.location.origin,
    });
    return (await (await request(address, "POST")).json()) as { url: string };
  },
  accounts: (refresh = false) => get<Account[]>(url("/accounts", { refresh })),
  uploadDefaults: () => get<UploadDefaults>(url("/upload-defaults")),
  uploadPlan: (size: number, replicas: number, encrypt: boolean) =>
    get<UploadPlan>(url("/upload-plan", { size, replicas, encrypt })),
  uploadStatus: (id: string) => get<UploadStatus>(url(`/uploads/${id}`)),
  repairStatus: () => get<RepairStatus>(url("/repair")),
  startRepair: () => request(url("/repair"), "POST"),

  viewUrl: (id: string) => url(`/files/${id}/view`),
  downloadUrl: (id: string) => url(`/files/${id}/download`),
  thumbUrl: (id: string) => url(`/files/${id}/thumb`),

  /** Send a file to the server. It continues to Drive afterwards; see uploadStatus. */
  sendFile(
    file: File,
    params: Params,
    onProgress: (fraction: number) => void,
    signal: AbortSignal,
  ): Promise<void> {
    // fetch() cannot report upload progress.
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url("/files", { ...params, name: file.name, background: true }));
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(event.loaded / event.total);
      };
      xhr.onload = () => {
        if (xhr.status < 300) resolve();
        else reject(errorFrom(xhr.status, xhr.responseText));
      };
      xhr.onerror = () => {
        reject(new ApiError("The connection to the server was lost, or the file has changed."));
      };
      xhr.onabort = () => {
        reject(new DOMException("cancelled", "AbortError"));
      };
      signal.addEventListener("abort", () => {
        xhr.abort();
      });
      xhr.send(file);
    });
  },
};
