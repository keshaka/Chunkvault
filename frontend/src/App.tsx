import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Accounts } from "./components/Accounts";
import { Dashboard } from "./components/Dashboard";
import { Files, type FilesQuery } from "./components/Files";
import { Gallery } from "./components/Gallery";
import { Icon } from "./components/Icon";
import { UploadDialog } from "./components/UploadDialog";
import { UploadPanel } from "./components/UploadPanel";
import type { Filter } from "./kinds";
import { linkTo, useRoute, type Page } from "./route";
import { isActive, UploadQueue } from "./uploads";

const PAGES: [Page, string][] = [
  ["dashboard", "Dashboard"],
  ["files", "Files"],
  ["gallery", "Gallery"],
  ["accounts", "Accounts"],
];

export function App() {
  const { page, openFile } = useRoute();
  const client = useQueryClient();
  const [queue] = useState(() => new UploadQueue(() => void client.invalidateQueries()));
  const { uploads, question } = useSyncExternalStore(queue.subscribe, queue.getSnapshot);
  const [chosen, setChosen] = useState<File[]>([]);
  const [query, setQuery] = useState<FilesQuery>({ text: "", filter: "All", page: 0 });
  const input = useRef<HTMLInputElement>(null);
  const dragging = useFileDrop(setChosen);
  const busy = uploads.some(isActive);

  useEffect(() => {
    document.documentElement.scrollTop = 0;
  }, [page]);

  useEffect(() => {
    if (!busy) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
    };
  }, [busy]);

  const chooseFiles = () => input.current?.click();
  const showKind = (filter: Filter) => {
    setQuery({ text: "", filter, page: 0 });
  };
  const search = (text: string) => {
    const filter = page === "files" ? query.filter : "All";
    setQuery({ text, filter, page: 0 });
    if (page !== "files") window.location.hash = linkTo("files");
  };

  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href={linkTo("dashboard")}>
          <img src="/icon.svg" alt="" width="30" height="30" />
          <span>chunkvault</span>
        </a>
        <nav>
          {PAGES.map(([id, label]) => (
            <a key={id} href={linkTo(id)} aria-current={id === page ? "page" : undefined}>
              {label}
            </a>
          ))}
        </nav>
        <label className="search">
          <Icon name="search" />
          <input
            type="search"
            placeholder="Search"
            aria-label="Search by name"
            value={query.text}
            onChange={(event) => {
              search(event.target.value);
            }}
          />
        </label>
        <button className="primary upload" onClick={chooseFiles}>
          <Icon name="upload" />
          <span>Upload</span>
        </button>
        <input
          ref={input}
          type="file"
          multiple
          hidden
          aria-label="Files to upload"
          onChange={(event) => {
            setChosen([...(event.target.files ?? [])]);
            event.target.value = ""; // so the same file can be chosen again
          }}
        />
      </header>
      <main>
        {page === "dashboard" && <Dashboard onUpload={chooseFiles} onShowKind={showKind} />}
        {page === "files" && <Files openFile={openFile} query={query} onQuery={setQuery} />}
        {page === "gallery" && <Gallery openFile={openFile} />}
        {page === "accounts" && <Accounts />}
      </main>
      {chosen.length > 0 && (
        <UploadDialog
          files={chosen}
          onClose={() => {
            setChosen([]);
          }}
          onConfirm={(options) => {
            queue.add(chosen, options);
            setChosen([]);
          }}
        />
      )}
      <UploadPanel uploads={uploads} question={question} queue={queue} />
      {dragging && (
        <div className="drop-hint">
          <Icon name="upload" />
          Drop files to upload them
        </div>
      )}
    </div>
  );
}

/** Accepts files dropped anywhere in the window. Returns whether some are being dragged. */
function useFileDrop(onDrop: (files: File[]) => void): boolean {
  const [dragging, setDragging] = useState(false);
  useEffect(() => {
    const hasFiles = (event: DragEvent) => event.dataTransfer?.types.includes("Files") ?? false;
    const over = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setDragging(true);
    };
    const leave = (event: DragEvent) => {
      if (!event.relatedTarget) setDragging(false); // left the window
    };
    const drop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setDragging(false);
      onDrop(droppedFiles(event));
    };
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, [onDrop]);
  return dragging;
}

/** Leaves out folders, which browsers list as unreadable files. */
function droppedFiles(event: DragEvent): File[] {
  return [...(event.dataTransfer?.items ?? [])]
    .filter((item) => item.kind === "file" && !item.webkitGetAsEntry()?.isDirectory)
    .flatMap((item) => item.getAsFile() ?? []);
}
