import { useEffect, useState } from "react";
import { api } from "./api";
import { BatchArena } from "./pages/BatchArena";
import { History } from "./pages/History";
import { RealtimeArena } from "./pages/RealtimeArena";
import { Settings } from "./pages/Settings";
import { TranslationArena } from "./pages/TranslationArena";
import { LiveCommunication } from "./pages/LiveCommunication";

const TABS = [
  { id: "batch", label: "Batch Arena" },
  { id: "realtime", label: "Realtime Arena" },
  { id: "translate", label: "Translation Arena" },
  { id: "communication", label: "Live Communication" },
  { id: "history", label: "History" },
  { id: "settings", label: "Settings" },
] as const;

type TabId = (typeof TABS)[number]["id"];

const current = (): TabId => {
  const h = window.location.hash.replace("#/", "") as TabId;
  return TABS.some((t) => t.id === h) ? h : "batch";
};

export function App() {
  const [tab, setTab] = useState<TabId>(current);
  const [mock, setMock] = useState(false);
  const [login, setLogin] = useState(false);
  useEffect(() => {
    const f = () => setTab(current());
    window.addEventListener("hashchange", f);
    api.health().then((h) => { setMock(h.mock); setLogin(!!h.login); }).catch(() => undefined);
    return () => window.removeEventListener("hashchange", f);
  }, []);

  return (
    <>
      <header className="app-header">
        <h1>voiceplayground</h1>
        <nav>
          {TABS.map((t) => (
            <a key={t.id} href={`#/${t.id}`} className={tab === t.id ? "active" : ""}>
              {t.label}
            </a>
          ))}
        </nav>
        <span className="spacer" />
        {mock && <span className="badge mock" title="Mock engines are enabled">mock engines on</span>}
        {login && <a className="signout" href="/logout">Sign out</a>}
      </header>
      <main>
        {tab === "batch" && <BatchArena />}
        {tab === "realtime" && <RealtimeArena />}
        {tab === "translate" && <TranslationArena />}
        {tab === "communication" && <LiveCommunication />}
        {tab === "history" && <History />}
        {tab === "settings" && <Settings />}
      </main>
    </>
  );
}
