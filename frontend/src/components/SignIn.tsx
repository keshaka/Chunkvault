import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { ErrorMessage } from "./common";
import { Dialog } from "./Dialog";
import { Icon } from "./Icon";

/** Adds an account or, with a `name`, signs in to that one again. */
export function SignInButton({ name, primary }: { name?: string; primary?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        className={primary ? "primary" : undefined}
        aria-label={name && `Sign in to ${name} again`}
        onClick={() => {
          setOpen(true);
        }}
      >
        {!name && <Icon name="plus" />}
        {name ? "Sign in again" : "Add account"}
      </button>
      {open && (
        <SignInDialog
          name={name}
          onClose={() => {
            setOpen(false);
          }}
        />
      )}
    </>
  );
}

function SignInDialog({ name: existing, onClose }: { name?: string; onClose: () => void }) {
  const [name, setName] = useState(existing ?? "");
  const start = useMutation({
    mutationFn: () => api.signIn(name),
    onSuccess: ({ url }) => {
      window.open(url, "_blank", "noopener");
    },
  });
  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api.accounts(),
    refetchInterval: start.isSuccess ? 2000 : false,
  });
  const account = accounts.data?.find((candidate) => candidate.name === name);
  const works = account?.connected && account.healthy;
  const title = existing ? `Sign in to ${existing} again` : "Add a Google account";

  if (start.data) {
    return (
      <Dialog title={title} onClose={onClose}>
        <h2>{title}</h2>
        {works ? (
          <p role="status">✓ {name} is connected.</p>
        ) : (
          <p role="status">
            Finish signing in to Google in the new tab.{" "}
            <a href={start.data.url} target="_blank" rel="noopener">
              Open it again
            </a>
          </p>
        )}
        <div className="actions">
          <button onClick={onClose}>{works ? "Done" : "Cancel"}</button>
        </div>
      </Dialog>
    );
  }

  const taken = !existing && works;
  return (
    <Dialog title={title} onClose={onClose}>
      <h2>{title}</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          start.mutate();
        }}
      >
        {!existing && (
          <label className="field">
            Name
            <input
              type="text"
              required
              autoFocus
              maxLength={100}
              pattern="[A-Za-z0-9][A-Za-z0-9_\-]*"
              title="Letters, digits, - and _"
              placeholder="personal"
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
            <small>Your own label for it. Letters, digits, - and _.</small>
          </label>
        )}
        <p className="muted">
          Google opens in a new tab. It warns that the app is not verified, because it is your own
          private app; choose <strong>Continue</strong>. chunkvault can only see files it stored
          itself.
        </p>
        {taken && <p className="warning">⚠ An account named {name} is already connected.</p>}
        {start.error && <ErrorMessage error={start.error} />}
        <div className="actions">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button className="primary" disabled={taken || start.isPending}>
            Continue to Google
          </button>
        </div>
      </form>
    </Dialog>
  );
}
