import { afterEach, expect, test, vi } from "vitest";
import { api } from "./api";

const fetchMock = vi.fn<typeof fetch>();
vi.stubGlobal("fetch", fetchMock);
afterEach(() => {
  fetchMock.mockReset();
});

test("escapes searches and repeats the type for each kind", async () => {
  fetchMock.mockResolvedValue(Response.json({ items: [], total: 0 }));
  await api.files({ search: "a&b", types: ["image", "video"], limit: 5 });
  expect(fetchMock.mock.calls[0]?.[0]).toBe(
    "/api/files?search=a%26b&offset=0&limit=5&type=image&type=video",
  );
});

test("shows the server's explanation, and a plain one if there is none", async () => {
  fetchMock.mockResolvedValueOnce(Response.json({ detail: "no such file" }, { status: 404 }));
  await expect(api.file("x")).rejects.toThrow("no such file");
  fetchMock.mockResolvedValueOnce(new Response("<html>", { status: 502 }));
  await expect(api.file("x")).rejects.toThrow("The server is not reachable.");
  fetchMock.mockRejectedValueOnce(new TypeError("failed to fetch"));
  await expect(api.file("x")).rejects.toThrow("The server is not reachable.");
});
