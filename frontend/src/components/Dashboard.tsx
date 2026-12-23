import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Account, type RepairStatus } from "../api";
import { count, formatBytes } from "../format";
import { linkTo } from "../route";
import { ErrorMessage, Meter } from "./common";
import { SignInButton } from "./SignIn";

export function Dashboard() {
  const client = useQueryClient();
  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api.accounts(),
    refetchInterval: ({ state }) => (state.status === "error" ? 5000 : 30_000),
  });
  const files = useQuery({ queryKey: ["files", "count"], queryFn: () => api.files({ limit: 1 }) });
  const refresh = useMutation({
    mutationFn: () => api.accounts(true),
    onSuccess: (data) => {
      client.setQueryData(["accounts"], data);
    },
  });

  if (accounts.error) return <ErrorMessage error={accounts.error} />;
  if (!accounts.data) return <p className="muted">Loading…</p>;
  if (accounts.data.length === 0) return <NoAccounts />;

  const usable = accounts.data.filter((account) => account.healthy && account.connected);
  const sum = (key: "total_bytes" | "used_bytes" | "free_bytes") =>
    usable.reduce((total, account) => total + account[key], 0);
  const failing = accounts.data.length - usable.length;

  return (
    <>
      <section className="card pool">
        <div>
          <h1>{formatBytes(sum("free_bytes"))} free</h1>
          <p className="muted">
            of {formatBytes(sum("total_bytes"))} in {count(usable.length, "account")}
          </p>
        </div>
        <Meter value={sum("used_bytes")} max={sum("total_bytes")} label="Used space in the pool" />
        <p className="muted">
          {formatBytes(sum("used_bytes"))} used, including Gmail and Google Photos
          {files.data && (
            <>
              {" · "}
              <a href={linkTo("files")}>{count(files.data.total, "file")} stored</a>
            </>
          )}
        </p>
        {failing > 0 && (
          <p className="warning" role="status">
            ⚠ {count(failing, "account is", "accounts are")} unavailable and not counted here.
          </p>
        )}
      </section>

      <div className="section-title">
        <h2>Accounts</h2>
        <div className="buttons">
          <button
            disabled={refresh.isPending}
            onClick={() => {
              refresh.mutate();
            }}
          >
            {refresh.isPending ? "Checking…" : "Check now"}
          </button>
          <SignInButton />
        </div>
      </div>
      {refresh.error && <ErrorMessage error={refresh.error} />}
      <ul className="accounts">
        {accounts.data.map((account) => (
          <AccountCard key={account.name} account={account} />
        ))}
      </ul>
      <Repair />
    </>
  );
}

function AccountCard({ account }: { account: Account }) {
  const { name, email, connected, healthy } = account;
  const ok = connected && healthy;
  return (
    <li className="card">
      <div className="account-head">
        <h3>{name}</h3>
        <span className={ok ? "badge ok" : "badge bad"}>
          {ok ? "✓ OK" : connected ? "✕ Unavailable" : "✕ Not connected"}
        </span>
      </div>
      <p className="muted">{email ?? "No email known"}</p>
      <Meter value={account.used_bytes} max={account.total_bytes} label={`Used space in ${name}`} />
      <p>
        {formatBytes(account.free_bytes)} free{" "}
        <span className="muted">
          · {formatBytes(account.used_bytes)} of {formatBytes(account.total_bytes)} used
        </span>
      </p>
      {!ok && (
        <div className="renew">
          <p className="muted">Its sign-in may have expired.</p>
          <SignInButton name={name} />
        </div>
      )}
    </li>
  );
}

function NoAccounts() {
  return (
    <section className="card empty">
      <h1>No accounts connected yet</h1>
      <p>
        chunkvault keeps your files in your own Google Drives. Connect at least two to keep two
        copies of each file.
      </p>
      <SignInButton primary />
    </section>
  );
}

function Repair() {
  const client = useQueryClient();
  const status = useQuery({
    queryKey: ["repair"],
    queryFn: api.repairStatus,
    refetchInterval: ({ state }) => (state.data?.state === "running" ? 1000 : false),
  });
  const start = useMutation({
    mutationFn: api.startRepair,
    onSettled: () => client.invalidateQueries({ queryKey: ["repair"] }),
  });
  const running = status.data?.state === "running" || start.isPending;
  return (
    <section className="card repair">
      <div>
        <h2>Missing copies</h2>
        <p className="muted">
          If an account is lost for good, repair makes new copies of its files in the others. If
          only its sign-in expired, renew that first.
        </p>
        {status.data && <RepairResult status={status.data} />}
        {start.error && <ErrorMessage error={start.error} />}
      </div>
      <button
        disabled={running}
        onClick={() => {
          start.mutate();
        }}
      >
        {running ? "Repairing…" : "Repair files"}
      </button>
    </section>
  );
}

function RepairResult({ status }: { status: RepairStatus }) {
  const { state, progress, copies_created, incomplete, unreadable } = status;
  if (state === "running" && progress && progress.total > 0) {
    return <progress aria-label="Repair" value={progress.done} max={progress.total} />;
  }
  if (state === "failed") {
    return <p className="error">The last repair failed. The server log has the details.</p>;
  }
  if (state !== "done") return null;
  return (
    <div role="status">
      <p>
        ✓ Last repair: {count(copies_created, "new copy", "new copies")}.
        {!incomplete.length && !unreadable.length && " All files have their copies."}
      </p>
      {incomplete.length > 0 && (
        <p className="warning">⚠ Still too few accounts or space for: {incomplete.join(", ")}</p>
      )}
      {unreadable.length > 0 && (
        <p className="error">✕ No copy can be reached for: {unreadable.join(", ")}</p>
      )}
    </div>
  );
}
