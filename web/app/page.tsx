"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, errMsg, type Me } from "@/lib/api";
import Header from "@/components/Header";
import AskTab from "@/components/AskTab";
import MemoryTab from "@/components/MemoryTab";
import IngestTab from "@/components/IngestTab";
import ReviewQueueTab from "@/components/ReviewQueueTab";
import AdminTab from "@/components/AdminTab";

type Tab = "ask" | "memory" | "ingest" | "review" | "admin";

export default function Home() {
  const [me, setMe] = useState<Me | null>(null);
  const [meError, setMeError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState<Tab>("ask");
  // Bumped on identity change so tabs remount and reload with the new grants.
  const [epoch, setEpoch] = useState(0);

  const refreshMe = useCallback(async () => {
    setLoading(true);
    try {
      const m = await api<Me>("/v1/auth/me");
      setMe(m);
      setMeError(null);
    } catch (e) {
      setMe(null);
      setMeError(e instanceof ApiError && e.status === 401 ? null : errMsg(e));
    } finally {
      setLoading(false);
      setEpoch((x) => x + 1);
    }
  }, []);

  useEffect(() => {
    refreshMe();
  }, [refreshMe]);

  const isAdmin = !!me?.principal?.is_admin;
  useEffect(() => {
    if (tab === "admin" && !isAdmin) setTab("ask");
  }, [tab, isAdmin]);

  const tabs: { id: Tab; label: string }[] = [
    { id: "ask", label: "Ask" },
    { id: "memory", label: "Memory" },
    { id: "ingest", label: "Add to Memory" },
    { id: "review", label: "Review Queue" },
    ...(isAdmin ? [{ id: "admin" as Tab, label: "Admin" }] : []),
  ];

  return (
    <>
      <Header me={me} loading={loading} onIdentityChange={refreshMe} />
      <nav className="tabs" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? "tab active" : "tab"}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>
      <main className="container">
        {meError && <div className="alert error">Could not load identity: {meError}</div>}
        {!loading && !me && !meError && (
          <div className="alert info">
            Not signed in. Pick a demo identity from the role switcher or sign in with email and password.
          </div>
        )}
        {me && (
          <div key={epoch}>
            {tab === "ask" && <AskTab />}
            {tab === "memory" && <MemoryTab me={me} />}
            {tab === "ingest" && <IngestTab />}
            {tab === "review" && <ReviewQueueTab />}
            {tab === "admin" && isAdmin && <AdminTab me={me} />}
          </div>
        )}
      </main>
    </>
  );
}
