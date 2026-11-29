import { DropPage } from "./DropPage";
import { Home } from "./Home";

// One page, two views. Which one you see depends on the address:
//   /            the list of drops
//   /?drop=<id>  one drop
export function App() {
  const dropId = new URLSearchParams(window.location.search).get("drop");
  return (
    <div className="shell">
      <header className="masthead">
        <a href="/" className="wordmark">
          drop
        </a>
        <a href="https://github.com/VICSTIC08/drop">GitHub</a>
      </header>
      <main>{dropId ? <DropPage dropId={dropId} /> : <Home />}</main>
    </div>
  );
}
