import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export function useAccounts() {
  return useQuery({
    queryKey: ["accounts"],
    queryFn: () => api.accounts(),
    refetchInterval: ({ state }) => (state.status === "error" ? 5000 : 30_000),
  });
}
