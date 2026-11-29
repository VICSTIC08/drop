// The stock drawn as squares. Small drops get one square per unit; large ones
// share squares so the board stays readable. Squares empty from the end as
// units are taken. The server only tells us how many are left, not which, so
// the position of an empty square means nothing.
const MAX_SQUARES = 200;

type Props = {
  available: number;
  total: number;
  /** Show one square as this buyer's own (held or bought). */
  mine?: boolean;
};

export function StockBoard({ available, total, mine = false }: Props) {
  const squares = Math.min(total, MAX_SQUARES);
  const unitsPerSquare = total / squares;
  const filled = Math.min(squares, Math.ceil(available / unitsPerSquare));
  const columns = squares <= 100 ? 10 : 20;

  return (
    <div className="board">
      <div
        className="board-grid"
        style={{ gridTemplateColumns: `repeat(${columns}, 1fr)` }}
        role="img"
        aria-label={`${available} of ${total} left`}
      >
        {Array.from({ length: squares }, (_, index) => {
          const kind = index < filled ? "left" : mine && index === filled ? "mine" : "gone";
          return <span key={index} className={`square ${kind}`} />;
        })}
      </div>
      {unitsPerSquare > 1 && (
        <p className="muted">One square is about {Math.round(unitsPerSquare)} units.</p>
      )}
    </div>
  );
}
