import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Account, type RepairStatus } from "../api";
import { count, formatBytes } from "../format";
import { ErrorMessage, Meter } from "./common";
import { Icon } from "./Icon";
import { NoAccounts } from "./NoAccounts";
import { SignInButton } from "./SignIn";
import { useAccounts } from "./useAccounts";

export function Accounts() {
  const client = useQueryClient();
  const accounts = useAccounts();
  const refresh = useMutation({
    mutationFn: () => api.accounts(true),
    onSuccess: (data) => {
      client.setQueryData(["accounts"], data);
    },
  });

  if (accounts.error) return <ErrorMessage error={accounts.error} />;
  if (!accounts.data) return <p className="muted">Loading…</p>;
  if (accounts.data.length === 0) return <NoAccounts />;

  return (
    <>
      <div className="page-head">
        <h1>Accounts</h1>
        <div className="buttons">
          <button
            disabled={refresh.isPending}
            onClick={() => {
              refresh.mutate();
            }}
          >
            <Icon name="refresh" />
            {refresh.isPending ? "Checking…" : "Check now"}
          </button>
          <SignInButton primary />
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
        <span className="symbol">
          <Icon name="drive" />
        </span>
        <div>
          <h3>{name}</h3>
          <p className="muted">{email ?? "No email known"}</p>
        </div>
        <span className={ok ? "badge ok" : "badge bad"}>
          {ok ? "Connected" : connected ? "Unavailable" : "Not connected"}
        </span>
      </div>
      <Meter value={account.used_bytes} max={account.total_bytes} label={`Used space in ${name}`} />
      <p className="space">
        <strong>{formatBytes(account.free_bytes)} free</strong>
        <span className="muted">
          {formatBytes(account.used_bytes)} of {formatBytes(account.total_bytes)} used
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
