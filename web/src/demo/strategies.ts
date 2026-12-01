// The five ways of reserving a unit, as the page describes them. The code shown
// is the core of each file in src/drop/strategies/, trimmed to the lines that
// decide who gets a unit.

export type Strategy = {
  name: string;
  title: string;
  summary: string;
  language: "sql" | "lua";
  code: string;
  file: string;
};

const SOURCE = "https://github.com/VICSTIC08/drop/blob/main/src/drop/strategies/";

export const STRATEGIES: Strategy[] = [
  {
    name: "naive",
    title: "Read, then write",
    summary:
      "Reads the stock, decides in Python, writes the new number back. Two buyers can read the same number before either writes. Kept as the baseline.",
    language: "sql",
    code: `SELECT available
FROM inventory_counters
WHERE drop_id = %s;

-- in Python: if available > 0,
-- write back available - 1

UPDATE inventory_counters
SET available = %s
WHERE drop_id = %s;`,
    file: "naive.py",
  },
  {
    name: "row_lock",
    title: "Row lock",
    summary:
      "The same steps, but the read locks the stock row. Correct, and every buyer waits in line for that one row.",
    language: "sql",
    code: `SELECT available
FROM inventory_counters
WHERE drop_id = %s
FOR UPDATE;

UPDATE inventory_counters
SET available = %s
WHERE drop_id = %s;`,
    file: "row_lock.py",
  },
  {
    name: "atomic_update",
    title: "Single UPDATE",
    summary:
      "Checks and subtracts in one statement. Postgres locks the row, re-checks the condition and writes. No row back means sold out.",
    language: "sql",
    code: `UPDATE inventory_counters
SET available = available - 1
WHERE drop_id = %s
  AND available > 0
RETURNING available;`,
    file: "atomic_update.py",
  },
  {
    name: "redis_counter",
    title: "Redis counter",
    summary:
      "A script in Redis checks and takes one from the count, then the hold is saved in Postgres. Fast, but a purchase now writes to two systems.",
    language: "lua",
    code: `local stock = redis.call('GET', KEYS[1])
if not stock then return -1 end
if tonumber(stock) <= 0 then
  return 0
end
redis.call('DECR', KEYS[1])
return 1
-- then the hold is saved in Postgres`,
    file: "redis_counter.py",
  },
  {
    name: "unit_rows",
    title: "Row per unit",
    summary:
      "Every unit is its own row. Each buyer locks a different free row and skips rows others have locked, so there is no single row to queue on.",
    language: "sql",
    code: `SELECT unit_no
FROM inventory_units
WHERE drop_id = %s
  AND hold_id IS NULL
LIMIT 1
FOR UPDATE SKIP LOCKED;

UPDATE inventory_units
SET hold_id = %s
WHERE drop_id = %s AND unit_no = %s;`,
    file: "unit_rows.py",
  },
];

export const sourceUrl = (strategy: Strategy) => SOURCE + strategy.file;

export function strategyTitle(name: string): string {
  return STRATEGIES.find((strategy) => strategy.name === name)?.title ?? name;
}

const KEYWORDS: Record<Strategy["language"], RegExp> = {
  sql: /\b(SELECT|FROM|WHERE|AND|UPDATE|SET|LIMIT|FOR|SKIP|LOCKED|RETURNING|INSERT)\b/g,
  lua: /\b(local|if|then|end|return|not)\b/g,
};

/** Split code into plain text, keywords and comments, for light highlighting. */
export function highlight(code: string, language: Strategy["language"]) {
  const parts: { text: string; kind: "plain" | "keyword" | "comment" }[] = [];
  for (const line of code.split("\n")) {
    const comment = line.indexOf("--");
    const body = comment >= 0 ? line.slice(0, comment) : line;
    let last = 0;
    for (const match of body.matchAll(KEYWORDS[language])) {
      if (match.index! > last) parts.push({ text: body.slice(last, match.index), kind: "plain" });
      parts.push({ text: match[0], kind: "keyword" });
      last = match.index! + match[0].length;
    }
    if (last < body.length) parts.push({ text: body.slice(last), kind: "plain" });
    if (comment >= 0) parts.push({ text: line.slice(comment), kind: "comment" });
    parts.push({ text: "\n", kind: "plain" });
  }
  parts.pop();
  return parts;
}
