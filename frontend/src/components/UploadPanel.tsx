import { useState } from "react";
import { count } from "../format";
import { isActive, type Question, type Upload, type UploadQueue } from "../uploads";
import { Dialog } from "./Dialog";

interface Props {
  uploads: Upload[];
  question: Question | null;
  queue: UploadQueue;
}

export function UploadPanel({ uploads, question, queue }: Props) {
  if (uploads.length === 0) return null;
  const active = uploads.filter(isActive).length;
  return (
    <>
      <section className="uploads" aria-label="Uploads">
        <header>
          <h2>{active ? `Uploading ${count(active, "file")}` : "Uploads finished"}</h2>
          <button
            className="link"
            onClick={() => {
              queue.clearFinished();
            }}
          >
            {active ? "Clear finished" : "Close"}
          </button>
        </header>
        <ul>
          {uploads.map((upload) => (
            <li key={upload.id}>
              <div className="upload-line">
                <span className="name" title={upload.file.name}>
                  {upload.file.name}
                </span>
                {(upload.state === "waiting" || upload.state === "sending") && (
                  <button
                    className="link"
                    aria-label={`Cancel ${upload.file.name}`}
                    onClick={() => {
                      queue.cancel(upload.id);
                    }}
                  >
                    Cancel
                  </button>
                )}
              </div>
              {(upload.state === "sending" || upload.state === "storing") && (
                <progress aria-label={upload.file.name} value={upload.progress ?? undefined} />
              )}
              <small className={upload.state === "failed" ? "error" : "muted"}>
                {describe(upload)}
              </small>
            </li>
          ))}
        </ul>
      </section>
      {question && <FewerCopiesDialog key={question.name} question={question} queue={queue} />}
    </>
  );
}

function describe({ state, progress, message }: Upload): string {
  const percent = progress === null ? "" : ` ${Math.floor(progress * 100)}%`;
  switch (state) {
    case "waiting":
      return "Waiting";
    case "sending":
      return `Step 1 of 2: sending to the server${percent}`;
    case "storing":
      return `Step 2 of 2: storing in Google Drive${percent}`;
    case "done":
      return "✓ Stored";
    case "cancelled":
      return "Cancelled";
    case "failed":
      return `Failed: ${message ?? "unknown error"}`;
  }
}

function FewerCopiesDialog({ question, queue }: { question: Question; queue: UploadQueue }) {
  const { name, wanted, possible } = question;
  const [forAll, setForAll] = useState(false);
  const skip = () => {
    queue.answer(false);
  };
  return (
    <Dialog title="Not enough space" onClose={skip}>
      <h2>Not enough space for {count(wanted, "copy", "copies")}</h2>
      <p>
        There is only room for {count(possible, "copy", "copies")} of <strong>{name}</strong> in
        different accounts. A later repair can add the missing copies once there is space.
      </p>
      <label className="option">
        <input
          type="checkbox"
          checked={forAll}
          onChange={(event) => {
            setForAll(event.target.checked);
          }}
        />
        <span>Do this for the other waiting files too</span>
      </label>
      <div className="actions">
        <button onClick={skip}>Skip this file</button>
        <button
          className="primary"
          onClick={() => {
            queue.answer(true, forAll);
          }}
        >
          Store {count(possible, "copy", "copies")}
        </button>
      </div>
    </Dialog>
  );
}
