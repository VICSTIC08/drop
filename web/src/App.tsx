import { DropPage } from "./DropPage";
import { Home } from "./Home";
import { DemoPage } from "./demo/DemoPage";

// One page, three views. Which one you see depends on the address:
//   /             the live demo
//   /?view=drops  the list of drops, to buy one yourself
//   /?drop=<id>   one drop
export function App() {
  const params = new URLSearchParams(window.location.search);
  const dropId = params.get("drop");
  const view = dropId ? "drop" : params.get("view") === "drops" ? "drops" : "demo";
  return (
    <div className={view === "demo" ? "shell wide" : "shell"}>
      <header className="masthead">
        <a href="/" className="wordmark">
          drop
        </a>
        <nav>
          <a href="/" aria-current={view === "demo" ? "page" : undefined}>
            Demo
          </a>
          <a href="/?view=drops" aria-current={view !== "demo" ? "page" : undefined}>
            Buy one yourself
          </a>
          <a href="/docs">API</a>
          <a href="https://github.com/VICSTIC08/drop">Source</a>
        </nav>
      </header>
      <main>
        {view === "drop" && dropId && <DropPage dropId={dropId} />}
        {view === "drops" && <Home />}
        {view === "demo" && <DemoPage />}
      </main>
    </div>
  );
}
