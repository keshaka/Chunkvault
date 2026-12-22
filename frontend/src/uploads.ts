import { api } from "./api";

export interface UploadOptions {
  replicas: number;
  encrypt: boolean;
}

export interface Upload {
  id: string;
  file: File;
  options: UploadOptions;
  state: "waiting" | "sending" | "storing" | "done" | "failed" | "cancelled";
  /** Between 0 and 1, or null if unknown. */
  progress: number | null;
  message?: string;
}

/** Asked when the wanted copies do not fit in different accounts. */
export interface Question {
  name: string;
  wanted: number;
  possible: number;
}

interface Snapshot {
  uploads: Upload[];
  question: Question | null;
}

const POLL_MS = 700;
const TOLERATED_POLL_FAILURES = 20;

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function randomId(): string {
  // crypto.randomUUID() only exists on HTTPS and localhost.
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}

/** Uploads one file after the other, so that each plan sees the space that is really left. */
export class UploadQueue {
  private snapshot: Snapshot = { uploads: [], question: null };
  private listeners = new Set<() => void>();
  private running = false;
  private aborts = new Map<string, AbortController>();
  private answerQuestion: ((accepted: boolean) => void) | null = null;
  private acceptFewerFromNowOn = false;

  constructor(private onStored: () => void) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = () => this.snapshot;

  add(files: File[], options: UploadOptions) {
    const added = files.map((file): Upload => {
      return { id: randomId(), file, options, state: "waiting", progress: null };
    });
    this.set({ uploads: [...this.snapshot.uploads, ...added] });
    void this.run();
  }

  /** Once the server has the whole file, it can no longer be cancelled. */
  cancel(id: string) {
    const upload = this.snapshot.uploads.find((u) => u.id === id);
    if (upload?.state === "waiting") this.update(id, { state: "cancelled" });
    this.aborts.get(id)?.abort();
  }

  clearFinished() {
    const active = this.snapshot.uploads.filter((u) => isActive(u));
    this.set({ uploads: active });
  }

  answer(accepted: boolean, forAll = false) {
    if (accepted && forAll) this.acceptFewerFromNowOn = true;
    this.set({ question: null });
    this.answerQuestion?.(accepted);
    this.answerQuestion = null;
  }

  private set(change: Partial<Snapshot>) {
    this.snapshot = { ...this.snapshot, ...change };
    this.listeners.forEach((listener) => {
      listener();
    });
  }

  private update(id: string, change: Partial<Upload>) {
    const uploads = this.snapshot.uploads.map((u) => (u.id === id ? { ...u, ...change } : u));
    this.set({ uploads });
  }

  private async run() {
    if (this.running) return;
    this.running = true;
    let next;
    while ((next = this.snapshot.uploads.find((u) => u.state === "waiting"))) {
      try {
        const stored = await this.upload(next);
        this.update(next.id, { state: stored ? "done" : "cancelled" });
        if (stored) this.onStored();
      } catch (error) {
        const cancelled = error instanceof DOMException && error.name === "AbortError";
        const message = error instanceof Error ? error.message : String(error);
        this.update(next.id, cancelled ? { state: "cancelled" } : { state: "failed", message });
      } finally {
        this.aborts.delete(next.id);
      }
    }
    this.running = false;
    this.acceptFewerFromNowOn = false;
  }

  /** Returns false if the user decided against it. */
  private async upload({ id, file, options }: Upload): Promise<boolean> {
    const { replicas, encrypt } = options;
    const abort = new AbortController();
    this.aborts.set(id, abort);
    this.update(id, { state: "sending", progress: 0 });

    const plan = await api.uploadPlan(file.size, replicas, encrypt);
    if (abort.signal.aborted) return false;
    let acceptFewer = false;
    if (!plan.fits) {
      if (!(await this.confirmFewer(file.name, replicas, plan.possible_replicas))) return false;
      if (abort.signal.aborted) return false;
      acceptFewer = true;
    }
    for (;;) {
      const uploadId = randomId();
      await api.sendFile(
        file,
        { replicas, encrypt, accept_fewer: acceptFewer, upload_id: uploadId },
        (progress) => {
          this.update(id, { progress });
        },
        abort.signal,
      );
      this.update(id, { state: "storing", progress: null });
      const result = await this.waitUntilStored(id, uploadId);
      if (result.state === "done") return true;
      // Space can run out between planning and storing.
      if (acceptFewer || result.possible_replicas === null) {
        throw new Error(result.error ?? "The upload failed.");
      }
      if (!(await this.confirmFewer(file.name, replicas, result.possible_replicas))) return false;
      acceptFewer = true;
      this.update(id, { state: "sending", progress: 0 });
    }
  }

  private async waitUntilStored(id: string, uploadId: string) {
    let failures = 0;
    for (;;) {
      await pause(POLL_MS);
      let status;
      try {
        status = await api.uploadStatus(uploadId);
        failures = 0;
      } catch (error) {
        if (++failures > TOLERATED_POLL_FAILURES) throw error;
        continue;
      }
      if (status.state !== "storing") return status;
      this.update(id, { progress: status.total ? status.done / status.total : null });
    }
  }

  private confirmFewer(name: string, wanted: number, possible: number): Promise<boolean> {
    if (possible === 0) throw new Error("There is not enough free space for this file.");
    if (this.acceptFewerFromNowOn) return Promise.resolve(true);
    return new Promise((resolve) => {
      this.answerQuestion = resolve;
      this.set({ question: { name, wanted, possible } });
    });
  }
}

export function isActive({ state }: Upload): boolean {
  return state === "waiting" || state === "sending" || state === "storing";
}
