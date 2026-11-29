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
          <span className="wordmark-mark" aria-hidden="true" />
          drop
        </a>
        <a className="quiet-link" href="https://github.com/VICSTIC08/drop">
          How it works
        </a>
      </header>
      <main>{dropId ? <DropPage dropId={dropId} /> : <Home />}</main>
      <footer className="colophon">
        A demo. No real money moves and nothing is shipped. Your browser is identified by a
        random id, not an account.
      </footer>
    </div>
  );
}
