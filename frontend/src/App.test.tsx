import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import { api, type Account, type FileDetails } from "./api";
import { App } from "./App";

const GB = 1024 ** 3;

function account(name: string, change: Partial<Account> = {}): Account {
  const space = { total_bytes: 15 * GB, used_bytes: 5 * GB, free_bytes: 10 * GB };
  return {
    name,
    email: `${name}@example.com`,
    connected: true,
    healthy: true,
    ...space,
    ...change,
  };
}

function storedFile(id: string, name: string, mime_type: string): FileDetails {
  return {
    ...{ id, name, mime_type, size: 1536, encrypted: false, created_at: "2026-01-02T03:04:05Z" },
    ...{ copies: 2, wanted_copies: 2, parts: 1, accounts: ["home", "work"], sha256: "abc123" },
    layout: [{ offset: 0, size: 1536, accounts: ["home", "work"] }],
  };
}

const FILES = [
  storedFile("1", "cat.jpg", "image/jpeg"),
  storedFile("2", "dog.mp4", "video/mp4"),
  { ...storedFile("3", "notes.zip", "application/zip"), copies: 1 },
];

beforeEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  vi.spyOn(api, "accounts").mockResolvedValue([account("home"), account("work")]);
  vi.spyOn(api, "files").mockImplementation(({ search = "", types = [] }) => {
    const items = FILES.filter(
      (file) =>
        file.name.includes(search) &&
        (!types.length || types.some((type) => file.mime_type.startsWith(type))),
    );
    return Promise.resolve({ items, total: items.length });
  });
  vi.spyOn(api, "file").mockImplementation((id) => {
    const file = FILES.find((candidate) => candidate.id === id);
    return file ? Promise.resolve(file) : Promise.reject(new Error("no such file"));
  });
  vi.spyOn(api, "repairStatus").mockResolvedValue({
    ...{ state: "idle", progress: null, copies_created: 0, incomplete: [], unreadable: [] },
  });
  vi.spyOn(api, "uploadDefaults").mockResolvedValue({
    ...{ replication_factor: 2, encrypt: false, can_encrypt: true },
  });
  vi.spyOn(api, "uploadPlan").mockResolvedValue({ fits: true, possible_replicas: 2 });
  vi.spyOn(api, "sendFile").mockResolvedValue();
  vi.spyOn(api, "uploadStatus").mockResolvedValue({
    ...{ state: "done", done: 0, total: 0, error: null, possible_replicas: null },
  });
});

async function show(hash: string) {
  window.location.hash = hash;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    render(
      <QueryClientProvider client={client}>
        <App />
      </QueryClientProvider>,
    );
    await Promise.resolve();
  });
  return userEvent.setup();
}

test("the dashboard adds up healthy accounts only", async () => {
  vi.mocked(api.accounts).mockResolvedValue([account("home"), account("work", { healthy: false })]);
  await show("");
  expect(await screen.findByRole("heading", { name: "10 GB free" })).toBeTruthy();
  expect(screen.getByText("of 15 GB in total")).toBeTruthy();
  expect(screen.getByText(/1 account is unavailable/)).toBeTruthy();
  expect(screen.queryByText("work@example.com")).toBeNull();
});

test("the accounts have their own page", async () => {
  const user = await show("");
  await user.click(screen.getByRole("link", { name: "Accounts" }));
  expect(await screen.findByText("home@example.com")).toBeTruthy();
  expect(screen.getByText("work@example.com")).toBeTruthy();
});

test("the dashboard explains how to start without accounts", async () => {
  vi.mocked(api.accounts).mockResolvedValue([]);
  await show("");
  expect(await screen.findByText("No accounts connected yet")).toBeTruthy();
});

test("adds an account through Google's sign-in", async () => {
  vi.mocked(api.accounts).mockResolvedValue([]);
  const signIn = vi.spyOn(api, "signIn").mockRejectedValueOnce(new Error("no client file"));
  const open = vi.spyOn(window, "open").mockReturnValue(null);
  const user = await show("#/accounts");
  await user.click(await screen.findByRole("button", { name: "Add account" }));
  await user.type(screen.getByRole("textbox"), "home");
  const submit = screen.getByRole("button", { name: "Continue to Google" });
  await user.click(submit);
  expect((await screen.findByRole("alert")).textContent).toBe("no client file");
  expect(open).not.toHaveBeenCalled();

  signIn.mockResolvedValue({ url: "https://accounts.google.com/x" });
  await user.click(submit);
  const again = await screen.findByRole("link", { name: "Open it again" });
  expect(again.getAttribute("href")).toBe("https://accounts.google.com/x");
  expect(signIn).toHaveBeenLastCalledWith("home");
  expect(open).toHaveBeenCalledWith("https://accounts.google.com/x", "_blank", "noopener");

  vi.mocked(api.accounts).mockResolvedValue([account("home")]);
  expect(await screen.findByText("home@example.com", {}, { timeout: 4000 })).toBeTruthy();
});

