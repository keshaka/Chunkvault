import { expect, test } from "vitest";
import { count, formatBytes } from "./format";

test.each([
  [0, "0 bytes"],
  [1023, "1,023 bytes"],
  [1536, "1.5 KB"],
  [15 * 1024 ** 3, "15 GB"],
  [250.6 * 1024 ** 2, "251 MB"],
])("formats %d bytes as %s", (bytes, text) => {
  expect(formatBytes(bytes)).toBe(text);
});

test("counts with the right plural", () => {
  expect(count(1, "copy", "copies")).toBe("1 copy");
  expect(count(2000, "file")).toBe("2,000 files");
});
