import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api, ApiError, type UploadStatus } from "./api";
import { UploadQueue } from "./uploads";

const file = (name: string) => new File(["data"], name);
const options = { replicas: 2, encrypt: false };
const status = (change: Partial<UploadStatus>): UploadStatus => {
  return { state: "done", done: 0, total: 0, error: null, possible_replicas: null, ...change };
};
const onStored = vi.fn();
let queue: UploadQueue;

beforeEach(() => {
  vi.useFakeTimers();
  onStored.mockClear();
  queue = new UploadQueue(onStored);
  vi.spyOn(api, "uploadPlan").mockResolvedValue({ fits: true, possible_replicas: 2 });
  vi.spyOn(api, "sendFile").mockResolvedValue();
  vi.spyOn(api, "uploadStatus").mockResolvedValue(status({}));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const settle = () => vi.advanceTimersByTimeAsync(60_000);
const states = () => queue.getSnapshot().uploads.map((upload) => upload.state);

test("sends files one after the other and reports the Drive progress", async () => {
  vi.mocked(api.uploadStatus).mockResolvedValue(status({ state: "storing", done: 1, total: 4 }));
  queue.add([file("a"), file("b")], options);
  await vi.advanceTimersByTimeAsync(1000);
  expect(states()).toEqual(["storing", "waiting"]);
  expect(queue.getSnapshot().uploads[0]?.progress).toBe(0.25);

  vi.mocked(api.uploadStatus).mockResolvedValue(status({}));
  await settle();
  expect(states()).toEqual(["done", "done"]);
  expect(onStored).toHaveBeenCalledTimes(2);
});

test("asks before storing fewer copies", async () => {
  vi.mocked(api.uploadPlan).mockResolvedValue({ fits: false, possible_replicas: 1 });
  queue.add([file("a"), file("b"), file("c"), file("d")], options);
  await settle();
  expect(queue.getSnapshot().question).toEqual({ name: "a", wanted: 2, possible: 1 });
  expect(api.sendFile).not.toHaveBeenCalled();

  queue.answer(false);
  await settle();
  expect(queue.getSnapshot().question?.name).toBe("b");

  queue.answer(true, true); // also applies to c and d
  await settle();
  expect(states()).toEqual(["cancelled", "done", "done", "done"]);
  expect(vi.mocked(api.sendFile).mock.calls[0]?.[1]).toMatchObject({ accept_fewer: true });
});

test("rejects a file that does not fit at all", async () => {
  vi.mocked(api.uploadPlan).mockResolvedValue({ fits: false, possible_replicas: 0 });
  queue.add([file("a")], options);
  await settle();
  expect(queue.getSnapshot().uploads[0]).toMatchObject({
    state: "failed",
    message: "There is not enough free space for this file.",
  });
});

test("asks again if the space ran out after planning", async () => {
  vi.mocked(api.uploadStatus).mockResolvedValueOnce(
    status({ state: "failed", error: "no space", possible_replicas: 1 }),
  );
  queue.add([file("a")], options);
  await settle();
  queue.answer(true);
  await settle();
  expect(states()).toEqual(["done"]);
  expect(api.sendFile).toHaveBeenCalledTimes(2);
});

test("a failed file does not stop the others", async () => {
  vi.mocked(api.sendFile).mockRejectedValueOnce(new ApiError("disk full"));
  queue.add([file("a"), file("b")], options);
  await settle();
  expect(states()).toEqual(["failed", "done"]);
  queue.clearFinished();
  expect(states()).toEqual([]);
});

test("survives short connection problems while Drive is busy", async () => {
  vi.mocked(api.uploadStatus)
    .mockRejectedValueOnce(new ApiError("not reachable"))
    .mockRejectedValueOnce(new ApiError("not reachable"));
  queue.add([file("a")], options);
  await settle();
  expect(states()).toEqual(["done"]);
});

test("cancels waiting files and the one being sent", async () => {
  vi.mocked(api.sendFile).mockImplementation((_file, _params, _progress, signal) => {
    return new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => {
        reject(new DOMException("cancelled", "AbortError"));
      });
    });
  });
  queue.add([file("a"), file("b")], options);
  await settle();
  const [a, b] = queue.getSnapshot().uploads;
  queue.cancel(b?.id ?? "");
  queue.cancel(a?.id ?? "");
  await settle();
  expect(states()).toEqual(["cancelled", "cancelled"]);
  expect(onStored).not.toHaveBeenCalled();
});