test("a new account needs a new name", async () => {
  const signIn = vi.spyOn(api, "signIn");
  const user = await show("#/accounts");
  await user.click(await screen.findByRole("button", { name: "Add account" }));
  await user.type(screen.getByRole("textbox"), "work");
  expect(screen.getByText(/named work is already connected/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Continue to Google" }));
  expect(signIn).not.toHaveBeenCalled();
});

test("renews a sign-in under the same name", async () => {
  vi.mocked(api.accounts).mockResolvedValue([account("home"), account("work", { healthy: false })]);
  vi.spyOn(window, "open").mockReturnValue(null);
  const signIn = vi
    .spyOn(api, "signIn")
    .mockResolvedValue({ url: "https://accounts.google.com/x" });
  const user = await show("#/accounts");
  await user.click(await screen.findByRole("button", { name: "Sign in to work again" }));
  await user.click(screen.getByRole("button", { name: "Continue to Google" }));
  expect(signIn).toHaveBeenCalledWith("work");
});

test("starts a repair and shows its result", async () => {
  const start = vi.spyOn(api, "startRepair").mockResolvedValue(new Response());
  const user = await show("#/accounts");
  const button = await screen.findByRole("button", { name: "Repair files" });
  vi.mocked(api.repairStatus).mockResolvedValue({
    ...{ state: "done", progress: null, copies_created: 3, incomplete: ["a"], unreadable: [] },
  });
  await user.click(button);
  expect(start).toHaveBeenCalledOnce();
  expect(await screen.findByText(/3 new copies/)).toBeTruthy();
  expect(screen.getByText(/Still too few accounts or space for: a/)).toBeTruthy();
});

test("lists, searches and filters files", async () => {
  const user = await show("#/files");
  expect(await screen.findByText("cat.jpg")).toBeTruthy();
  expect(screen.getByText("⚠ 1 of 2 copies")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Videos" }));
  await waitFor(() => {
    expect(screen.queryByText("cat.jpg")).toBeNull();
  });
  expect(screen.getByText("dog.mp4")).toBeTruthy();
  await user.type(screen.getByRole("searchbox"), "zebra");
  expect(await screen.findByText("No files match.")).toBeTruthy();
});

test("a folder on the dashboard shows only its type", async () => {
  const user = await show("");
  await user.click(await screen.findByRole("link", { name: /^Videos/ }));
  expect(await screen.findByText("dog.mp4")).toBeTruthy();
  expect(screen.queryByText("cat.jpg")).toBeNull();
  expect(screen.getByRole("button", { name: "Videos" }).getAttribute("aria-pressed")).toBe("true");
});

test("searching from another page opens the files", async () => {
  const user = await show("#/gallery");
  await user.type(screen.getByRole("searchbox"), "notes");
  expect(await screen.findByText("notes.zip")).toBeTruthy();
  await waitFor(() => {
    expect(screen.queryByText("cat.jpg")).toBeNull();
  });
  expect(window.location.hash).toBe("#/files");
});

test("deletes only after a confirmation", async () => {
  const remove = vi.spyOn(api, "deleteFile").mockResolvedValue(new Response());
  const user = await show("#/files");
  await user.click(await screen.findByRole("button", { name: "Delete cat.jpg" }));
  const dialog = screen.getByRole("dialog", { name: "Delete file" });
  expect(remove).not.toHaveBeenCalled();
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));
  expect(remove).toHaveBeenCalledWith("1");
  await waitFor(() => {
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

test("the gallery loads thumbnails, and the viewer the full file", async () => {
  const user = await show("#/gallery");
  const link = await screen.findByRole("link", { name: "cat.jpg" });
  expect(link.querySelector("img")?.getAttribute("src")).toBe("/api/files/1/thumb");
  expect(screen.queryByRole("link", { name: "notes.zip" })).toBeNull();

  await user.click(link);
  const image = await screen.findByRole("img", { name: "cat.jpg" });
  expect(image.getAttribute("src")).toBe("/api/files/1/view");
  await user.keyboard("{ArrowRight}");
  const video = await screen.findByLabelText("dog.mp4", { selector: "video" });
  expect(video.getAttribute("src")).toBe("/api/files/2/view");

  await user.click(screen.getByRole("button", { name: "Details" }));
  expect(screen.getByText("abc123")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => {
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

test("Escape closes only the innermost dialog", async () => {
  const user = await show("#/gallery/1");
  const viewer = await screen.findByRole("dialog", { name: "cat.jpg" });
  await user.click(await within(viewer).findByRole("button", { name: "Delete" }));
  // What browsers send when Escape is pressed.
  fireEvent(screen.getByRole("dialog", { name: "Delete file" }), new Event("cancel"));
  await waitFor(() => {
    expect(screen.queryByRole("dialog", { name: "Delete file" })).toBeNull();
  });
  expect(screen.getByRole("dialog", { name: "cat.jpg" })).toBeTruthy();
});

test("asks about copies and encryption before an upload", async () => {
  const user = await show("");
  await user.upload(screen.getByLabelText("Files to upload"), new File(["x"], "new.txt"));
  const dialog = await screen.findByRole("dialog", { name: "Upload" });
  await user.click(await within(dialog).findByRole("checkbox", { name: /Replicate/ }));
  await user.click(within(dialog).getByRole("checkbox", { name: /Encrypt/ }));
  expect(api.sendFile).not.toHaveBeenCalled();
  await user.click(within(dialog).getByRole("button", { name: "Upload" }));
  expect(await screen.findByText("✓ Stored", undefined, { timeout: 3000 })).toBeTruthy();
  expect(vi.mocked(api.sendFile).mock.calls[0]?.[1]).toMatchObject({ replicas: 1, encrypt: true });
});

test("encryption cannot be chosen without a key", async () => {
  vi.mocked(api.uploadDefaults).mockResolvedValue({
    ...{ replication_factor: 1, encrypt: true, can_encrypt: false },
  });
  const user = await show("");
  await user.upload(screen.getByLabelText("Files to upload"), new File(["x"], "new.txt"));
  const box = await screen.findByRole<HTMLInputElement>("checkbox", { name: /Encrypt/ });
  expect([box.disabled, box.checked]).toEqual([true, false]);
});
